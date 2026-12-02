import os
import shlex
import subprocess
import time
from pathlib import Path

import pytest

from tests.release.checks import static_gates
from tests.release.checks.static_gates import GateCommand, build_default_gate_commands, run_gate_command
from tests.release.reporting.artifacts import ReleaseArtifacts


def test_run_gate_command_records_returncode_and_output(tmp_path: Path) -> None:
    result = run_gate_command(
        GateCommand(gate_id="sample", label="python-version", command=["python", "-c", "print('ok')"], cwd=Path.cwd()),
        artifact_dir=tmp_path,
    )

    assert result.gate_id == "sample"
    assert result.status == "passed"
    assert result.returncode == 0
    assert Path(result.stdout_path).read_text(encoding="utf-8").strip() == "ok"


def test_run_gate_command_fails_on_nonzero_return(tmp_path: Path) -> None:
    result = run_gate_command(
        GateCommand(gate_id="sample", label="bad", command=["python", "-c", "import sys; sys.exit(7)"], cwd=Path.cwd()),
        artifact_dir=tmp_path,
    )

    assert result.status == "failed"
    assert result.returncode == 7


def test_run_gate_command_records_timeout_as_failed_result(tmp_path: Path, monkeypatch) -> None:
    def fake_run(*args, **kwargs):
        raise subprocess.TimeoutExpired(
            cmd=["python", "-c", "print('slow')"],
            timeout=300,
            output="partial stdout\n",
            stderr="partial stderr\n",
        )

    monkeypatch.setattr(static_gates, "_run_captured", fake_run)

    result = run_gate_command(
        GateCommand(gate_id="sample", label="timeout", command=["python", "-c", "print('slow')"], cwd=Path.cwd()),
        artifact_dir=tmp_path,
    )

    assert result.status == "failed"
    assert result.returncode == -1
    assert Path(result.stdout_path).read_text(encoding="utf-8") == "partial stdout\n"
    stderr_text = Path(result.stderr_path).read_text(encoding="utf-8")
    assert "timed out after 300 seconds" in stderr_text
    assert "partial stderr" in stderr_text


def test_run_full_suite_allows_more_than_the_smoke_check_timeout(tmp_path: Path, monkeypatch) -> None:
    def fake_run(command, **kwargs):
        assert kwargs["timeout"] > 300
        return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

    monkeypatch.setattr(static_gates, "_run_captured", fake_run)
    root_gate = build_default_gate_commands(enabled_streams=("python",), repo_root=tmp_path, build_output_dir=tmp_path)[
        0
    ]

    assert run_gate_command(root_gate, tmp_path).status == "passed"


def test_python_and_ansible_streams_enable_expected_gate_ids(tmp_path: Path) -> None:
    gates = build_default_gate_commands(
        enabled_streams=("python", "ansible"), repo_root=Path("/repo"), build_output_dir=tmp_path
    )
    gate_ids = {gate.gate_id for gate in gates}

    assert "root-non-e2e-tests" in gate_ids
    assert "static-parity-tests" in gate_ids
    assert "python-cli-smoke" in gate_ids
    assert "collection-build-install" in gate_ids
    assert "collection-playbook-syntax" in gate_ids
    assert "collection-integration-tests" in gate_ids
    assert "collection-scenario-tests" in gate_ids


def test_root_non_e2e_gate_matches_documented_root_lane(tmp_path: Path) -> None:
    repo_root = Path(__file__).resolve().parents[3]
    testing_guide = (repo_root / "docs/development/testing.md").read_text(encoding="utf-8")
    documented_command = next(
        line for line in testing_guide.splitlines() if line.startswith("python -m pytest tests/ --ignore=")
    )
    gates = build_default_gate_commands(enabled_streams=("python",), repo_root=repo_root, build_output_dir=tmp_path)
    root_gate = next(gate for gate in gates if gate.gate_id == "root-non-e2e-tests")

    assert root_gate.command == shlex.split(documented_command)


@pytest.mark.parametrize(
    ("lane", "parallel", "needs_collection_path"),
    [("unit", True, False), ("integration", True, True), ("scenario", False, True)],
)
def test_collection_pytest_gate_uses_ci_execution_settings(
    lane: str, parallel: bool, needs_collection_path: bool, tmp_path: Path
) -> None:
    repo_root = Path("/repo")
    gates = build_default_gate_commands(enabled_streams=("ansible",), repo_root=repo_root, build_output_dir=tmp_path)
    command = next(gate.command for gate in gates if gate.gate_id == f"collection-{lane}-tests")
    path_assignment = "ANSIBLE_COLLECTIONS_PATH=" + os.pathsep.join(
        (str(repo_root), str(Path.home() / ".ansible/collections"))
    )
    pytest_args = command[command.index("pytest") + 1 :]

    assert Path(pytest_args[0]) == Path(f"ansible_collections/tomazb/acm_switchover/tests/{lane}")
    assert "PYTHONPATH=." in command
    assert pytest_args[1] == "-q"
    assert pytest_args[2:] == (["-n", "auto", "--dist", "worksteal"] if parallel else [])
    assert (path_assignment in command) is needs_collection_path


def test_ansible_stream_includes_restore_only_syntax_gate(tmp_path: Path) -> None:
    gates = build_default_gate_commands(
        enabled_streams=("ansible",), repo_root=Path("/repo"), build_output_dir=tmp_path
    )
    restore_only_gates = [
        gate
        for gate in gates
        if gate.gate_id == "collection-playbook-syntax" and any("restore_only.yml" in part for part in gate.command)
    ]

    assert restore_only_gates


def test_bash_only_profile_still_runs_local_root_gate(tmp_path: Path) -> None:
    gates = build_default_gate_commands(enabled_streams=("bash",), repo_root=Path("/repo"), build_output_dir=tmp_path)
    assert [gate.gate_id for gate in gates] == ["root-non-e2e-tests"]


def test_run_gate_command_rejects_unredacted_secret_output(tmp_path: Path) -> None:
    artifacts = ReleaseArtifacts.create(root=tmp_path, run_id="run-1")
    result = run_gate_command(
        GateCommand(
            gate_id="sample", label="secret", command=["python", "-c", "print('token: abc123')"], cwd=Path.cwd()
        ),
        artifact_dir=artifacts.run_dir / "static-gates",
    )

    assert result.status == "failed"
    assert result.returncode == 0
    assert Path(result.stdout_path).read_text(encoding="utf-8") == ""
    assert "rejected by the sanitizer" in Path(result.stderr_path).read_text(encoding="utf-8")
    assert "static-gates/sample-secret.stdout" in (artifacts.run_dir / "redaction.json").read_text(encoding="utf-8")


def _alive(pid: int) -> bool:
    try:
        state = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0]
    except OSError:
        return False
    return state != "Z"


def test_timeout_kills_whole_process_group(tmp_path: Path) -> None:
    pidfile = tmp_path / "child.pid"
    script = (
        "import subprocess,sys,time;"
        f"c=subprocess.Popen([sys.executable,'-c','import time;time.sleep(120)']);"
        f"open({str(pidfile)!r},'w').write(str(c.pid));time.sleep(120)"
    )
    result = run_gate_command(
        GateCommand("grp", "timeout", ["python", "-c", script], Path.cwd(), timeout_seconds=2), tmp_path / "gates"
    )
    assert result.status == "failed" and result.returncode == -1
    child = int(pidfile.read_text())
    deadline = time.monotonic() + 3
    while _alive(child) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not _alive(child), "descendant of the timed-out gate survived"


def test_term_grace_period_is_honoured_when_leader_exits_immediately(tmp_path: Path) -> None:
    ready = tmp_path / "ready"
    clean = tmp_path / "child-exited-cleanly"
    child_script = tmp_path / "child.py"
    child_script.write_text(
        "import signal, sys, time, pathlib\n"
        f"ready = pathlib.Path({str(ready)!r})\n"
        f"clean = pathlib.Path({str(clean)!r})\n"
        "def handler(*args):\n    time.sleep(1)\n    clean.write_text('ok')\n    sys.exit(0)\n"
        "signal.signal(signal.SIGTERM, handler)\n"
        "ready.write_text('1')\n"
        "time.sleep(120)\n"
    )
    leader = (
        "import signal, subprocess, sys, time, pathlib\n"
        f"p = subprocess.Popen([sys.executable, {str(child_script)!r}])\n"
        f"while not pathlib.Path({str(ready)!r}).exists():\n    time.sleep(0.05)\n"
        "signal.signal(signal.SIGTERM, lambda *a: sys.exit(0))\n"
        "time.sleep(120)\n"
    )
    result = run_gate_command(
        GateCommand("grace", "term", ["python", "-c", leader], Path.cwd(), timeout_seconds=3), tmp_path / "gates"
    )
    assert result.returncode == -1
    assert clean.exists(), "child was SIGKILLed before its SIGTERM grace period elapsed"


def test_split_utf8_sequence_then_timeout_does_not_crash(tmp_path: Path) -> None:
    script = "import os,time;os.write(1, b'ok \\xe2\\x82');time.sleep(30)"
    result = run_gate_command(
        GateCommand("utf8", "split", ["python", "-c", script], Path.cwd(), timeout_seconds=1), tmp_path / "gates"
    )
    assert result.status == "failed" and result.returncode == -1
    assert Path(result.stdout_path).read_text(encoding="utf-8").startswith("ok ")


def test_pipe_holder_outside_the_group_cannot_stall_the_runner(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(static_gates, "POST_KILL_DRAIN_SECONDS", 1)
    pidfile = tmp_path / "holder.pid"
    script = (
        "import os,time\n"
        "pid = os.fork()\n"
        "if pid == 0:\n"
        "    os.setsid()\n"
        f"    open({str(pidfile)!r}, 'w').write(str(os.getpid()))\n"
        "    time.sleep(30)\n"
        "else:\n"
        "    time.sleep(30)\n"
    )
    started = time.monotonic()
    try:
        result = run_gate_command(
            GateCommand("hold", "pipe", ["python", "-c", script], Path.cwd(), timeout_seconds=2), tmp_path / "gates"
        )
        elapsed = time.monotonic() - started
    finally:
        if pidfile.exists():
            try:
                os.kill(int(pidfile.read_text()), 9)
            except (OSError, ValueError):
                pass
    assert result.status == "failed" and result.returncode == -1
    assert elapsed < 15, "runner stalled on a pipe held outside the process group"


@pytest.mark.parametrize("newline", ["\n", "\r\n", "\r"], ids=["lf", "crlf", "cr-only"])
@pytest.mark.parametrize("diagnostics", [False, True], ids=["diag-off", "diag-on"])
def test_secret_with_any_line_ending_is_withheld(tmp_path: Path, newline: str, diagnostics: bool) -> None:
    (tmp_path / "redaction.json").write_text(
        '{"schema_version": 1, "status": "not_applicable", "scanned_artifacts": [], "rejected_artifacts": []}'
    )
    script = (
        "import sys;"
        f"nl={newline!r};"
        "sys.stdout.buffer.write(('apiVersion: v1'+nl+'kind: Secret'+nl+'data:'+nl+'  password: hunter2-clear'+nl).encode())"
    )
    result = run_gate_command(
        GateCommand("sec", "nl", ["python", "-c", script], Path.cwd()),
        tmp_path / "static-gates",
        rejection_diagnostics=diagnostics,
    )
    assert result.status == "failed"
    stored = Path(result.stdout_path).read_text() + Path(result.stderr_path).read_text()
    assert "hunter2-clear" not in stored
    assert "hunter2-clear" not in str(getattr(result, "diagnostics", ""))


def test_cr_only_secret_is_withheld_on_the_timeout_path_too(tmp_path: Path) -> None:
    (tmp_path / "redaction.json").write_text(
        '{"schema_version": 1, "status": "not_applicable", "scanned_artifacts": [], "rejected_artifacts": []}'
    )
    script = (
        "import sys,time;"
        "sys.stdout.buffer.write(b'kind: Secret\\rdata:\\r  password: hunter2-clear\\r');sys.stdout.flush();time.sleep(30)"
    )
    result = run_gate_command(
        GateCommand("sec", "cr-timeout", ["python", "-c", script], Path.cwd(), timeout_seconds=1),
        tmp_path / "static-gates",
    )
    assert result.status == "failed" and result.returncode == -1
    assert "hunter2-clear" not in Path(result.stdout_path).read_text() + Path(result.stderr_path).read_text()
