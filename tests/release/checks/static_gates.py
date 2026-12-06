from __future__ import annotations

import os
import re
import signal
import subprocess
import time
from collections.abc import Mapping
from contextlib import ExitStack
from dataclasses import dataclass, field
from pathlib import Path

from tests.release.checks.collection_sanity import SANITY_GATE_ID, SanityStagingError, staged_sanity_collection
from tests.release.reporting.artifacts import write_capture_artifact
from tests.release.reporting.redaction import RedactionError, sanitize_text

GATE_COMMAND_TIMEOUT_SECONDS = 300
FULL_SUITE_TIMEOUT_SECONDS = 3600
TIMEOUT_RETURN_CODE = -1
PYTEST_PARALLEL_ARGS = ("-n", "auto", "--dist", "worksteal")
COLLECTION_BUILD_GATE_ID = "collection-build-install"


@dataclass(frozen=True)
class GateCommand:
    gate_id: str
    label: str
    command: list[str]
    cwd: Path
    required: bool = True
    timeout_seconds: int = GATE_COMMAND_TIMEOUT_SECONDS


@dataclass(frozen=True)
class GateResult:
    gate_id: str
    label: str
    command: list[str]
    returncode: int
    status: str
    stdout_path: str
    stderr_path: str
    required: bool


@dataclass(frozen=True)
class DiagnosedGateResult(GateResult):
    """Gate result that also carries a redacted failure summary for sanitizer-rejected output."""

    diagnostics: list[str] = field(default_factory=list)


_PYTEST_SUMMARY = re.compile(r"^=*\s*((?:\d+ (?:failed|passed|errors?|skipped|warnings?|deselected)(?:, )?)+)\s+in\b")
_COUNT = re.compile(r"(\d+) (failed|passed|errors?|skipped|warnings?|deselected)")
_MAX_DIAGNOSTIC_LINES = 50


def summarize_rejected_output(*streams: tuple[str, str]) -> list[str]:
    """Return a redacted failure summary for captured output the sanitizer refused to persist.

    Only the rejection class and pytest summary counts (parsed as integers) are kept; test IDs are never kept. Free-form
    lines (assertion messages, tracebacks, command output) are never copied, so nothing the
    sanitizer protects can leak. Every kept line is re-checked by the sanitizer.
    """
    lines: list[str] = []
    for name, text in streams:
        try:
            sanitize_text(text)
        except RedactionError as exc:
            lines.append(f"{name}: output withheld by sanitizer (class: {exc.rejected_class})")
        for raw in text.splitlines():
            match = _PYTEST_SUMMARY.match(raw.strip())
            if not match:
                continue
            counts = ", ".join(f"{int(n)} {word}" for n, word in _COUNT.findall(match.group(1)))
            candidate = f"{name}: pytest summary: {counts}"
            if candidate not in lines:
                lines.append(candidate)
            if len(lines) >= _MAX_DIAGNOSTIC_LINES:
                return lines
    return lines


GROUP_TERM_GRACE_SECONDS = 5
POST_KILL_DRAIN_SECONDS = 10


def _group_alive(pgid: int) -> bool:
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _kill_process_group(process: subprocess.Popen) -> None:
    """SIGTERM the gate's whole process group, give it a real grace period, then SIGKILL it and reap the leader."""
    pgid = process.pid
    try:
        os.killpg(pgid, signal.SIGTERM)
    except ProcessLookupError:
        pass
    deadline = time.monotonic() + GROUP_TERM_GRACE_SECONDS
    while time.monotonic() < deadline:
        process.poll()  # reap the leader as soon as it exits so only live descendants keep the group alive
        if not _group_alive(pgid):
            break
        time.sleep(0.05)
    try:
        os.killpg(pgid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    process.wait()
    # SIGKILL is asynchronous: give the group a moment to disappear before the next gate starts.
    deadline = time.monotonic() + 2.0
    while time.monotonic() < deadline and _group_alive(pgid):
        time.sleep(0.05)


def _decode(value: bytes | str | None) -> str:
    """The single path from captured process output to text: decode with replacement, then apply the universal-newline
    translation text mode used to do (CRLF and bare CR become LF), so the sanitizer sees line-anchored text."""
    if value is None:
        return ""
    text = value if isinstance(value, str) else value.decode("utf-8", errors="replace")
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _run_captured(
    argv: list[str], *, cwd: Path, env: Mapping[str, str] | None, timeout: int
) -> subprocess.CompletedProcess:
    """Run a gate in its own process group so a timeout also stops worker descendants (for example xdist).

    Output is captured as bytes and decoded with errors="replace", so a split UTF-8 sequence cannot crash the run.
    After a timeout the final drain is bounded: a process outside the group that still holds a pipe cannot stall us.
    """
    kwargs = {} if env is None else {"env": env}
    with subprocess.Popen(
        argv,
        cwd=cwd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=True,
        **kwargs,
    ) as process:
        try:
            stdout, stderr = process.communicate(timeout=timeout)
        except subprocess.TimeoutExpired as first:
            _kill_process_group(process)
            try:
                stdout, stderr = process.communicate(timeout=POST_KILL_DRAIN_SECONDS)
            except subprocess.TimeoutExpired as second:
                stdout, stderr = second.output or first.output, second.stderr or first.stderr
                for pipe in (process.stdout, process.stderr):
                    if pipe is not None:
                        pipe.close()
            raise subprocess.TimeoutExpired(argv, timeout, output=_decode(stdout), stderr=_decode(stderr)) from None
        except BaseException:
            _kill_process_group(process)
            raise
    return subprocess.CompletedProcess(argv, process.returncode, _decode(stdout), _decode(stderr))


def _text_output(value: str | bytes | None) -> str:
    return _decode(value)


def run_gate_command(
    command: GateCommand,
    artifact_dir: Path,
    *,
    rejection_diagnostics: bool = False,
    env: Mapping[str, str] | None = None,
) -> GateResult:
    artifact_dir.mkdir(parents=True, exist_ok=True)
    stdout_path = artifact_dir / f"{command.gate_id}-{command.label}.stdout"
    stderr_path = artifact_dir / f"{command.gate_id}-{command.label}.stderr"
    run_dir = artifact_dir.parent if (artifact_dir.parent / "redaction.json").exists() else artifact_dir

    try:
        with ExitStack() as stack:
            work_dir = command.cwd
            if command.gate_id == SANITY_GATE_ID:
                work_dir = stack.enter_context(staged_sanity_collection(command.cwd, env))
                # Prevent ansible-test from selecting a Git source provider above the disposable stage.
                env = {**(os.environ if env is None else env), "ANSIBLE_TEST_CONTENT_ROOT": str(work_dir)}
            completed = _run_captured(command.command, cwd=work_dir, env=env, timeout=command.timeout_seconds)
        stdout_text = completed.stdout
        stderr_text = completed.stderr
        returncode = completed.returncode
    except SanityStagingError as exc:
        stdout_text, stderr_text, returncode = "", f"{exc}\n", 1
    except subprocess.TimeoutExpired as exc:
        stdout_text = _text_output(exc.output)
        stderr_text = _text_output(exc.stderr)
        if stderr_text and not stderr_text.endswith("\n"):
            stderr_text = f"{stderr_text}\n"
        stderr_text = f"{stderr_text}Command timed out after {exc.timeout} seconds\n"
        returncode = TIMEOUT_RETURN_CODE

    _, stdout_written = write_capture_artifact(
        run_dir=run_dir,
        relative_path=stdout_path.relative_to(run_dir),
        content=stdout_text,
        rejected_placeholder="",
    )
    _, stderr_written = write_capture_artifact(
        run_dir=run_dir,
        relative_path=stderr_path.relative_to(run_dir),
        content=stderr_text,
        rejected_placeholder="Captured output was rejected by the sanitizer\n",
    )
    status = "passed" if returncode == 0 else "failed"
    diagnostics: list[str] = []
    if not stdout_written or not stderr_written:
        status = "failed"
        stdout_path.write_text("", encoding="utf-8")
        stderr_text_out = "Captured output was rejected by the sanitizer\n"
        if rejection_diagnostics:
            diagnostics = summarize_rejected_output(("stdout", stdout_text), ("stderr", stderr_text))
            stderr_text_out += "".join(f"{line}\n" for line in diagnostics)
        stderr_path.write_text(stderr_text_out, encoding="utf-8")
    if rejection_diagnostics:
        return DiagnosedGateResult(
            gate_id=command.gate_id,
            label=command.label,
            command=command.command,
            returncode=returncode,
            status=status,
            stdout_path=str(stdout_path),
            stderr_path=str(stderr_path),
            required=command.required,
            diagnostics=diagnostics,
        )
    return GateResult(
        gate_id=command.gate_id,
        label=command.label,
        command=command.command,
        returncode=returncode,
        status=status,
        stdout_path=str(stdout_path),
        stderr_path=str(stderr_path),
        required=command.required,
    )


def build_default_gate_commands(
    *, enabled_streams: tuple[str, ...], repo_root: Path, build_output_dir: Path
) -> list[GateCommand]:
    gates = [
        GateCommand(
            gate_id="root-non-e2e-tests",
            label="pytest-root",
            command=[
                "python",
                "-m",
                "pytest",
                "tests/",
                "--ignore=tests/release",
                "--ignore=tests/ansible_engine",
                "-v",
                "-m",
                "not e2e",
                *PYTEST_PARALLEL_ARGS,
            ],
            cwd=repo_root,
            timeout_seconds=FULL_SUITE_TIMEOUT_SECONDS,
        )
    ]
    if {"python", "ansible"}.issubset(set(enabled_streams)):
        gates.append(
            GateCommand(
                gate_id="static-parity-tests",
                label="pytest-parity",
                command=[
                    "python",
                    "-m",
                    "pytest",
                    "tests/test_constants_parity.py",
                    "tests/test_rbac_collection_parity.py",
                    "tests/test_argocd_constants_parity.py",
                ],
                cwd=repo_root,
            )
        )
    if "python" in enabled_streams:
        gates.extend(
            [
                GateCommand(
                    "python-style-security-gates",
                    "black",
                    ["black", "--check", "--line-length", "120", "acm_switchover.py", "lib/", "modules/"],
                    repo_root,
                ),
                GateCommand(
                    "python-style-security-gates",
                    "isort",
                    [
                        "isort",
                        "--check-only",
                        "--profile",
                        "black",
                        "--line-length",
                        "120",
                        "acm_switchover.py",
                        "lib/",
                        "modules/",
                    ],
                    repo_root,
                ),
                GateCommand("python-cli-smoke", "help", ["python", "acm_switchover.py", "--help"], repo_root),
            ]
        )
    if "ansible" in enabled_streams:
        collection_root = repo_root / "ansible_collections/tomazb/acm_switchover"
        collection_path = "ansible_collections/tomazb/acm_switchover"
        collection_search_path = os.pathsep.join((str(repo_root), str(Path.home() / ".ansible/collections")))
        collection_path_env = f"ANSIBLE_COLLECTIONS_PATH={collection_search_path}"
        gates.extend(
            [
                GateCommand(
                    SANITY_GATE_ID,
                    "ansible-test-sanity",
                    ["ansible-test", "sanity", "--docker", "default", "-v"],
                    collection_root,
                ),
                GateCommand(
                    "collection-unit-tests",
                    "pytest-collection-unit",
                    [
                        "env",
                        "PYTHONPATH=.",
                        "python",
                        "-m",
                        "pytest",
                        f"{collection_path}/tests/unit",
                        "-q",
                        *PYTEST_PARALLEL_ARGS,
                    ],
                    repo_root,
                    timeout_seconds=FULL_SUITE_TIMEOUT_SECONDS,
                ),
                GateCommand(
                    "collection-integration-tests",
                    "pytest-collection-integration",
                    [
                        "env",
                        "PYTHONPATH=.",
                        collection_path_env,
                        "python",
                        "-m",
                        "pytest",
                        f"{collection_path}/tests/integration",
                        "-q",
                        *PYTEST_PARALLEL_ARGS,
                    ],
                    repo_root,
                    timeout_seconds=FULL_SUITE_TIMEOUT_SECONDS,
                ),
                GateCommand(
                    "collection-scenario-tests",
                    "pytest-collection-scenario",
                    [
                        "env",
                        "PYTHONPATH=.",
                        collection_path_env,
                        "python",
                        "-m",
                        "pytest",
                        f"{collection_path}/tests/scenario",
                        "-q",
                    ],
                    repo_root,
                    timeout_seconds=FULL_SUITE_TIMEOUT_SECONDS,
                ),
                GateCommand(
                    COLLECTION_BUILD_GATE_ID,
                    "ansible-galaxy-build",
                    [
                        "ansible-galaxy",
                        "collection",
                        "build",
                        "--force",
                        "--output-path",
                        str(build_output_dir.resolve()),
                    ],
                    collection_root,
                ),
                GateCommand(
                    "collection-playbook-syntax",
                    "preflight",
                    [
                        "env",
                        collection_path_env,
                        "ansible-playbook",
                        "--syntax-check",
                        f"{collection_path}/playbooks/preflight.yml",
                    ],
                    repo_root,
                ),
                GateCommand(
                    "collection-playbook-syntax",
                    "restore-only",
                    [
                        "env",
                        collection_path_env,
                        "ansible-playbook",
                        "--syntax-check",
                        f"{collection_path}/playbooks/restore_only.yml",
                    ],
                    repo_root,
                ),
            ]
        )
    return gates
