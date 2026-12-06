"""Static guardrails for CI and local test runner behavior."""

import configparser
import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from packaging.requirements import Requirement
from packaging.utils import canonicalize_name
from packaging.version import Version

REPO_ROOT = Path(__file__).resolve().parents[1]
CI_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "ci-cd.yml"
COLLECTION_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "ansible-collection-foundation.yml"
CONTAINER_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "container-build.yml"
SECURITY_WORKFLOW = REPO_ROOT / ".github" / "workflows" / "security.yml"
RUN_TESTS = REPO_ROOT / "run_tests.sh"
AGENT_INSTRUCTIONS = REPO_ROOT / "AGENTS.md"
SETUP_CFG = REPO_ROOT / "setup.cfg"
REQUIREMENTS_DEV = REPO_ROOT / "requirements-dev.txt"

# Matches the AGENTS.md line that documents where agent worktrees are created, e.g.
# "Use one isolated `.claude/worktrees/thermos-*` worktree and one branch per PR."
DOCUMENTED_WORKTREE_DIR = re.compile(r"isolated `([^`]+/worktrees)/[^`]*` worktree")


def _documented_worktree_directory() -> Path:
    match = DOCUMENTED_WORKTREE_DIR.search(AGENT_INSTRUCTIONS.read_text())
    assert match, "AGENTS.md no longer documents where agent worktrees are created"

    documented = Path(match.group(1))
    assert not documented.is_absolute()
    assert ".." not in documented.parts
    return documented


def test_root_ci_excludes_e2e_tests_by_marker():
    text = CI_WORKFLOW.read_text()

    assert '-m "not e2e"' in text or "-m 'not e2e'" in text
    assert "--ignore=tests/release" in text
    assert "python -m pytest tests/release -q" in text


COLLECTION_PLAYBOOK_DIR = "ansible_collections/tomazb/acm_switchover/playbooks"


def _strip_shell_comments(script: str) -> str:
    """Drop shell comments, whole-line and inline.

    Removing only whole-line comments leaves `ansible-playbook "$p" # --syntax-check`
    looking like a syntax check, because a line-scanning pattern reaches the flag
    inside the comment. Stripping from the `#` token onwards fails closed: text
    that is not executed cannot satisfy any assertion below.
    """
    return "\n".join(re.sub(r"(?<!\S)#.*$", "", line) for line in script.splitlines())


def _foundation_run_scripts() -> list:
    """Return the gating foundation job's executable shell, with comments removed.

    Reading the workflow as raw text would accept a command that has been
    commented out or moved into an `echo`, so coverage is judged only from what
    the runner would actually execute. Only the foundation job counts: a check
    moved to another (optional or disabled) job no longer gates the lanes.
    """
    workflow = yaml.safe_load(COLLECTION_WORKFLOW.read_text())
    return [_executable_shell(step["run"]) for step in workflow["jobs"]["foundation"]["steps"] if step.get("run")]


# A command must be the thing being run, not a word inside an `echo`, a comment,
# or another command's arguments. Anchoring to the start of a line, after any
# environment assignments, is what separates "CI runs this" from "this text
# appears in the file".
_ENV_PREFIX = r"(?:[A-Za-z_][A-Za-z0-9_]*=\S*[ \t]+)*"
_PLAYBOOK_COMMAND = rf"(?m)^[ \t]*{_ENV_PREFIX}(?:sudo[ \t]+|time[ \t]+)?ansible-playbook[ \t]+"
_PYTEST_COMMAND = rf"(?m)^[ \t]*{_ENV_PREFIX}(?:python[0-9.]*[ \t]+-m[ \t]+)?pytest[ \t]+"

# The loop body is what runs per playbook; a command after `done` runs once, with
# the loop variable holding only its final value.
_PLAYBOOK_LOOP = re.compile(
    r"for[ \t]+(?P<var>\w+)[ \t]+in[ \t]+[^\n;]*" + re.escape(COLLECTION_PLAYBOOK_DIR) + r"/\*\.yml[ \t]*;?[ \t]*\n?"
    r"[ \t]*do\b(?P<body>.*?)\bdone\b",
    re.DOTALL,
)


def _syntax_checked_playbooks(scripts: list, playbook_names: set) -> set:
    """Names of playbooks an executed `ansible-playbook --syntax-check` would reach."""
    covered = set()
    for script in scripts:
        # Glob form: the check must run *inside* a loop over the collection's own
        # playbook directory, driven by that loop's variable.
        for match in _PLAYBOOK_LOOP.finditer(script):
            variable = match.group("var")
            fed_to_check = _PLAYBOOK_COMMAND + rf"\"?\$\{{?{variable}\}}?\"?[^\n]*--syntax-check"
            if re.search(fed_to_check, match.group("body")):
                covered |= playbook_names
        # Explicit form: an executed invocation naming the playbook by its full path.
        for name in playbook_names:
            named = rf"[^\n]*{re.escape(COLLECTION_PLAYBOOK_DIR)}/{re.escape(name)}[^\n]*--syntax-check"
            if re.search(_PLAYBOOK_COMMAND + named, script):
                covered.add(name)
    return covered


def _runs_pytest_for(scripts: list, path_fragment: str) -> bool:
    """Whether an executed pytest command targets the given path."""
    pattern = _PYTEST_COMMAND + rf"[^\n]*{re.escape(path_fragment)}"
    return any(re.search(pattern, script) for script in scripts)


def test_syntax_check_detection_ignores_non_executed_text():
    """Regression cases for the guardrail's own detection logic.

    Each script below mentions a syntax check without running one. If any is
    reported as covered, the guardrail would pass after CI stopped checking
    playbooks, which is the failure mode it exists to prevent.
    """
    names = {"restore_only.yml"}
    glob_path = COLLECTION_PLAYBOOK_DIR
    not_executed = {
        "echoed": f"echo ansible-playbook {glob_path}/restore_only.yml --syntax-check",
        "whole-line comment": f"# ansible-playbook {glob_path}/restore_only.yml --syntax-check",
        "trailing comment": f'echo "skipped"  # ansible-playbook {glob_path}/restore_only.yml --syntax-check',
        "flag only inside an inline comment": (
            f"for playbook in {glob_path}/*.yml; do\n" '  ansible-playbook "${playbook}" # --syntax-check\n' "done"
        ),
        "loop echoed only": (
            f"for playbook in {glob_path}/*.yml; do\n" '  echo ansible-playbook "${playbook}" --syntax-check\n' "done"
        ),
        "check runs after the loop, not inside it": (
            f"for playbook in {glob_path}/*.yml; do\n"
            '  echo "${playbook}"\n'
            "done\n"
            'ansible-playbook "${playbook}" --syntax-check'
        ),
        "loop over a different playbook directory": (
            "for playbook in some/other/playbooks/*.yml; do\n"
            '  ansible-playbook "${playbook}" --syntax-check\n'
            "done"
        ),
        "explicit invocation from a different directory": (
            f"ansible-playbook some/other/playbooks/restore_only.yml --syntax-check"
        ),
        "argument of another command": f"grep ansible-playbook {glob_path}/restore_only.yml --syntax-check",
    }

    for label, script in not_executed.items():
        assert (
            _syntax_checked_playbooks([_strip_shell_comments(script)], names) == set()
        ), f"{label} should not count as a syntax check"

    executed = {
        "explicit": f"ansible-playbook {glob_path}/restore_only.yml --syntax-check",
        "loop": (f"for playbook in {glob_path}/*.yml; do\n" '  ansible-playbook "${playbook}" --syntax-check\n' "done"),
        "loop with piped output": (
            f"for playbook in {glob_path}/*.yml; do\n"
            '  ansible-playbook "${playbook}" --syntax-check 2>&1 | tee -a "${log}" || status=1\n'
            "done"
        ),
    }

    for label, script in executed.items():
        assert (
            _syntax_checked_playbooks([_strip_shell_comments(script)], names) == names
        ), f"{label} should count as a syntax check"


def test_pytest_detection_requires_an_executed_command():
    """`tests/integration/` appearing in an echo or comment is not a test run."""
    path = "ansible_collections/tomazb/acm_switchover/tests/integration/"

    assert not _runs_pytest_for([_strip_shell_comments(f"echo pytest {path}")], path)
    assert not _runs_pytest_for([_strip_shell_comments(f"# pytest {path} -q")], path)
    assert not _runs_pytest_for([_strip_shell_comments(f'echo "would run {path}"')], path)

    assert _runs_pytest_for([f"pytest {path} -q"], path)
    assert _runs_pytest_for([f"PYTHONPATH=. pytest {path} -q"], path)
    assert _runs_pytest_for([f"PYTHONPATH=. python -m pytest {path} -q"], path)


def test_collection_ci_covers_every_shipped_playbook_and_runtime_tests():
    """Collection CI must actually execute a syntax check for every shipped playbook.

    The workflow may enumerate playbooks individually or iterate them with a
    glob, so this asserts the coverage property rather than any one literal
    command: a hand-maintained list can fall behind the shipped set, and a glob
    that has been commented out still leaves its text in the file.
    """
    playbook_dir = REPO_ROOT / "ansible_collections" / "tomazb" / "acm_switchover" / "playbooks"
    playbook_names = {playbook.name for playbook in playbook_dir.glob("*.yml")}

    assert playbook_names, "the collection should ship playbooks"
    # restore_only.yml regressed out of CI coverage once; name it so the
    # set-based assertion below cannot pass vacuously if the playbook is dropped.
    assert "restore_only.yml" in playbook_names

    scripts = _foundation_run_scripts()
    uncovered = playbook_names - _syntax_checked_playbooks(scripts, playbook_names)
    assert not uncovered, f"collection CI does not syntax-check: {', '.join(sorted(uncovered))}"

    for suite in ("tests/integration/", "tests/scenario/"):
        path = f"ansible_collections/tomazb/acm_switchover/{suite}"
        assert _runs_pytest_for(scripts, path), f"collection CI does not run pytest against {path}"


def test_collection_ci_installs_kubernetes_runtime_for_live_module_boundary():
    text = COLLECTION_WORKFLOW.read_text()

    assert f'"kubernetes>={_declared_kubernetes_floor(COLLECTION_REQUIREMENTS)}"' in text


def test_ci_version_check_uses_runtime_version_metadata():
    text = CI_WORKFLOW.read_text()

    assert 'grep -q "version.*1.0.0"' not in text
    assert "from lib import __version__, __version_date__" in text


def test_github_actions_use_node24_action_versions():
    workflow_text = "\n".join(path.read_text() for path in sorted((REPO_ROOT / ".github" / "workflows").glob("*.yml")))

    assert "actions/checkout@v4" not in workflow_text
    assert "actions/setup-python@v5" not in workflow_text
    assert "actions/checkout@v6" in workflow_text
    assert "actions/setup-python@v6" in workflow_text


def test_run_tests_quality_gates_are_explicit_and_scoped():
    text = RUN_TESTS.read_text()

    assert 'STRICT_QUALITY="${STRICT_QUALITY:-1}"' in text
    assert "QUALITY_PATHS=" in text
    assert "ansible_collections/tomazb/acm_switchover/plugins" in text
    assert "ansible_collections/tomazb/acm_switchover/tests" in text
    assert "tests" in text
    assert "black --check --line-length 120 ." not in text
    assert "isort --check-only --profile black --line-length 120 ." not in text


def test_release_framework_ci_job_is_explicit_and_not_overstated():
    text = CI_WORKFLOW.read_text()

    assert "Release Readiness" not in text
    assert "Release Framework Tests" in text
    assert "permissions:\n      contents: read" in text
    assert "persist-credentials: false" in text


def test_run_tests_executes_release_framework_explicitly():
    text = RUN_TESTS.read_text()

    assert "--ignore=tests/release" in text
    assert "python -m pytest tests/release -q" in text


def test_agent_instructions_document_a_worktree_directory():
    _documented_worktree_directory()


def test_flake8_excludes_the_documented_worktree_directory(tmp_path):
    """Prove `flake8 .` skips the documented worktree location using the real setup.cfg.

    CI and run_tests.sh both invoke `flake8 .` from the repository root. flake8 resolves
    any exclude pattern containing a path separator against the current working directory,
    so this reproduces that layout in a throwaway tree instead of grepping setup.cfg for a
    string that may not actually match anything.
    """
    pytest.importorskip("flake8")
    documented = _documented_worktree_directory()

    shutil.copy(SETUP_CFG, tmp_path / "setup.cfg")
    tmp_root = tmp_path.resolve()
    worktree_probe = (tmp_root / documented / "probe-slice" / "probe.py").resolve()
    assert worktree_probe.is_relative_to(tmp_root)
    worktree_probe.parent.mkdir(parents=True)
    worktree_probe.write_text("undefined_name_inside_worktree\n")
    (tmp_root / "probe.py").write_text("undefined_name_at_repo_root\n")

    result = subprocess.run(
        [sys.executable, "-m", "flake8", ".", "--select=F821"],
        cwd=tmp_root,
        capture_output=True,
        text=True,
        check=False,
    )

    # Control: flake8 really scanned this tree, so an absent worktree finding means excluded.
    assert "undefined_name_at_repo_root" in result.stdout, result.stdout + result.stderr
    assert "undefined_name_inside_worktree" not in result.stdout, result.stdout + result.stderr


# `-n auto`, `-nauto`, `--numprocesses=4`, `--dist worksteal`, `--dist=load`, `--tx 4*popen`, also
# at the start of a quoted or assigned value (`PYTEST_ADDOPTS="-n auto"`). The lookbehind keeps
# `--no-header` and the like from matching on their inner `-n`.
_XDIST_OPTION = re.compile(r"(?<![^\s\"'=])(?:-n|--numprocesses|--dist|--tx)(?=[\s=\"']|[0-9a-z])")
_PARALLEL_FLAGS = ("-n auto", "--dist worksteal")
_OTHER_PYTEST_CONFIGS = ("pytest.ini", ".pytest.ini", "pytest.toml", ".pytest.toml", "pyproject.toml", "tox.ini")


def _executable_shell(script: str) -> str:
    """Shell text as it runs: comments removed, then backslash continuations joined.

    Comments go first because a backslash at the end of a comment does not continue the line.
    """
    return _strip_shell_comments(script).replace("\\\n", " ")


def _workflow_run_scripts(path: Path) -> list:
    workflow = yaml.safe_load(path.read_text())
    return [
        _executable_shell(step["run"])
        for job in workflow["jobs"].values()
        for step in job.get("steps", [])
        if step.get("run")
    ]


def _workflow_pytest_addopts(path: Path) -> list:
    """Every PYTEST_ADDOPTS value a workflow sets at workflow, job, or step level."""
    workflow = yaml.safe_load(path.read_text())
    scopes = [workflow]
    for job in workflow["jobs"].values():
        scopes.append(job)
        scopes.extend(job.get("steps", []))
    return [str(scope["env"]["PYTEST_ADDOPTS"]) for scope in scopes if "PYTEST_ADDOPTS" in (scope.get("env") or {})]


def _executed_pytest_lines(scripts: list) -> list:
    command = re.compile(_PYTEST_COMMAND)
    return [line.strip() for script in scripts for line in script.splitlines() if command.match(line)]


def test_xdist_option_detection():
    parallel = (
        "pytest x -n auto",
        "pytest x -nauto",
        "pytest x --numprocesses=4",
        "pytest x --dist=load",
        "pytest x --tx 4*popen",
        'export PYTEST_ADDOPTS="-n auto"',
        "PYTEST_ADDOPTS=-n2 pytest x",
        'addopts = ["-n", "auto"]',
    )
    for line in parallel:
        assert _XDIST_OPTION.search(line), line
    for line in ('pytest tests/ -m "not e2e" -q', "pytest x --no-header", "pytest x -q"):
        assert not _XDIST_OPTION.search(line), line
    # A continuation line and a trailing comment are judged as the shell runs them.
    assert _XDIST_OPTION.search(_executable_shell("pytest tests/release -q \\\n  -n auto"))
    assert not _XDIST_OPTION.search(_executable_shell("pytest tests/e2e/ -q  # never add -n auto"))
    # A backslash ending a comment does not continue it: the next line still runs.
    assert _XDIST_OPTION.search(_executable_shell("# keep this lane serial \\\npytest tests/release -q -n auto"))


def test_xdist_runs_only_on_the_documented_parallel_lanes():
    """Surfaces 1, 3 and 4 run under xdist; every other pytest lane stays serial.

    Release helpers and certification are not designed or validated for distributed execution:
    ordinary scheduling runs live certification beside parallel helpers, and `--dist each` can
    duplicate live scenarios under distinct run IDs rather than failing on an artifact collision.
    E2E phases chain through class-level state. The conftest guards refuse both at runtime; this
    keeps the maintained entrypoints' side of that boundary executable.
    """
    root_lane = "tests/ --ignore=tests/release"
    ci_lines = _executed_pytest_lines(_workflow_run_scripts(CI_WORKFLOW))
    collection_lines = _executed_pytest_lines(_workflow_run_scripts(COLLECTION_WORKFLOW))

    # The unit or integration directory as a whole. The dedicated compatibility-contract step
    # names one file and stays serial (the unit directory run also collects that file).
    collection_lane = re.compile(r"acm_switchover/tests/(?:unit|integration)/(?:\s|$)")

    def is_parallel_lane(line: str) -> bool:
        return root_lane in line or bool(collection_lane.search(line))

    parallel = [line for line in ci_lines + collection_lines if is_parallel_lane(line)]
    serial = [line for line in ci_lines + collection_lines if not is_parallel_lane(line)]
    # Surface 1 and the collection unit directory each run once more at their declared
    # `kubernetes` floor (#358: kubernetes-min-client-cli / -collection), so 3 + 2 lanes.
    assert len(parallel) == 5, parallel
    for line in parallel:
        for flag in _PARALLEL_FLAGS:
            assert flag in line, f"{flag!r} missing from parallel lane: {line}"
    assert any("tests/release" in line for line in serial), serial
    assert any("tests/scenario/" in line for line in serial), serial
    # The compatibility contract runs twice by design: serially in its dedicated step (under the
    # exported ANSIBLE_COLLECTIONS_PATH), and again inside the parallel unit directory run.
    assert any("test_compatibility_contract.py" in line for line in serial), serial
    compatibility_contract = (
        REPO_ROOT / "ansible_collections/tomazb/acm_switchover/tests/unit/test_compatibility_contract.py"
    )
    assert compatibility_contract.exists(), "the unit directory run no longer collects the compatibility contract"
    for line in serial:
        assert not _XDIST_OPTION.search(line), f"serial lane must not use xdist: {line}"
    for path in (CI_WORKFLOW, COLLECTION_WORKFLOW):
        script_lines = [line for script in _workflow_run_scripts(path) for line in script.splitlines()]
        addopts = _workflow_pytest_addopts(path) + [line for line in script_lines if "PYTEST_ADDOPTS" in line]
        for value in addopts:
            assert not _XDIST_OPTION.search(value), f"{path.name} sets xdist through PYTEST_ADDOPTS: {value}"

    runner = _executable_shell(RUN_TESTS.read_text()).splitlines()
    root_args = [line.strip() for line in runner if line.strip().startswith("pytest_args=(")]
    assert len(root_args) == 1, root_args
    for flag in _PARALLEL_FLAGS:
        assert flag in root_args[0]
    runner_pytest = _executed_pytest_lines(runner)
    assert any("tests/release" in line for line in runner_pytest), runner_pytest
    assert any("tests/e2e/" in line for line in runner_pytest), runner_pytest
    for line in runner_pytest + [line for line in runner if "PYTEST_ADDOPTS" in line]:
        assert not _XDIST_OPTION.search(line), f"run_tests.sh serial lane must not use xdist: {line}"

    declared = [line.strip() for line in REQUIREMENTS_DEV.read_text().splitlines() if line.startswith("pytest-xdist")]
    assert len(declared) == 1, declared
    install = [
        line
        for script in _workflow_run_scripts(COLLECTION_WORKFLOW)
        for line in script.splitlines()
        if re.match(r"\s*pip install\b", line) and "ansible-core" in line
    ]
    assert len(install) == 1, install
    assert f'"{declared[0]}"' in install[0], f"the collection workflow must install {declared[0]}: {install[0]}"

    config = configparser.ConfigParser()
    config.read(SETUP_CFG)
    assert not _XDIST_OPTION.search(config.get("tool:pytest", "addopts")), "xdist must not be enabled globally"
    # pytest prefers these files over setup.cfg, so one of them could enable xdist globally.
    for name in _OTHER_PYTEST_CONFIGS:
        other = REPO_ROOT / name
        assert not other.exists() or not _XDIST_OPTION.search(other.read_text()), f"{name} enables xdist"


def _run_pytest(*args: str, addopts: str = "") -> subprocess.CompletedProcess:
    """Run pytest in a fresh process with no inherited pytest, E2E or release configuration."""
    env = {key: value for key, value in os.environ.items() if not key.startswith(("PYTEST_", "E2E_", "ACM_RELEASE"))}
    if addopts:
        env["PYTEST_ADDOPTS"] = addopts
    return subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "--color=no", *args],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=300,
    )


# Cheap real runs, no clusters and no release profile. They execute pytest_runtest_setup, which
# --collect-only never calls, so a guard that also refused serial runs would fail them.
_E2E_REAL_RUN = ("tests/e2e/test_e2e_monitoring.py", "-m", "e2e")
_RELEASE_REAL_RUN = ("tests/release/test_options.py", "tests/release/test_release_certification.py")


def _summary(result: subprocess.CompletedProcess) -> str:
    return [line for line in (result.stdout + result.stderr).splitlines() if line.strip()][-1]


def _assert_every_selected_test_refused(result: subprocess.CompletedProcess, message: str) -> None:
    """Every selected test errored in setup with the serial-only message; none passed or skipped.

    The exit code rules out a usage or collection error, and the summary rules out a guard that
    fired for only some items or after a skip marker had already been applied.
    """
    output = result.stdout + result.stderr
    summary = _summary(result)
    assert result.returncode == pytest.ExitCode.TESTS_FAILED, output
    assert message in " ".join(output.split())
    assert "error" in summary and "passed" not in summary and "skipped" not in summary, summary


@pytest.mark.parametrize(
    "args, needs_xdist",
    [
        pytest.param(_E2E_REAL_RUN, False, id="serial-e2e"),
        pytest.param((*_E2E_REAL_RUN, "-n", "0"), True, id="n0-e2e"),
        pytest.param(_RELEASE_REAL_RUN, False, id="serial-release"),
        pytest.param((*_RELEASE_REAL_RUN, "-n", "0"), True, id="n0-release"),
        pytest.param(
            (
                "tests/",
                "--ignore=tests/release",
                "--ignore=tests/ansible_engine",
                "-m",
                "not e2e",
                "--collect-only",
                "-n",
                "2",
            ),
            True,
            id="root-lane-collect-only",
        ),
        pytest.param(("tests/release", "--collect-only", "-n", "2"), True, id="release-collect-only"),
        pytest.param(("tests/e2e", "-m", "not e2e", "-n", "2"), True, id="unmarked-e2e-helpers-parallel"),
    ],
)
def test_serial_lane_guards_leave_serial_and_unguarded_runs_alone(args, needs_xdist):
    if needs_xdist:
        pytest.importorskip("xdist")
    result = _run_pytest(*args)
    assert result.returncode == 0, result.stdout + result.stderr
    if "--collect-only" not in args:
        assert "passed" in _summary(result), _summary(result)


@pytest.mark.parametrize(
    "args, addopts",
    [
        pytest.param(("tests/e2e", "-m", "e2e", "-n", "2"), "", id="e2e-dir-n2"),
        pytest.param(
            ("-m", "e2e", "-n", "2", "--ignore=tests/release", "--ignore=tests/ansible_engine"), "", id="testpaths-n2"
        ),
        pytest.param(
            ("tests/", "--ignore=tests/release", "--ignore=tests/ansible_engine", "-m", "e2e", "-n", "2"),
            "",
            id="tests-dir-n2",
        ),
        pytest.param(("tests/e2e", "-m", "e2e", "--numprocesses=2"), "", id="numprocesses"),
        pytest.param(("tests/e2e", "-m", "e2e", "--dist", "load", "--tx", "2*popen"), "", id="dist-tx"),
        pytest.param(
            ("-m", "e2e", "--ignore=tests/release", "--ignore=tests/ansible_engine"), "-n 2", id="pytest-addopts"
        ),
    ],
)
def test_e2e_guard_refuses_every_e2e_test_under_xdist(args, addopts):
    """The runtime half of the serial E2E contract, however the e2e tests were selected.

    tests/e2e/conftest.py fails each e2e-marked item in an xdist worker before pytest's own
    setup, so no fixture, cluster client, or test body runs. Without it, these runs execute the
    suite: fixture-driven skips and passes, and on a host with E2E contexts set, live phases split
    across workers.
    """
    pytest.importorskip("xdist")
    from tests.e2e.conftest import E2E_SERIAL_ONLY_MESSAGE

    _assert_every_selected_test_refused(_run_pytest(*args, addopts=addopts), E2E_SERIAL_ONLY_MESSAGE)


@pytest.mark.parametrize(
    "args, addopts",
    [
        pytest.param((*_RELEASE_REAL_RUN, "-n", "2"), "", id="release-files-n2"),
        pytest.param((*_RELEASE_REAL_RUN, "--numprocesses=2"), "", id="numprocesses"),
        pytest.param((*_RELEASE_REAL_RUN, "--dist", "load", "--tx", "2*popen"), "", id="dist-tx"),
        pytest.param((*_RELEASE_REAL_RUN, "--dist", "each", "--tx", "2*popen"), "", id="dist-each"),
        pytest.param(_RELEASE_REAL_RUN, "-n 2", id="pytest-addopts"),
        pytest.param(("tests/release", "-n", "2"), "", id="release-dir-n2"),
        pytest.param(
            ("tests/", "--ignore=tests/ansible_engine", "-k", "test_resolve_release_mode_defaults", "-n", "2"),
            "",
            id="tests-dir-helpers",
        ),
        pytest.param(
            ("--ignore=tests/ansible_engine", "-k", "test_resolve_release_mode_defaults", "-n", "2"),
            "",
            id="testpaths-helpers",
        ),
        pytest.param(("--ignore=tests/ansible_engine", "-m", "release", "-n", "2"), "", id="testpaths-certification"),
    ],
)
def test_release_guard_refuses_every_release_test_under_xdist(args, addopts):
    """The runtime half of the serial release contract, for helpers and certification alike.

    tests/release/conftest.py fails each tests/release item in an xdist worker before pytest's own
    setup, so no fixture, profile load, artifact directory, or scenario runs. No profile is given:
    the certification item must be refused rather than skipped, which proves the guard runs before
    the profile skip marker is evaluated. Without the guard, these runs pass and skip.
    """
    pytest.importorskip("xdist")
    from tests.release.conftest import RELEASE_SERIAL_ONLY_MESSAGE

    _assert_every_selected_test_refused(_run_pytest(*args, addopts=addopts), RELEASE_SERIAL_ONLY_MESSAGE)


def test_release_guard_is_scoped_to_release_items():
    """In one distributed session, only tests/release items are refused; other tests still run."""
    pytest.importorskip("xdist")
    from tests.release.conftest import RELEASE_SERIAL_ONLY_MESSAGE

    result = _run_pytest(
        "tests/test_ci_guardrails.py::test_xdist_option_detection", "tests/release/test_options.py", "-n", "2"
    )
    summary = _summary(result)
    assert result.returncode == pytest.ExitCode.TESTS_FAILED, result.stdout + result.stderr
    assert RELEASE_SERIAL_ONLY_MESSAGE in " ".join((result.stdout + result.stderr).split())
    # test_options.py holds six helper tests; the guardrail test is the one that must still pass.
    assert "1 passed, 6 errors" in summary and "failed" not in summary, summary


# #358: the Python CLI and the Ansible Collection declare different `kubernetes` floors.
# Each floor is tested in its own resolved environment; these guardrails fail when a
# declared floor, the CI job that tests it, the compatibility authority or the operator
# docs disagree. The lowest-final-release values are proven against the package index by
# the CI jobs themselves.
ROOT_REQUIREMENTS = REPO_ROOT / "requirements.txt"
COLLECTION_REQUIREMENTS_PATH = "ansible_collections/tomazb/acm_switchover/requirements.txt"
COLLECTION_REQUIREMENTS = REPO_ROOT / COLLECTION_REQUIREMENTS_PATH
COMPATIBILITY_DOC = REPO_ROOT / "ansible_collections" / "tomazb" / "acm_switchover" / "docs" / "compatibility.md"
ROOT_KUBERNETES_MIN_RELEASE = "29.0.0"
COLLECTION_KUBERNETES_MIN_RELEASE = "28.1.0"
FLOOR_CONSTRAINT = '-c "$RUNNER_TEMP/kubernetes-floor-constraint.txt"'
OPERATOR_DOCS_CITING_ROOT_FLOOR = (
    REPO_ROOT / "docs" / "getting-started" / "install.md",
    REPO_ROOT / "docs" / "getting-started" / "container.md",
    REPO_ROOT / "docs" / "project" / "summary.md",
    REPO_ROOT / "docs" / "project" / "deliverables.md",
)
R4_06_REAL_LOADER_TESTS = (
    "tests/test_r4_06_snapshot_parity.py",
    "tests/test_post_activation_snapshot.py",
    "tests/test_r4_06_endpoint_parity.py",
    "tests/test_r4_06_kubeconfig_parity.py",
)
R4_06_PARITY_HARNESS = (
    "tests/test_r4_06_snapshot_parity.py",
    "tests/test_r4_06_endpoint_parity.py",
    "tests/test_r4_06_kubeconfig_parity.py",
)


def _requirement(path: Path, name: str) -> Requirement:
    found = []
    for raw in path.read_text().splitlines():
        line = raw.split("#", 1)[0].strip()
        if line:
            requirement = Requirement(line)
            if canonicalize_name(requirement.name) == name:
                found.append(requirement)
    assert len(found) == 1, f"{path} must declare `{name}` exactly once"
    return found[0]


def _declared_kubernetes_floor(path: Path) -> str:
    floors = [spec.version for spec in _requirement(path, "kubernetes").specifier if spec.operator == ">="]
    assert len(floors) == 1, f"{path} must declare exactly one `kubernetes>=X` floor"
    return floors[0]


def _ci_job(job_id: str) -> dict:
    jobs = yaml.safe_load(CI_WORKFLOW.read_text())["jobs"]
    assert job_id in jobs, f"ci-cd.yml lost the {job_id} job"
    return jobs[job_id]


def _job_lines(job_id: str) -> list:
    steps = _ci_job(job_id)["steps"]
    return [
        " ".join(line.split())
        for step in steps
        if step.get("run")
        for line in _executable_shell(step["run"]).splitlines()
        if line.strip()
    ]


def _job_python(job_id: str) -> str:
    versions = [
        str(step["with"]["python-version"])
        for step in _ci_job(job_id)["steps"]
        if str(step.get("uses", "")).startswith("actions/setup-python")
    ]
    assert len(versions) == 1
    return versions[0]


def _foundation_min_lane() -> dict:
    workflow = yaml.safe_load(COLLECTION_WORKFLOW.read_text())
    lanes = [lane for lane in workflow["jobs"]["foundation"]["strategy"]["matrix"]["include"] if lane["lane"] == "min"]
    assert len(lanes) == 1
    return lanes[0]


def test_every_workflow_needs_entry_names_an_existing_job():
    for path in (CI_WORKFLOW, COLLECTION_WORKFLOW):
        jobs = yaml.safe_load(path.read_text())["jobs"]
        for job_id, job in jobs.items():
            needs = job.get("needs", [])
            for need in [needs] if isinstance(needs, str) else needs:
                assert need in jobs, f"{path.name}: job {job_id} needs missing job {need}"
    notify = _ci_job("notify")
    assert {"kubernetes-min-client-cli", "kubernetes-min-client-collection"} <= set(notify["needs"])


def test_declared_floors_and_their_tested_minimum_releases_are_ordered():
    root_floor = _declared_kubernetes_floor(ROOT_REQUIREMENTS)
    collection_floor = _declared_kubernetes_floor(COLLECTION_REQUIREMENTS)

    assert root_floor == ROOT_KUBERNETES_MIN_RELEASE
    assert {str(spec) for spec in _requirement(ROOT_REQUIREMENTS, "urllib3").specifier} == {">=2.6.3", "<3"}
    assert Version(collection_floor) <= Version(COLLECTION_KUBERNETES_MIN_RELEASE) < Version(root_floor)


def test_cli_floor_job_installs_the_complete_root_requirements_at_the_floor():
    job_id = "kubernetes-min-client-cli"
    lines = _job_lines(job_id)
    root_floor = _declared_kubernetes_floor(ROOT_REQUIREMENTS)
    collection_floor = _declared_kubernetes_floor(COLLECTION_REQUIREMENTS)
    filtered_copy = "grep -v -E '^kubernetes' requirements.txt > \"$RUNNER_TEMP/requirements-without-kubernetes.txt\""
    install = f"pip install -r requirements.txt -r requirements-dev.txt {FLOOR_CONSTRAINT}"

    assert f"({root_floor})" in _ci_job(job_id)["name"]
    # The root requirements are read in exactly two places, both verbatim: the filtered copy
    # used only by the below-floor proof, and the install, which takes the file unmodified.
    assert [line for line in lines if re.search(r"requirements(?:-dev)?\.txt", line)] == [
        filtered_copy,
        install,
    ]
    assert not any(re.search(r"\bsed\b|>>", line) for line in lines)
    assert lines[lines.index(install) + 1] == "pip check"
    assert f'echo "kubernetes=={root_floor}" > "$RUNNER_TEMP/kubernetes-floor-constraint.txt"' in lines
    assert f'pip download --no-deps --dest "$RUNNER_TEMP/kubernetes-floor" "kubernetes=={root_floor}"' in lines
    proof = [line for line in lines if line.startswith("output=$(pip install --dry-run")]
    assert proof == [
        'output=$(pip install --dry-run --ignore-installed -r "$RUNNER_TEMP/requirements-without-kubernetes.txt" '
        f'"kubernetes>={collection_floor},<{root_floor}" 2>&1)'
    ]
    assert any("ResolutionImpossible" in line and "depends on urllib3<2" in line for line in lines)
    assert any(line.startswith('python -m pip install "pip==') for line in lines)
    assert any(f"kubernetes.__version__ == '{root_floor}'" in line for line in lines)
    assert any("Version('2.6.3') <= Version(urllib3.__version__) < Version('3')" in line for line in lines)
    suite = [line for line in lines if line.startswith("python -m pytest")]
    assert len(suite) == 1 and suite[0].startswith("python -m pytest tests/ --ignore=tests/release ")
    assert f"--junitxml=pytest-results-kubernetes-min-client-cli-{root_floor}.xml" in suite[0]
    for test in R4_06_REAL_LOADER_TESTS:
        assert (REPO_ROOT / test).is_file() and not test.startswith(("tests/release/", "tests/e2e/"))


def test_collection_floor_job_resolves_only_the_collection_requirements():
    job_id = "kubernetes-min-client-collection"
    lines = _job_lines(job_id)
    floor = _declared_kubernetes_floor(COLLECTION_REQUIREMENTS)
    min_lane = _foundation_min_lane()

    assert f"({COLLECTION_KUBERNETES_MIN_RELEASE})" in _ci_job(job_id)["name"]
    assert _job_python(job_id) == str(min_lane["python"])
    tokens = re.findall(r"[^\s\"']*requirements(?:-dev)?\.txt", "\n".join(lines))
    assert tokens and set(tokens) == {COLLECTION_REQUIREMENTS_PATH}, f"root requirements leak: {tokens}"
    assert (
        f"pip install -r {COLLECTION_REQUIREMENTS_PATH} {FLOOR_CONSTRAINT} "
        f'"ansible-core=={min_lane["ansible_core"]}" pytest "pytest-xdist>=3.2.1,<4"'
    ) in lines
    assert lines.count("pip check") == 2
    assert (
        f'echo "kubernetes=={COLLECTION_KUBERNETES_MIN_RELEASE}" > "$RUNNER_TEMP/kubernetes-floor-constraint.txt"'
        in lines
    )
    assert any(f'"kubernetes>={floor},<{COLLECTION_KUBERNETES_MIN_RELEASE}"' in line for line in lines)
    assert any(line.startswith('python -m pip install "pip==') for line in lines)
    assert "ansible-galaxy collection install -r ansible_collections/tomazb/acm_switchover/requirements.yml" in lines
    assert any(f"kubernetes.__version__ == '{COLLECTION_KUBERNETES_MIN_RELEASE}'" in line for line in lines)
    assert any(
        line.startswith("PYTHONPATH=. python -m pytest ansible_collections/tomazb/acm_switchover/tests/unit/ ")
        for line in lines
    )
    # The parity harness adds only what importing the CLI's `lib` needs, under the same constraint.
    assert f"pip install tenacity rich {FLOOR_CONSTRAINT}" in lines
    harness = [line for line in lines if line.startswith("PYTHONPATH=. python -m pytest -q tests/")]
    assert len(harness) == 1
    for test in R4_06_PARITY_HARNESS:
        assert test in harness[0] and (REPO_ROOT / test).is_file()


def test_compatibility_authority_states_both_floors():
    text = COMPATIBILITY_DOC.read_text()
    root_floor = _declared_kubernetes_floor(ROOT_REQUIREMENTS)
    collection_floor = _declared_kubernetes_floor(COLLECTION_REQUIREMENTS)

    assert (
        f"| Ansible Collection | `requirements.txt` (this collection) | `kubernetes>={collection_floor}` "
        f"| {COLLECTION_KUBERNETES_MIN_RELEASE} | `kubernetes-min-client-collection` |"
    ) in text
    assert (
        f"| Python CLI | repository-root `requirements.txt` | `kubernetes>={root_floor}` "
        f"| {ROOT_KUBERNETES_MIN_RELEASE} | `kubernetes-min-client-cli` |"
    ) in text
    assert "unified with the repository-root" not in text.lower()


def test_operator_docs_cite_the_root_floor():
    root_floor = _declared_kubernetes_floor(ROOT_REQUIREMENTS)
    collection_floor = _declared_kubernetes_floor(COLLECTION_REQUIREMENTS)

    for path in OPERATOR_DOCS_CITING_ROOT_FLOOR:
        text = path.read_text()
        assert f"kubernetes>={root_floor}" in text, path
        assert f"kubernetes>={collection_floor}" not in text, f"{path} cites the collection floor as the CLI's"


def test_collection_requirements_do_not_claim_a_unified_floor():
    assert "unified with the repository-root" not in COLLECTION_REQUIREMENTS.read_text().lower()


# #371: root test jobs run without the Ansible engine. The two parity files that need the real
# engine live in tests/ansible_engine/, whose conftest refuses to run without Ansible, and run in
# their own job on exactly the foundation workflow's lanes. Root jobs prove the engine is absent
# after their installs and before pytest, and exclude that directory explicitly.
ENGINE_LANE = "tests/ansible_engine"
ENGINE_JOB = "ansible-engine-parity"
ROOT_LANE_PREFIX = "tests/ --ignore=tests/release"
ANSIBLE_ABSENCE_PROBE = (
    "python -c 'import importlib.util, sys; sys.exit(\"ansible is importable, but root test jobs must run "
    'without it (#371)" if importlib.util.find_spec("ansible") else 0)\''
)
# Options that would silently narrow what the engine lane runs.
_SELECTION_OPTIONS = ("-k", "-m", "--deselect", "--ignore", "--ignore-glob", "--lf", "--last-failed")


def _step_lines(step: dict) -> list:
    if not step.get("run"):
        return []
    return [" ".join(line.split()) for line in _executable_shell(step["run"]).splitlines() if line.strip()]


def _root_lane_jobs() -> dict:
    """ci-cd.yml jobs that run the root lane, identified by their executed pytest command."""
    jobs = yaml.safe_load(CI_WORKFLOW.read_text())["jobs"]
    return {
        job_id: job
        for job_id, job in jobs.items()
        if any(ROOT_LANE_PREFIX in line for line in _executed_pytest_lines(_workflow_job_scripts(job)))
    }


def _workflow_job_scripts(job: dict) -> list:
    return [_executable_shell(step["run"]) for step in job.get("steps", []) if step.get("run")]


def _pytest_tokens(line: str) -> list:
    """Arguments after `pytest`, with each `${{ ... }}` expression kept inside its argument."""
    tokens = shlex.split(re.sub(r"\$\{\{.*?\}\}", "EXPR", line))
    return tokens[tokens.index("pytest") + 1 :]


def test_root_test_jobs_prove_ansible_is_absent_and_exclude_the_engine_lane():
    root_jobs = _root_lane_jobs()
    # Not a substitute for the structural check below: it stops the check passing vacuously if
    # the root-lane prefix changes and no job is recognized any more.
    assert {"test", "kubernetes-min-client-cli"} <= set(root_jobs), sorted(root_jobs)

    for job_id, job in root_jobs.items():
        step_lines = [_step_lines(step) for step in job["steps"]]
        pytest_steps = [
            index
            for index, lines in enumerate(step_lines)
            if any(ROOT_LANE_PREFIX in line for line in _executed_pytest_lines(lines))
        ]
        assert len(pytest_steps) == 1, f"{job_id}: {pytest_steps}"
        pytest_step = pytest_steps[0]
        install_steps = [
            index for index, lines in enumerate(step_lines) if any("pip install" in line for line in lines)
        ]
        probe_steps = [index for index, lines in enumerate(step_lines) if ANSIBLE_ABSENCE_PROBE in lines]
        assert install_steps, f"{job_id} installs nothing"
        assert len(probe_steps) == 1, f"{job_id} must prove Ansible is absent exactly once: {probe_steps}"
        # A probe before the last install would not see what that install brought in.
        assert max(install_steps) < probe_steps[0] < pytest_step, (job_id, install_steps, probe_steps, pytest_step)

        for lines in step_lines:
            for line in lines:
                if re.match(r"(?:python -m )?pip install\b", line):
                    assert "ansible" not in line.replace("ansible_collections/", ""), f"{job_id}: {line}"

        (suite,) = [line for line in _executed_pytest_lines(step_lines[pytest_step]) if ROOT_LANE_PREFIX in line]
        assert f"--ignore={ENGINE_LANE}" in _pytest_tokens(suite), f"{job_id}: {suite}"


def test_run_tests_proves_ansible_is_absent_and_excludes_the_engine_lane():
    runner = [" ".join(line.split()) for line in _executable_shell(RUN_TESTS.read_text()).splitlines()]
    root_args = [line for line in runner if line.startswith("pytest_args=(")]
    assert len(root_args) == 1, root_args
    assert f"--ignore={ENGINE_LANE}" in shlex.split(root_args[0].removeprefix("pytest_args=(").rstrip(")"))

    install = runner.index("pip install -q -r requirements-dev.txt")
    probe = [index for index, line in enumerate(runner) if line == ANSIBLE_ABSENCE_PROBE]
    suite = runner.index('python -m pytest "${pytest_args[@]}"')
    assert len(probe) == 1, probe
    assert install < probe[0] < suite


def test_ansible_engine_parity_job_runs_only_the_engine_lane_on_the_foundation_lanes():
    job = _ci_job(ENGINE_JOB)
    foundation = yaml.safe_load(COLLECTION_WORKFLOW.read_text())["jobs"]["foundation"]

    assert job["strategy"]["matrix"] == {"include": foundation["strategy"]["matrix"]["include"]}
    assert job["strategy"]["fail-fast"] is False
    assert job["permissions"] == {"contents": "read"}
    assert _job_python(ENGINE_JOB) == "${{ matrix.python }}"

    lines = _job_lines(ENGINE_JOB)
    installs = [line for line in lines if re.match(r"pip install\b", line)]
    assert installs == ['pip install -r requirements.txt "ansible-core==${{ matrix.ansible_core }}" pytest'], installs
    assert "pip check" in lines

    suites = _executed_pytest_lines(lines)
    assert len(suites) == 1, suites
    tokens = _pytest_tokens(suites[0])
    paths = [token for token in tokens if not token.startswith("-")]
    assert paths == [ENGINE_LANE], suites[0]
    assert not [token for token in tokens if token.split("=", 1)[0] in _SELECTION_OPTIONS], suites[0]
    assert (REPO_ROOT / ENGINE_LANE / "conftest.py").is_file()

    assert ENGINE_JOB in _ci_job("notify")["needs"]


def test_engine_lane_refuses_to_run_without_ansible():
    """The engine lane cannot pass vacuously: without Ansible it errors, it never skips.

    Ansible is blocked with a meta-path finder, so this proves the refusal on lanes that do have
    Ansible installed as well as on the no-Ansible root lane.
    """
    script = (
        "import importlib.abc, sys\n"
        "class BlockAnsible(importlib.abc.MetaPathFinder):\n"
        "    def find_spec(self, fullname, path=None, target=None):\n"
        "        if fullname == 'ansible' or fullname.startswith('ansible.'):\n"
        "            raise ModuleNotFoundError(f'blocked {fullname}', name=fullname)\n"
        "sys.meta_path.insert(0, BlockAnsible())\n"
        "import pytest\n"
        f"sys.exit(pytest.main(['{ENGINE_LANE}', '-q', '-rs', '-p', 'no:cacheprovider', '--color=no']))\n"
    )
    env = {key: value for key, value in os.environ.items() if not key.startswith(("PYTEST_", "E2E_", "ACM_RELEASE"))}
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=REPO_ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=300,
    )
    output = result.stdout + result.stderr

    assert result.returncode not in (0, pytest.ExitCode.NO_TESTS_COLLECTED), output
    assert "tests/ansible_engine requires the Ansible engine" in output, output
    assert "passed" not in output and "skipped" not in output, output


def _branch_filter(path: Path, event: str) -> list:
    workflow = yaml.safe_load(path.read_text())
    # PyYAML parses the bare `on` key as boolean True.
    triggers = workflow.get("on", workflow.get(True)) or {}
    return list((triggers.get(event) or {}).get("branches") or [])


def test_release_branch_is_a_ci_target_for_validation_workflows():
    """`release-2.0` needs exact-head CI wherever `ansible` has it."""
    for path in (CI_WORKFLOW, COLLECTION_WORKFLOW, SECURITY_WORKFLOW):
        assert "release-2.0" in _branch_filter(path, "push"), f"{path.name} must run on pushes to release-2.0"
    assert "release-2.0" in _branch_filter(CI_WORKFLOW, "pull_request"), "ci-cd.yml must gate PRs to release-2.0"
    # The collection workflow's pull_request trigger has no branch filter, so it covers every base.
    assert not _branch_filter(COLLECTION_WORKFLOW, "pull_request")


def test_container_build_publishes_only_from_main_and_version_tags():
    workflow = yaml.safe_load(CONTAINER_WORKFLOW.read_text())
    push = (workflow.get("on", workflow.get(True)))["push"]

    assert push["branches"] == ["main"], "container-build.yml must publish only from main pushes"
    assert push["tags"] == ["v*.*.*"]


WORKFLOWS_DIR = REPO_ROOT / ".github" / "workflows"
BRANCH_POLICY_HEADING = "## Repository Identity and Primary Branch"
# The branch policy declares each branch as "`name` is the ... branch".
BRANCH_DECLARATION = re.compile(r"`([^`\s]+)` is the [^`\n]*?\bbranch\b")


def _branches_named_by_policy() -> set:
    """Branches the AGENTS.md branch policy declares, in the form "`name` is the ... branch"."""
    section = AGENT_INSTRUCTIONS.read_text().split(BRANCH_POLICY_HEADING, 1)[1].split("\n## ", 1)[0]
    return set(BRANCH_DECLARATION.findall(section))


def _workflow_branch_filters(paths) -> dict:
    """Each `branches` and `branches-ignore` list under each trigger, keyed "file event key"."""
    filters = {}
    for path in paths:
        workflow = yaml.safe_load(path.read_text())
        # PyYAML parses the bare `on` key as boolean True.
        triggers = workflow.get("on", workflow.get(True))
        if not isinstance(triggers, dict):  # `on: push` and `on: [push]` carry no branch filter
            continue
        for event, config in triggers.items():
            for key in ("branches", "branches-ignore"):
                value = config.get(key) if isinstance(config, dict) else None
                if value is not None:
                    filters[f"{path.name} {event} {key}"] = {value} if isinstance(value, str) else set(value)
    return filters


def test_workflow_branch_filter_reader_sees_every_trigger_and_key(tmp_path):
    workflow = tmp_path / "extra.yaml"
    workflow.write_text(
        "on:\n"
        "  pull_request_target:\n"
        "    branches-ignore: [staging]\n"
        "  push:\n"
        "    branches: main\n"
        "  schedule:\n"
        "    - cron: '0 0 * * *'\n"
    )

    assert _workflow_branch_filters([workflow]) == {
        "extra.yaml pull_request_target branches-ignore": {"staging"},
        "extra.yaml push branches": {"main"},
    }


def test_workflow_branch_filters_name_only_policy_branches():
    """CI triggers match the branch policy: no workflow filter names a branch AGENTS.md does not (#546)."""
    named = _branches_named_by_policy()
    workflows = sorted(WORKFLOWS_DIR.glob("*.y*ml"))
    filters = _workflow_branch_filters(workflows)
    assert {"main", "ansible"} <= named, f"the AGENTS.md branch policy declares no main or ansible branch: {named}"
    assert CI_WORKFLOW in workflows and filters, "no workflow branch filter was found, so nothing was checked"

    unknown = {where: sorted(branches - named) for where, branches in filters.items() if branches - named}
    assert not unknown, f"workflow branch filters name branches the AGENTS.md branch policy does not: {unknown}"


def _push_trigger(path: Path):
    """A workflow's `push` trigger: None when it has none, {} when it has no filters."""
    workflow = yaml.safe_load(path.read_text())
    triggers = workflow.get("on", workflow.get(True))
    if isinstance(triggers, (str, list)):
        return {} if "push" in ([triggers] if isinstance(triggers, str) else triggers) else None
    if not isinstance(triggers, dict) or "push" not in triggers:
        return None
    return triggers["push"] or {}


def _policy_branches_without_push_runs(push: dict, named: set) -> list:
    """Policy branches that a required workflow's `push` trigger does not run on.

    `branches` and `branches-ignore` are the branch filters of `push`, and a required workflow uses
    only `branches`. A `push` with `tags` or `tags-ignore` and no `branches` runs on no branch; a
    `push` with no filter at all runs on every branch.
    """
    assert "branches-ignore" not in push, f"a required workflow must not use branches-ignore on push: {push}"
    branches = push.get("branches")
    if branches is None:
        covered = set() if {"tags", "tags-ignore"} & set(push) else set(named)
    else:
        covered = {branches} if isinstance(branches, str) else set(branches)
    return sorted(set(named) - covered)


def _push_path_filters(push: dict) -> list:
    return sorted({"paths", "paths-ignore"} & set(push))


@pytest.mark.parametrize(
    "triggers, missing",
    [
        ("on: push\n", []),
        ("on: [push, pull_request]\n", []),
        ("on:\n  push:\n", []),
        ("on:\n  push:\n    branches: main\n", ["ansible", "release-2.0"]),
        ("on:\n  push:\n    tags: ['v*']\n", ["ansible", "main", "release-2.0"]),
        ("on:\n  push:\n    tags-ignore: ['v*']\n", ["ansible", "main", "release-2.0"]),
    ],
)
def test_push_coverage_reads_each_form_of_the_push_trigger(tmp_path, triggers, missing):
    workflow = tmp_path / "sample.yml"
    workflow.write_text(triggers)

    assert _policy_branches_without_push_runs(_push_trigger(workflow), {"ansible", "main", "release-2.0"}) == missing


def test_push_coverage_refuses_branches_ignore(tmp_path):
    workflow = tmp_path / "sample.yml"
    workflow.write_text("on:\n  push:\n    branches-ignore: [main]\n")

    with pytest.raises(AssertionError, match="branches-ignore"):
        _policy_branches_without_push_runs(_push_trigger(workflow), {"ansible", "main", "release-2.0"})


def test_validation_workflows_run_on_every_policy_branch():
    """Pushes to every branch the policy declares run the validation workflows (#546).

    The `push` trigger of each one either has no filter or names every policy branch in `branches`;
    it has no `branches-ignore`.
    """
    named = _branches_named_by_policy()
    missing = {}
    for path in (CI_WORKFLOW, COLLECTION_WORKFLOW, SECURITY_WORKFLOW):
        push = _push_trigger(path)
        assert push is not None, f"{path.name} has no push trigger"
        gaps = _policy_branches_without_push_runs(push, named)
        if gaps:
            missing[path.name] = gaps
    assert not missing, f"validation workflows do not run on pushes to these policy branches: {missing}"


@pytest.mark.parametrize(
    "triggers, filters",
    [
        ("on:\n  push:\n    branches: [main]\n", []),
        ("on:\n  push:\n    branches: [main]\n    paths: ['docs/**']\n", ["paths"]),
        ("on:\n  push:\n    paths-ignore: ['docs/**']\n", ["paths-ignore"]),
    ],
)
def test_push_path_filter_reader_sees_paths_and_paths_ignore(tmp_path, triggers, filters):
    workflow = tmp_path / "sample.yml"
    workflow.write_text(triggers)

    assert _push_path_filters(_push_trigger(workflow)) == filters


def test_unconditional_validation_workflows_have_no_push_path_filter():
    """`ci-cd.yml` and the collection workflow must run on every push, not only when some paths change (#546)."""
    for path in (CI_WORKFLOW, COLLECTION_WORKFLOW):
        filtered = _push_path_filters(_push_trigger(path) or {})
        assert not filtered, f"{path.name} push trigger must not filter by path: {filtered}"


def test_agents_documents_the_main_branch_rule():
    raw = AGENT_INSTRUCTIONS.read_text()
    text = " ".join(raw.split())

    assert "`main` is the default branch and always points at the latest release" in text
    assert "`main` moves only by fast-forward to a release commit" in text
    assert "the commit on the release branch that the release's `vX.Y.Z` tag will point at" in text
    assert "The release coordinator pushes it, after the owner confirms that push at the time" in text
    assert "Nobody else pushes to `main`, and no PR targets it" in text
    assert "`main` follows the newest release line only" in text
    assert "`main` is never force-pushed, rebased or deleted" in text
    assert "merged back into `ansible` with a merge commit" in text

    # Owner decision: `main` moves before the tag exists, so the fast-forward bullet comes first.
    release = " ".join(raw.split("### Explicit Release Work", 1)[1].split("\n#", 1)[0].split())
    fast_forward = "Fast-forward `main` to the exact release commit as part of publishing"
    tag = "Then create and push a matching `vX.Y.Z` tag for that same commit"
    assert fast_forward in release and tag in release
    assert release.index(fast_forward) < release.index(tag), "the release steps must fast-forward main before the tag"


def test_agents_documents_the_release_branch_exception():
    text = AGENT_INSTRUCTIONS.read_text()

    assert "`release-2.0` is the 2.0 stabilization branch" in text
    assert "fix PRs still land on `ansible`" in text
    assert "Only the release PR itself" in text
