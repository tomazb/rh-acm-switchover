"""Static guardrails for CI and local test runner behavior."""

import ast
import configparser
import contextlib
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import time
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


# Collection archive checks (#544). The archive the lane builds must pass the content check, every playbook
# must parse from an installed copy of that archive with the checkout off the collections path, and a failure
# of either must fail the lane. That is behaviour, so the steps' `run` text is executed under the shell GitHub
# uses, in a scratch directory with stub `python`, `ansible-galaxy` and `ansible-playbook` first on PATH.
_ROOTED_PLAYBOOK_LOOP = re.compile(
    r"for[ \t]+(?P<var>\w+)[ \t]+in[ \t]+(?P<root>[^\n;]*?)"
    + re.escape(COLLECTION_PLAYBOOK_DIR)
    + r"/\*\.yml[ \t]*;?[ \t]*\n?[ \t]*do\b(?P<body>.*?)\bdone\b",
    re.DOTALL,
)


def _syntax_check_loop_roots(script: str) -> set:
    """Directory prefix of every loop that syntax-checks the collection's playbooks; "" is the checkout."""
    roots = set()
    for match in _ROOTED_PLAYBOOK_LOOP.finditer(script):
        variable = match.group("var")
        fed_to_check = _PLAYBOOK_COMMAND + rf"\"?\$\{{?{variable}\}}?\"?[^\n]*--syntax-check"
        if re.search(fed_to_check, match.group("body")):
            roots.add(match.group("root"))
    return roots


def test_collection_ci_still_syntax_checks_playbooks_in_the_checkout():
    """The installed-copy loop also satisfies the coverage test above, so the checkout loop is required by itself."""
    assert any("" in _syntax_check_loop_roots(script) for script in _foundation_run_scripts())


_ARCHIVE_STEP_NAMES = (
    "Build collection archive",
    "Check collection archive contents",
    "Syntax check playbooks from the installed archive",
)
_CHECKER_SCRIPT = "scripts/release/check_collection_archive.py"
# The shell GitHub runs a `run` step with on Linux, by the step's `shell` key.
_RUN_SHELL_OPTIONS = {None: ["-e"], "bash": ["--noprofile", "--norc", "-eo", "pipefail"]}
# The only programs the steps can reach besides the stubs: no real ansible-galaxy, no network client.
_STEP_TOOLS = (
    "basename",
    "cat",
    "cp",
    "dirname",
    "echo",
    "env",
    "grep",
    "ls",
    "mkdir",
    "mktemp",
    "realpath",
    "rm",
    "sed",
    "tee",
)
_PYTHON_STUBS = ("python", "python3", "ansible-galaxy")

# What a GitHub-hosted Linux runner sets for a pull request against `ansible`, the branch pull requests target,
# so that the step text sees these as on the runner. It is one run: a condition on another target branch, on
# another event or on any other value the runner sets is not seen by this test.
_RUNNER_ENVIRONMENT = {
    "CI": "true",
    "GITHUB_ACTIONS": "true",
    "RUNNER_OS": "Linux",
    "GITHUB_EVENT_NAME": "pull_request",
    "GITHUB_REF": "refs/pull/1/merge",
    "GITHUB_BASE_REF": "ansible",
}
_INSTALL_TARGET_OPTIONS = ("-p", "--collections-path")
# `--force` installs the archive also when another directory on the collections path holds the same version.
# `-f` and `--force-with-deps` stay unknown; the second would reinstall kubernetes.core into the new directory.
_KNOWN_INSTALL_FLAGS = ("--force",)

# Stand-in for python and ansible-galaxy; its wrapper passes the program name first. Each call is recorded as
# NUL-separated fields: program, working directory, whether ANSIBLE_COLLECTIONS_PATH is set, its value, then the
# arguments. STUB_CHECKER_STATUS is the checker's exit status, and STUB_INSTALL_FAILS makes the install fail. A
# failed install still leaves the collection in place, as when a dependency fails after it. STUB_INSTALLED_ELSEWHERE
# stands for another directory on the collections path that holds the built version: as with the real command,
# an install without --force then writes nothing, prints that there is nothing to do and exits 0. The stub
# refuses to write outside the scratch directory.
_PYTHON_STUB = """
import os
import sys
from pathlib import Path

program = sys.argv[1]
args = sys.argv[2:]
collections_path = os.environ.get("ANSIBLE_COLLECTIONS_PATH")
fields = [program, os.getcwd(), "" if collections_path is None else "1", collections_path or "", *args]
log = Path(os.environ["STUB_LOG_DIR"]) / f"{program}.{os.getpid()}.{os.urandom(4).hex()}"
log.write_bytes(b"".join(os.fsencode(field) + b"\\0" for field in fields))
root = Path(os.environ["STUB_ROOT"]).resolve()


def option_and_positionals(arguments, names):
    value, positionals, index = None, [], 0
    while index < len(arguments):
        argument = arguments[index]
        if argument in names and index + 1 < len(arguments):
            value, index = arguments[index + 1], index + 2
            continue
        if any(argument.startswith(name + "=") for name in names):
            value = argument.split("=", 1)[1]
        elif not argument.startswith("-"):
            positionals.append(argument)
        index += 1
    return value, positionals


def writable(path):
    resolved = Path(path).resolve()
    if resolved != root and root not in resolved.parents:
        sys.exit(f"stub {program}: refusing to write outside the scratch directory: {resolved}")
    return resolved


if program.startswith("python"):
    checker = bool(args) and args[0].endswith("check_collection_archive.py")
    sys.exit(int(os.environ["STUB_CHECKER_STATUS"]) if checker else 0)
if args[:2] == ["collection", "build"]:
    output, _ = option_and_positionals(args[2:], {"--output-path"})
    output = writable(output or ".")
    output.mkdir(parents=True, exist_ok=True)
    (output / "tomazb-acm_switchover-0.0.0.tar.gz").write_bytes(b"stub archive\\n")
    sys.exit(0)
if args[:2] == ["collection", "install"]:
    target, archives = option_and_positionals(args[2:], {"-p", "--collections-path"})
    if target is None or len(archives) != 1 or not Path(archives[0]).is_file():
        sys.exit(f"stub ansible-galaxy: expected one archive file and -p, got {args}")
    if os.environ["STUB_INSTALLED_ELSEWHERE"] and "--force" not in args:
        print("Nothing to do. All requested collections are already installed.")
        print("If you want to reinstall them, consider using `--force`.")
        sys.exit(0)
    playbooks = writable(target) / "ansible_collections" / "tomazb" / "acm_switchover" / "playbooks"
    playbooks.mkdir(parents=True, exist_ok=True)
    for name in os.environ["STUB_PLAYBOOKS"].split(":"):
        (playbooks / name).write_text("---\\n")
    sys.exit(1 if os.environ["STUB_INSTALL_FAILS"] else 0)
sys.exit(f"stub {program}: unexpected call {args}")
"""
# ansible-playbook runs once per playbook, so its stand-in is a shell script. Like the real one it fails for a
# playbook path that does not exist; STUB_FAILING_PLAYBOOK names the one whose syntax check fails.
_PLAYBOOK_STUB = r"""
printf '%s\0' ansible-playbook "$PWD" "${ANSIBLE_COLLECTIONS_PATH+1}" "${ANSIBLE_COLLECTIONS_PATH-}" "$@" \
  > "$STUB_LOG_DIR/ansible-playbook.$$.$RANDOM"
for argument in "$@"; do
  case "$argument" in -*) continue ;; esac
  if [ ! -f "$argument" ]; then echo "ERROR! the playbook: $argument could not be found" >&2; exit 1; fi
  if [ "${argument##*/}" = "$STUB_FAILING_PLAYBOOK" ]; then echo "ERROR! stub syntax error" >&2; exit 4; fi
done
"""


def _within(path: Path, directory: Path) -> bool:
    return path == directory or directory in path.parents


def _step_environment(workflow: dict, job: dict, step: dict) -> tuple:
    """The `env` a step sees from the workflow, the job and the step, or the reason it cannot be used."""
    environment = {}
    for level in (workflow, job, step):
        for name, value in (level.get("env") or {}).items():
            if "${{" in str(value):
                return None, f"`env.{name}` holds an expression this test cannot evaluate"
            if name == "PATH" or str(name).startswith("STUB_"):
                return None, f"`env.{name}` would replace what this test sets up, so it is not applied"
            if str(name).startswith(("GITHUB_", "RUNNER_")):
                return None, f"`env.{name}` is a name GitHub keeps for the runner, so this test does not apply it"
            environment[str(name)] = str(value)
    return environment, None


def _step_runner(workflow: dict, job: dict, step: dict) -> tuple:
    """The step's name, shell command, script and environment, or the reasons this test cannot run it as GitHub does."""
    name = step["name"]
    reasons = []
    for level, label in ((workflow, "the workflow"), (job, "the job")):
        defaults = (level.get("defaults") or {}).get("run") or {}
        reasons += [f"{label} sets `defaults.run.{key}`, which this test does not apply" for key in defaults]
    if "working-directory" in step:
        reasons.append("`working-directory` is not applied by this test")
    if step.get("shell") not in _RUN_SHELL_OPTIONS:
        reasons.append(f"`shell: {step.get('shell')}` is not a shell this test runs")
    script = step.get("run")
    if not isinstance(script, str):
        reasons.append("it has no `run` script")
    elif "${{" in script:
        reasons.append("its `run` script holds a `${{ }}` expression this test cannot evaluate")
    environment, reason = _step_environment(workflow, job, step)
    if reason:
        reasons.append(reason)
    if reasons:
        return None, [f"step {name!r}: {reason}" for reason in reasons]
    bash = shutil.which("bash")
    return (name, [bash, *_RUN_SHELL_OPTIONS[step.get("shell")]], script, environment), []


def _gate_settings_problems(job: dict, steps: list) -> list:
    """A step that is skipped, or whose failure is ignored, keeps its `run` text; its settings decide that."""
    problems = []
    for label, entry in (("the foundation job", job), *((f"step {step['name']!r}", step) for step in steps)):
        if "if" in entry:
            problems.append(f"{label} sets `if`")
        if entry.get("continue-on-error", False) is not False:
            problems.append(f"{label} sets `continue-on-error: {entry['continue-on-error']}`")
    return problems


class _StepDidNotFinish(Exception):
    """A step was stopped at the time limit."""


class _StubDirectory:
    """A scratch directory with stub programs first on PATH, in which the archive steps' `run` text is executed.

    It holds a checkout, runner directories, and stubs for python, ansible-galaxy and ansible-playbook. The step
    text runs with the permissions of the user who runs the tests: a step that names a program by absolute path,
    changes PATH itself or opens bash's /dev/tcp reaches the real machine. That text is this repository's own
    workflow, three named steps of it.
    """

    def __init__(self, root: Path, interpreter: str = sys.executable, timeout: int = 120):
        self.root = root.resolve()
        self.timeout = timeout
        self.checkout = self.root / "checkout"
        (self.checkout / "ansible_collections" / "tomazb" / "acm_switchover").mkdir(parents=True)
        self.playbooks = sorted(path.name for path in (REPO_ROOT / COLLECTION_PLAYBOOK_DIR).glob("*.yml"))
        stubs = self.root / "stubs"
        stubs.mkdir()
        (stubs / "stub.py").write_text(_PYTHON_STUB)
        (stubs / "ansible-playbook.sh").write_text(_PLAYBOOK_STUB)
        commands = {program: [interpreter, "-I", "-S", str(stubs / "stub.py"), program] for program in _PYTHON_STUBS}
        commands["ansible-playbook"] = [shutil.which("bash"), str(stubs / "ansible-playbook.sh")]
        bin_dir = self.root / "bin"
        bin_dir.mkdir()
        # A `#!` line splits at the first space and has a length limit, so no interpreter path goes in one.
        for program, command in commands.items():
            wrapper = bin_dir / program
            wrapper.write_text(f'#!/bin/sh\nexec {shlex.join(command)} "$@"\n')
            wrapper.chmod(0o755)
        for tool in _STEP_TOOLS:
            location = shutil.which(tool)
            if location:
                (bin_dir / tool).symlink_to(location)
        self.path = str(bin_dir)
        self.runs = 0
        for directory in ("home", "tmp", "runner_temp", "logs", "scripts"):
            (self.root / directory).mkdir()

    def run(
        self,
        runner: tuple,
        checker_status: int = 0,
        install_fails: bool = False,
        failing_playbook: str = "",
        installed_elsewhere: bool = False,
    ):
        """Run one step as GitHub would; return its exit status, output and the stub calls it made."""
        name, command, script, step_environment = runner
        self.runs += 1
        log_dir = self.root / "logs" / str(self.runs)
        log_dir.mkdir()
        script_file = self.root / "scripts" / f"{self.runs}.sh"
        script_file.write_text(script)
        environment = {
            "PATH": self.path,
            "HOME": str(self.root / "home"),
            "TMPDIR": str(self.root / "tmp"),
            "RUNNER_TEMP": str(self.root / "runner_temp"),
            "GITHUB_WORKSPACE": str(self.checkout),
            **_RUNNER_ENVIRONMENT,
            "LANG": "C.UTF-8",
            "STUB_ROOT": str(self.root),
            "STUB_LOG_DIR": str(log_dir),
            "STUB_PLAYBOOKS": ":".join(self.playbooks),
            "STUB_CHECKER_STATUS": str(checker_status),
            "STUB_INSTALL_FAILS": "1" if install_fails else "",
            "STUB_FAILING_PLAYBOOK": failing_playbook,
            "STUB_INSTALLED_ELSEWHERE": "1" if installed_elsewhere else "",
            **step_environment,
        }
        # Its own session, so that the step leads a process group of its own, which is what is stopped at the
        # limit. A process that the step moves into another group is not stopped.
        with subprocess.Popen(
            [*command, str(script_file)],
            cwd=self.checkout,
            env=environment,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            start_new_session=True,
        ) as step:
            try:
                output, _ = step.communicate(timeout=self.timeout)
            except subprocess.TimeoutExpired:
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(step.pid, signal.SIGKILL)
                raise _StepDidNotFinish(f"the {name!r} step did not finish in {self.timeout} s") from None
        calls = []
        for record in sorted(log_dir.iterdir()):
            program, cwd, is_set, collections_path, *args = [
                os.fsdecode(field) for field in record.read_bytes().split(b"\0")[:-1]
            ]
            calls.append((program, Path(cwd), collections_path if is_set else None, args))
        return step.returncode, output, calls


def _check_step_problems(scratch: _StubDirectory, check: tuple, archive: Path) -> list:
    problems = []
    status, output, calls = scratch.run(check)
    if status != 0:
        problems.append(f"the check step fails with a passing checker (exit {status}): {output.strip()}")
    pythons = [(cwd, args) for program, cwd, _, args in calls if program.startswith("python")]
    if len(pythons) != 1:
        runs = [args for _, args in pythons]
        problems.append(f"the check step runs python {len(pythons)} times, not once for the checker: {runs}")
    else:
        cwd, args = pythons[0]
        if [(cwd / arg).resolve() for arg in args] != [scratch.checkout / _CHECKER_SCRIPT, archive]:
            problems.append(f"the checker is called with {args}, not with {_CHECKER_SCRIPT} and the built archive")
    # Exit 1 is a failed check and exit 2 a check that cannot run; both must fail the step.
    for checker_status in (1, 2):
        if scratch.run(check, checker_status=checker_status)[0] == 0:
            problems.append(f"the check step passes when the checker exits {checker_status}")
    return problems


def _install_arguments(args: list) -> tuple:
    """Split `ansible-galaxy collection install` arguments into positionals, target directories and other options."""
    positionals, targets, others, index = [], [], [], 0
    while index < len(args):
        argument = args[index]
        option, separator, value = argument.partition("=")
        if argument in _INSTALL_TARGET_OPTIONS and index + 1 < len(args):
            targets.append(args[index + 1])
            index += 1
        elif separator and option in _INSTALL_TARGET_OPTIONS:
            targets.append(value)
        elif argument.startswith("-"):
            others.append(argument)
        else:
            positionals.append(argument)
        index += 1
    return positionals, targets, others


def _install_target(calls: list, archive: Path, checkout: Path) -> tuple:
    """The directory the one install call puts the built archive in, or why there is none."""
    installs = [(cwd, args) for program, cwd, _, args in calls if program == "ansible-galaxy"]
    if len(installs) != 1:
        return None, f"the installed-copy step runs ansible-galaxy {len(installs)} times, not once to install"
    cwd, args = installs[0]
    if args[:2] != ["collection", "install"]:
        return None, f"ansible-galaxy is called with {args}, not to install the built archive"
    positionals, targets, others = _install_arguments(args[2:])
    unknown = [option for option in others if option not in _KNOWN_INSTALL_FLAGS]
    if unknown:
        return None, f"the install is called with {unknown}, which this test does not know"
    if [(cwd / positional).resolve() for positional in positionals] != [archive]:
        return None, f"the install is called with {args}, not with the built archive alone"
    if len(targets) != 1 or _within((cwd / targets[0]).resolve(), checkout):
        return None, f"the archive is installed with {args}, not into one directory outside the checkout"
    return (cwd / targets[0]).resolve(), None


def _syntax_checked_playbook(cwd: Path, args: list, target: Path) -> tuple:
    """The playbook of one ansible-playbook call, which must be `ansible-playbook <playbook> --syntax-check`."""
    others = [argument for argument in args if argument.startswith("-") and argument != "--syntax-check"]
    if others:
        return None, f"ansible-playbook is called with {others}, which this test does not know"
    playbooks = [(cwd / argument).resolve() for argument in args if not argument.startswith("-")]
    if args.count("--syntax-check") != 1 or len(playbooks) != 1 or not _within(playbooks[0], target):
        return None, f"ansible-playbook is called with {args}, not to syntax-check one installed playbook"
    return playbooks[0], None


def _syntax_check_problems(calls: list, target: Path, scratch: _StubDirectory) -> list:
    """Every ansible-playbook call must syntax-check an installed playbook, with the installed copy first on the
    collections path and the checkout out of reach."""
    problems, checked = [], set()
    for program, cwd, collections_path, args in calls:
        if program != "ansible-playbook":
            continue
        entries = [] if collections_path is None else collections_path.split(":")
        first = (cwd / entries[0]).resolve() if entries and entries[0] else None
        if _within(cwd.resolve(), scratch.checkout):
            problems.append(f"a syntax check runs in the checkout: {cwd}")
        if first != target or any(_within((cwd / entry).resolve(), scratch.checkout) for entry in entries):
            problems.append(
                f"a syntax check runs with ANSIBLE_COLLECTIONS_PATH={collections_path!r}, "
                "not with the install directory first and the checkout off it"
            )
        playbook, problem = _syntax_checked_playbook(cwd, args, target)
        if problem:
            problems.append(problem)
        else:
            checked.add(playbook.name)
    unchecked = sorted(set(scratch.playbooks) - checked)
    if unchecked:
        problems.append(f"no syntax check of the installed {', '.join(unchecked)}")
    return problems


def _installed_step_problems(scratch: _StubDirectory, installed: tuple, archive: Path) -> list:
    problems = []
    status, output, calls = scratch.run(installed)
    if status != 0:
        problems.append(f"the installed-copy step fails with passing stubs (exit {status}): {output.strip()}")
    target, problem = _install_target(calls, archive, scratch.checkout)
    problems += [problem] if problem else _syntax_check_problems(calls, target, scratch)
    if scratch.run(installed, install_fails=True)[0] == 0:
        problems.append("the installed-copy step passes when the install fails")
    for playbook in scratch.playbooks:
        if scratch.run(installed, failing_playbook=playbook)[0] == 0:
            problems.append(f"the installed-copy step passes when the syntax check of {playbook} fails")
    return problems


def _archive_steps_behaviour_problems(scratch: _StubDirectory, build: tuple, check: tuple, installed: tuple) -> list:
    """Run the three steps with passing and failing stubs and report every way the lane could pass wrongly."""
    status, output, _ = scratch.run(build)
    archives = sorted(scratch.root.rglob("tomazb-acm_switchover-*.tar.gz"))
    if status != 0 or len(archives) != 1:
        return [f"the build step did not build one archive (exit {status}): {output.strip()}"]
    return _check_step_problems(scratch, check, archives[0]) + _installed_step_problems(scratch, installed, archives[0])


def _archive_gate_problems(workflow: dict, scratch: _StubDirectory) -> list:
    """Every way the lane could pass although the archive check or the installed-copy syntax check fails."""
    job = workflow["jobs"]["foundation"]
    names = [step.get("name") for step in job["steps"]]
    missing = [name for name in _ARCHIVE_STEP_NAMES if name not in names]
    if missing:
        return [f"the foundation job has no step named {name!r}" for name in missing]
    positions = [names.index(name) for name in _ARCHIVE_STEP_NAMES]
    if positions != sorted(positions):
        return [f"the steps do not run in the order {', '.join(_ARCHIVE_STEP_NAMES)}"]
    build, check, installed = (job["steps"][position] for position in positions)

    problems = _gate_settings_problems(job, [check, installed])
    runners = []
    for step in (build, check, installed):
        runner, reasons = _step_runner(workflow, job, step)
        problems += reasons
        runners.append(runner)
    if problems:
        return problems
    try:
        return _archive_steps_behaviour_problems(scratch, *runners)
    except _StepDidNotFinish as stopped:
        return [str(stopped)]


def test_collection_ci_archive_steps_gate_the_lane(tmp_path):
    problems = _archive_gate_problems(yaml.safe_load(COLLECTION_WORKFLOW.read_text()), _StubDirectory(tmp_path))

    assert not problems, "\n".join(problems)


def test_archive_gate_stubs_run_from_an_interpreter_path_with_a_space(tmp_path):
    """The stubs start their interpreter from a quoted command, not from a `#!` line, which splits at a space."""
    spaced = tmp_path / "python with a space"
    spaced.mkdir()
    (spaced / "python").symlink_to(os.path.realpath(sys.executable))
    scratch = _StubDirectory(tmp_path / "scratch", interpreter=str(spaced / "python"))

    problems = _archive_gate_problems(yaml.safe_load(COLLECTION_WORKFLOW.read_text()), scratch)

    assert not problems, "\n".join(problems)


def _gone(pid: int) -> bool:
    """Whether the process has ended within five seconds; a zombie that waits to be reaped has ended."""
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        try:
            state = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0]
        except (FileNotFoundError, ProcessLookupError):  # gone before the open, or between the open and the read
            return True
        if state == "Z":
            return True
        time.sleep(0.05)
    return False


@pytest.mark.skipif(not Path("/proc/self/stat").exists(), reason="reads process states from /proc")
def test_a_step_that_does_not_finish_is_stopped_with_what_it_started(tmp_path):
    """At the time limit the step's whole process group is stopped, and the step is reported, not raised."""
    build_line = '          ansible-galaxy collection build --output-path "${RUNNER_TEMP}/dist"\n'
    # A background subshell that waits for a coprocess reading a pipe nobody writes to: it outlives its parent.
    waiting = (
        "          ( coproc { read -r line; }; wait ) &\n"
        '          echo "$!" > "${RUNNER_TEMP}/background.pid"\n'
        "          wait\n"
    )
    text = COLLECTION_WORKFLOW.read_text()
    assert text.count(build_line) == 1
    scratch = _StubDirectory(tmp_path, timeout=2)

    problems = _archive_gate_problems(yaml.safe_load(text.replace(build_line, waiting)), scratch)

    assert problems == ["the 'Build collection archive' step did not finish in 2 s"]
    assert _gone(int((scratch.root / "runner_temp" / "background.pid").read_text()))


def _installed_elsewhere_problems(workflow: dict, scratch: _StubDirectory) -> list:
    """How the installed-copy step fares where another directory on the collections path holds the built version.

    There `ansible-galaxy collection install <archive> -p <directory>` without --force installs nothing and exits 0.
    """
    job = workflow["jobs"]["foundation"]
    runners = []
    for name in (_ARCHIVE_STEP_NAMES[0], _ARCHIVE_STEP_NAMES[2]):
        runner, reasons = _step_runner(workflow, job, next(step for step in job["steps"] if step.get("name") == name))
        assert runner, reasons
        runners.append(runner)
    build, installed = runners
    scratch.run(build)
    archive = next(scratch.root.rglob("tomazb-acm_switchover-*.tar.gz"))
    status, output, calls = scratch.run(installed, installed_elsewhere=True)
    problems = []
    if status != 0:
        problems.append(
            f"the installed-copy step fails when the built version is installed elsewhere (exit {status}): "
            + output.strip()
        )
    target, problem = _install_target(calls, archive, scratch.checkout)
    return problems + ([problem] if problem else _syntax_check_problems(calls, target, scratch))


def test_installed_copy_step_installs_when_the_built_version_is_installed_elsewhere(tmp_path):
    """The step installs the built archive and checks every playbook from it also when another directory on the
    collections path, such as ~/.ansible/collections, holds the same version."""
    workflow = yaml.safe_load(COLLECTION_WORKFLOW.read_text())

    problems = _installed_elsewhere_problems(workflow, _StubDirectory(tmp_path))

    assert not problems, "\n".join(problems)


def test_installed_copy_step_without_force_fails_where_the_version_is_installed_elsewhere(tmp_path):
    """Without --force the step installs nothing there and fails. A failing step still fails the lane, so the gate
    test accepts this workflow; what is lost is the install, which only the test above sees."""
    text = COLLECTION_WORKFLOW.read_text()
    without_force = _INSTALL_LINE.replace(" install --force ", " install ")
    assert without_force != _INSTALL_LINE, "the workflow's install line no longer carries --force"
    assert text.count(_INSTALL_LINE) == 1, "the workflow's install line has changed"
    workflow = yaml.safe_load(text.replace(_INSTALL_LINE, without_force))

    problems = _installed_elsewhere_problems(workflow, _StubDirectory(tmp_path / "elsewhere"))

    assert problems and problems[0].startswith("the installed-copy step fails when the built version"), problems
    assert _archive_gate_problems(workflow, _StubDirectory(tmp_path / "gate")) == []


_CHECK_STEP = "      - name: Check collection archive contents\n        run: |\n"
_INSTALLED_STEP = "      - name: Syntax check playbooks from the installed archive\n        run: |\n"
_ARCHIVE_GLOB = '"${RUNNER_TEMP}"/dist/tomazb-acm_switchover-*.tar.gz'
_CHECK_LINE = f"          python scripts/release/check_collection_archive.py {_ARCHIVE_GLOB}\n"
_INSTALL_LINE = f'          ansible-galaxy collection install --force {_ARCHIVE_GLOB} -p "${{installed}}"\n'
_EXPORT_LINE = '          export ANSIBLE_COLLECTIONS_PATH="${installed}:${HOME}/.ansible/collections"\n'
_CD_LINE = '          cd "${installed}"\n'
_LOOP_TAIL = '            ansible-playbook "${playbook}" --syntax-check || status=1\n          done\n'
_STATUS_EXIT = (
    '          if [ "${status}" -ne 0 ]; then\n'
    '            echo "::error::playbook syntax check failed on the installed archive"\n'
    "            exit 1\n"
    "          fi\n"
)


def _with_check_line(line: str) -> str:
    return _CHECK_LINE.rstrip("\n") + line + "\n"


def _with_loop_check(fallback: str) -> str:
    return _LOOP_TAIL.replace("|| status=1", fallback)


# Each row changes the workflow and states whether a failing archive check, install or syntax check would still
# fail the lane. Rows that review found the earlier text-pattern guard got wrong are kept here as cases.
_ARCHIVE_GATE_CASES = {
    "check step if: false": (_CHECK_STEP, _CHECK_STEP.replace("        run", "        if: false\n        run"), False),
    "check step continue-on-error: true": (
        _CHECK_STEP,
        _CHECK_STEP.replace("        run", "        continue-on-error: true\n        run"),
        False,
    ),
    "check step continue-on-error: false": (
        _CHECK_STEP,
        _CHECK_STEP.replace("        run", "        continue-on-error: false\n        run"),
        True,
    ),
    "installed step if: false": (
        _INSTALLED_STEP,
        _INSTALLED_STEP.replace("        run", "        if: false\n        run"),
        False,
    ),
    "installed step continue-on-error: true": (
        _INSTALLED_STEP,
        _INSTALLED_STEP.replace("        run", "        continue-on-error: true\n        run"),
        False,
    ),
    "job if: false": ("  foundation:\n", "  foundation:\n    if: false\n", False),
    "job continue-on-error: true": ("  foundation:\n", "  foundation:\n    continue-on-error: true\n", False),
    "checker || true": (_CHECK_LINE, _with_check_line(" || true"), False),
    "checker || echo": (_CHECK_LINE, _with_check_line(' || echo "check failed"'), False),
    "checker || [ $? -eq 2 ] (forgives exit 2)": (_CHECK_LINE, _with_check_line(" || [ $? -eq 2 ]"), False),
    "checker || a test of GITHUB_EVENT_NAME": (
        _CHECK_LINE,
        _with_check_line(' || [ "${GITHUB_EVENT_NAME}" = pull_request ]'),
        False,
    ),
    "checker || a test of RUNNER_OS": (_CHECK_LINE, _with_check_line(' || [ -n "${RUNNER_OS:-}" ]'), False),
    "checker || a test of GITHUB_BASE_REF (pull requests target ansible)": (
        _CHECK_LINE,
        _with_check_line(' || [ "${GITHUB_BASE_REF:-}" = ansible ]'),
        False,
    ),
    "step env GITHUB_EVENT_NAME: push, and checker || a test of it (the runner keeps its own value)": (
        _CHECK_STEP + _CHECK_LINE,
        _CHECK_STEP.replace("        run", "        env:\n          GITHUB_EVENT_NAME: push\n        run")
        + _with_check_line(' || [ "${GITHUB_EVENT_NAME}" = pull_request ]'),
        False,
    ),
    "checker; true (bash -e still stops at the checker)": (_CHECK_LINE, _with_check_line("; true"), True),
    "checker piped to tee (no pipefail)": (_CHECK_LINE, _with_check_line(' | tee "${RUNNER_TEMP}/check.log"'), False),
    "checker piped to tee under shell: bash (pipefail)": (
        _CHECK_STEP + _CHECK_LINE,
        _CHECK_STEP.replace("        run", "        shell: bash\n        run")
        + _with_check_line(' | tee "${RUNNER_TEMP}/check.log"'),
        True,
    ),
    "checker && echo ok, then another command": (
        _CHECK_LINE,
        _with_check_line(" && echo ok") + "          echo done\n",
        False,
    ),
    "set +e first and an echo last": (
        _CHECK_STEP + _CHECK_LINE,
        _CHECK_STEP + "          set +e\n" + _CHECK_LINE + "          echo done\n",
        False,
    ),
    "shell: bash {0} and a trailing echo": (
        _CHECK_STEP + _CHECK_LINE,
        _CHECK_STEP.replace("        run", "        shell: bash {0}\n        run")
        + _CHECK_LINE
        + "          echo done\n",
        False,
    ),
    "checker --help": (_CHECK_LINE, _with_check_line(" --help"), False),
    "checker in the background": (_CHECK_LINE, _with_check_line(" &"), False),
    "exit 0 before the checker": (_CHECK_LINE, "          exit 0\n" + _CHECK_LINE, False),
    "archive glob with a quoted prefix": (
        _CHECK_LINE,
        _CHECK_LINE.replace(
            '"${RUNNER_TEMP}"/dist/tomazb-acm_switchover-', '"${RUNNER_TEMP}/dist/tomazb-acm_switchover-"'
        ),
        True,
    ),
    "archive path held in a variable": (
        _CHECK_LINE,
        '          archive="$(echo "${RUNNER_TEMP}"/dist/tomazb-acm_switchover-*.tar.gz)"\n'
        '          python scripts/release/check_collection_archive.py "${archive}"\n',
        True,
    ),
    "install || echo ignored": (_INSTALL_LINE, _INSTALL_LINE.rstrip("\n") + " || echo ignored\n", False),
    "install --ignore-errors": (_INSTALL_LINE, _INSTALL_LINE.replace(" -p ", " --ignore-errors -p "), False),
    "install --collections-path=DIR": (
        _INSTALL_LINE,
        _INSTALL_LINE.replace('-p "${installed}"', '--collections-path="${installed}"'),
        True,
    ),
    "ANSIBLE_COLLECTIONS_PATH without the install directory": (
        _EXPORT_LINE,
        '          export ANSIBLE_COLLECTIONS_PATH="${HOME}/.ansible/collections"\n',
        False,
    ),
    "ANSIBLE_COLLECTIONS_PATH empty": (_EXPORT_LINE, '          export ANSIBLE_COLLECTIONS_PATH=""\n', False),
    "a variable holds the checkout path from GITHUB_WORKSPACE": (
        _EXPORT_LINE,
        '          checkout="${GITHUB_WORKSPACE}"\n'
        + _EXPORT_LINE.replace("${installed}:", "${installed}:${checkout}:"),
        False,
    ),
    "a variable holds the checkout path from realpath": (
        _EXPORT_LINE,
        '          checkout="$(realpath .)"\n' + _EXPORT_LINE.replace("${installed}:", "${installed}:${checkout}:"),
        False,
    ),
    'echo "cwd $(pwd)" added': (_CD_LINE, _CD_LINE + '          echo "cwd $(pwd)"\n', True),
    'ls "${installed}" || true added': (_CD_LINE, _CD_LINE + '          ls "${installed}" || true\n', True),
    "loop || true": (_LOOP_TAIL, _with_loop_check("|| true"), False),
    "loop || status=0": (_LOOP_TAIL, _with_loop_check("|| status=0"), False),
    "loop || continue": (_LOOP_TAIL, _with_loop_check("|| continue"), False),
    "loop || exit 1": (_LOOP_TAIL, _with_loop_check("|| exit 1"), True),
    "loop without || status=1 (bash -e stops at the failing check)": (
        _LOOP_TAIL,
        _LOOP_TAIL.replace(" || status=1", ""),
        True,
    ),
    "ansible-playbook --help before the playbook": (
        _LOOP_TAIL,
        _LOOP_TAIL.replace('ansible-playbook "${playbook}"', 'ansible-playbook --help "${playbook}"'),
        False,
    ),
    "status=0 after the loop": (_LOOP_TAIL, _LOOP_TAIL + "          status=0\n", False),
    "exit 1 replaced by true": (_STATUS_EXIT, _STATUS_EXIT.replace("exit 1", "true"), False),
    'exit "${status}" instead of the if block': (_STATUS_EXIT, '          exit "${status}"\n', True),
    "fail-fast loop without a standalone exit 1": (
        _LOOP_TAIL + _STATUS_EXIT,
        _LOOP_TAIL.replace(" || status=1", ""),
        True,
    ),
}


@pytest.mark.parametrize("case", list(_ARCHIVE_GATE_CASES))
def test_archive_gate_guardrail_follows_the_lane_behaviour(case, tmp_path):
    """The guardrail rejects exactly the workflows in which a failing archive step would not fail the lane."""
    original, replacement, gate_holds = _ARCHIVE_GATE_CASES[case]
    text = COLLECTION_WORKFLOW.read_text()
    assert text.count(original) == 1, f"the {case!r} change no longer applies to the workflow"

    problems = _archive_gate_problems(yaml.safe_load(text.replace(original, replacement)), _StubDirectory(tmp_path))

    if gate_holds:
        assert not problems, "\n".join(problems)
    else:
        assert problems, f"the guardrail accepts a workflow in which {case} lets the lane pass"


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


# Execute pytest_runtest_setup, which --collect-only never calls. With the E2E environment
# cleared, the connectivity test reaches its missing-context skip before creating any client.
_E2E_REAL_RUN = ("tests/e2e/test_e2e_switchover.py::TestE2EValidation::test_cluster_connectivity", "-m", "e2e", "-rs")
_RELEASE_REAL_RUN = ("tests/release/test_options.py", "tests/release/test_release_certification.py")


_SWITCHOVER_MODULE = "tests/e2e/test_e2e_switchover.py"
_SWITCHOVER_CASE = f"{_SWITCHOVER_MODULE}::TestE2ESwitchover::test_switchover_method_and_action_combinations"


def test_default_live_matrix_selects_only_the_requested_method_and_action():
    result = _run_pytest(_SWITCHOVER_MODULE, "--collect-only", "-o", "addopts=", "--e2e-method", "full")
    assert result.returncode == 0, result.stderr
    cases = [line for line in result.stdout.splitlines() if line.startswith(_SWITCHOVER_CASE)]
    assert cases == [f"{_SWITCHOVER_CASE}[full-secondary]"]


@pytest.mark.parametrize(
    "target,extra,allowed",
    [
        (_SWITCHOVER_MODULE, [], False),
        (_SWITCHOVER_CASE, [], False),
        (f"{_SWITCHOVER_CASE}[full-decommission]", [], False),
        (f"{_SWITCHOVER_CASE}[passive-decommission]", ["--e2e-resume"], False),
        (f"{_SWITCHOVER_CASE}[full-decommission]", ["--e2e-method", "full"], True),
    ],
)
def test_decommission_requires_one_matching_fresh_cycle(target, extra, allowed):
    result = _run_pytest(target, "--collect-only", "-o", "addopts=", "--e2e-old-hub-action", "decommission", *extra)
    if allowed:
        assert result.returncode == 0, result.stderr
        assert [line for line in result.stdout.splitlines() if line.startswith(_SWITCHOVER_MODULE)] == [target]
    else:
        assert result.returncode == pytest.ExitCode.USAGE_ERROR, result.stdout + result.stderr
        assert "freshly prepared" in result.stderr


def test_live_soak_refuses_resume_before_fixtures(tmp_path):
    target = f"{_SWITCHOVER_MODULE}::TestE2ESwitchover::test_multi_cycle_switchover"
    result = _run_pytest(target, "--collect-only", "--e2e-resume", "--e2e-output-dir", str(tmp_path))
    assert result.returncode == pytest.ExitCode.USAGE_ERROR, result.stdout + result.stderr
    assert "cannot resume" in result.stderr


def test_fresh_cycle_artifacts_honor_requested_directory_and_preserve_checkpoint(tmp_path):
    root = tmp_path / "results"
    root.mkdir()
    checkpoint = root / ".resume_state.json"
    checkpoint.write_text('{"last_completed_cycle": 4}')
    probe = tmp_path / "test_fresh_outputs.py"
    probe.write_text(
        "from dataclasses import replace\n"
        "import pytest\n"
        "from tests.e2e.orchestrator import E2EOrchestrator\n"
        "@pytest.mark.parametrize('trial', [1, 2])\n"
        "def test_save_artifacts(trial, cycle_output_dir, e2e_config):\n"
        "    config = replace(e2e_config, cycles=0, output_dir=cycle_output_dir)\n"
        "    E2EOrchestrator(config).run_all_cycles()\n"
    )
    result = _run_pytest("-p", "tests.e2e.conftest", str(probe), "--e2e-dry-run", "--e2e-output-dir", str(root))
    assert result.returncode == 0, result.stdout + result.stderr
    manifests = list(root.glob("*/run_*/manifests/manifest.json"))
    assert len({path.parents[2] for path in manifests}) == 2
    assert checkpoint.read_text() == '{"last_completed_cycle": 4}'


def test_dry_run_skips_live_cleanup_with_configured_contexts(tmp_path, monkeypatch):
    # Replace the collected live body before setup. A broken guard can only call this sentinel.
    (tmp_path / "live_sentinel.py").write_text(
        "def forbid_live_body(**kwargs):\n"
        "    raise AssertionError('dry-run entered live baseline cleanup')\n"
        "def pytest_collection_modifyitems(items):\n"
        "    for item in items:\n"
        "        item.obj = forbid_live_body\n"
    )
    monkeypatch.setenv("PYTHONPATH", str(tmp_path))
    target = "tests/e2e/test_e2e_full_validation.py::TestFullValidation::test_phase0_baseline_cleanup"
    result = _run_pytest(
        "-p",
        "live_sentinel",
        target,
        "--e2e-dry-run",
        "--primary-context",
        "stub-a",
        "--secondary-context",
        "stub-b",
        "-rs",
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "1 skipped" in result.stdout


# #268 item 4: hosted CI must not let the Helm render tests turn into skips.
_REQUIRE_HELM_ENV = "ACM_SWITCHOVER_REQUIRE_HELM"
_HELM_RENDER_TESTS = (
    "tests/test_rbac_integration.py::TestRBACManifestConsistency::test_helm_allows_read_only_custom_validator_rules",
    "tests/test_rbac_integration.py::TestHelmRenderMatchesRawManifests::test_default_render_omits_the_decommission_clusterrole",
)


_HELM_INSTALL_STEP_ID = "install-helm"
_HELM_VERSION_PIN = re.compile(r"v\d+\.\d+\.\d+")
_SHA256_HEX = re.compile(r"[0-9a-f]{64}")


def _root_test_steps(workflow: dict) -> list:
    """(job_id, job, step index) for every step that runs the root pytest selection."""
    found = []
    for job_id, job in workflow["jobs"].items():
        for index, step in enumerate(job.get("steps", [])):
            lines = _executed_pytest_lines([_executable_shell(step.get("run") or "")])
            if any(" tests/ " in f" {line} " and "--ignore=tests/release" in line for line in lines):
                found.append((job_id, job, index))
    return found


def test_root_ci_steps_require_helm():
    workflow = yaml.safe_load(CI_WORKFLOW.read_text())
    root_steps = _root_test_steps(workflow)
    assert root_steps, "no root test step found in ci-cd.yml"
    missing = []
    for job_id, job, index in root_steps:
        step = job["steps"][index]
        env = {**(workflow.get("env") or {}), **(job.get("env") or {}), **(step.get("env") or {})}
        if str(env.get(_REQUIRE_HELM_ENV)) != "1":
            missing.append((job_id, step.get("name")))
    assert not missing, f"root test steps must set {_REQUIRE_HELM_ENV}=1: {missing}"


def test_root_ci_jobs_install_a_pinned_checksum_verified_helm():
    """Each job that requires Helm installs one pinned, checksum-verified release first (#268 item 4)."""
    workflow = yaml.safe_load(CI_WORKFLOW.read_text())
    root_steps = _root_test_steps(workflow)
    assert root_steps, "no root test step found in ci-cd.yml"
    problems = []
    for job_id, job, index in root_steps:
        steps = job["steps"]
        installs = [position for position, step in enumerate(steps) if step.get("id") == _HELM_INSTALL_STEP_ID]
        if len(installs) != 1 or installs[0] > index:
            problems.append(f"{job_id}: needs exactly one `{_HELM_INSTALL_STEP_ID}` step before the root test step")
            continue
        install = steps[installs[0]]
        env = install.get("env") or {}
        script = _executable_shell(install.get("run") or "")
        if not _HELM_VERSION_PIN.fullmatch(str(env.get("HELM_VERSION", ""))):
            problems.append(f"{job_id}: HELM_VERSION must pin one release (vX.Y.Z)")
        if not _SHA256_HEX.fullmatch(str(env.get("HELM_SHA256", ""))):
            problems.append(f"{job_id}: HELM_SHA256 must be a 64-digit SHA-256 written in the workflow")
        for needed in ("set -euo pipefail", "https://get.helm.sh/", "sha256sum --check", "GITHUB_PATH"):
            if needed not in script:
                problems.append(f"{job_id}: the install step must contain `{needed}`")
        # A shell assignment in a run: script would override the step-level YAML value (finding 4).
        for step in steps:
            if _REQUIRE_HELM_ENV in _executable_shell(step.get("run") or ""):
                problems.append(f"{job_id}: step {step.get('name')!r} names {_REQUIRE_HELM_ENV} in its run script")
    versions = {
        str(step.get("env", {}).get("HELM_VERSION"))
        for job_id, job, index in root_steps
        for step in job["steps"]
        if step.get("id") == _HELM_INSTALL_STEP_ID
    }
    if len(versions) == 1:
        (version,) = versions
        testing_doc = (REPO_ROOT / "docs" / "development" / "testing.md").read_text()
        if f"Helm `{version}`" not in testing_doc:
            problems.append(f"docs/development/testing.md must name the installed Helm `{version}`")
    else:
        problems.append(f"the root jobs must install the same Helm release, found {sorted(versions)}")
    assert not problems, "\n".join(problems)


# #268 item 3: a missing committed RBAC manifest must fail, never skip. The one permitted skip is the
# local no-helm case inside _helm_binary(); every other skip form in that file is refused.
_RBAC_INTEGRATION_TESTS = REPO_ROOT / "tests" / "test_rbac_integration.py"
_ALLOWED_SKIP_FUNCTION = "_helm_binary"
_REFUSED_PYTEST_NAMES = {"skip", "skipif", "importorskip", "xfail"}


def _dotted(node) -> str:
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
    return ".".join(reversed(parts))


def _skip_sites(source: str) -> list:
    """Every skip-like construct in the source as (line, enclosing function, dotted name)."""
    tree = ast.parse(source)
    sites = []

    def visit(node, function):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            function = node.name
        if isinstance(node, ast.ImportFrom) and node.module and node.module.split(".")[0] in ("pytest", "unittest"):
            for alias in node.names:
                if alias.name in _REFUSED_PYTEST_NAMES or alias.name in ("mark", "SkipTest"):
                    sites.append((node.lineno, function, f"from {node.module} import {alias.name}"))
        if isinstance(node, ast.Attribute):
            name = _dotted(node)
            if (name.startswith("pytest.") and node.attr in _REFUSED_PYTEST_NAMES) or node.attr == "SkipTest":
                sites.append((node.lineno, function, name))
        for child in ast.iter_child_nodes(node):
            visit(child, function)

    visit(tree, None)
    return sites


def _refused_skip_sites(source: str) -> list:
    sites = _skip_sites(source)
    allowed = [site for site in sites if site[1:] == (_ALLOWED_SKIP_FUNCTION, "pytest.skip")]
    refused = [site for site in sites if site not in allowed]
    if len(allowed) != 1:
        refused.append((0, _ALLOWED_SKIP_FUNCTION, f"expected exactly one pytest.skip here, found {len(allowed)}"))
    return refused


@pytest.mark.parametrize(
    "source, refused",
    [
        ("def _helm_binary():\n    pytest.skip('x')\n", []),
        ("def _helm_binary():\n    pytest.skip('x')\ndef f():\n    pytest.skip('y')\n", [(4, "f", "pytest.skip")]),
        (
            "def _helm_binary():\n    pytest.skip('x')\n@pytest.mark.skipif(True, reason='r')\ndef t():\n    pass\n",
            [(3, "t", "pytest.mark.skipif")],
        ),
        (
            "def _helm_binary():\n    pytest.skip('x')\nyaml = pytest.importorskip('yaml')\n",
            [(3, "None", "pytest.importorskip")],
        ),
        (
            "from pytest import skip\ndef _helm_binary():\n    pytest.skip('x')\n",
            [(1, "None", "from pytest import skip")],
        ),
        (
            "def _helm_binary():\n    pytest.skip('x')\ndef f():\n    raise pytest.skip.Exception('y')\n",
            [(4, "f", "pytest.skip")],
        ),
        ("def other():\n    pytest.skip('x')\n", [(2, "other", "pytest.skip"), (0, "_helm_binary", "expected")]),
    ],
    ids=["helper-only", "second-skip", "skipif", "importorskip", "imported-skip", "skip-exception", "helper-missing"],
)
def test_skip_guard_detects_each_skip_form(source, refused):
    found = [(line, str(function), name) for line, function, name in _refused_skip_sites(source)]
    assert len(found) == len(refused), found
    for (line, function, name), (want_line, want_function, want_name) in zip(found, refused):
        assert (line, function) == (want_line, want_function) and name.startswith(want_name), found


def test_rbac_integration_skips_only_for_a_missing_local_helm():
    refused = _refused_skip_sites(_RBAC_INTEGRATION_TESTS.read_text(encoding="utf-8"))
    assert not refused, f"tests/test_rbac_integration.py must fail, not skip, on missing manifests: {refused}"


@pytest.mark.parametrize("required", [True, False], ids=["required", "not-required"])
def test_helm_render_tests_fail_only_when_helm_is_required(tmp_path, monkeypatch, required):
    monkeypatch.setenv("PATH", str(tmp_path))  # no helm on PATH; the child runs sys.executable directly
    if required:
        monkeypatch.setenv(_REQUIRE_HELM_ENV, "1")
    else:
        monkeypatch.delenv(_REQUIRE_HELM_ENV, raising=False)  # the hosted root lane exports it
    result = _run_pytest(*_HELM_RENDER_TESTS, "-rs")
    output = result.stdout + result.stderr
    if required:
        assert result.returncode != 0, output
        assert f"{_REQUIRE_HELM_ENV}=1 requires" in output, output
        assert "skipped" not in _summary(result) and "passed" not in _summary(result), output
    else:
        assert result.returncode == 0, output
        assert f"{len(_HELM_RENDER_TESTS)} skipped" in result.stdout, output
        assert "helm binary not available" in result.stdout, output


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
    if _E2E_REAL_RUN[0] in args:
        assert "1 skipped" in _summary(result), _summary(result)
        assert "--primary-context not provided" in result.stdout, result.stdout
    elif "--collect-only" not in args:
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
    galaxy_install = "ansible-galaxy collection install -r ansible_collections/tomazb/acm_switchover/requirements.yml"
    assert lines.index(galaxy_install) < lines.index(suites[0])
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


# #427: the Python CLI's supported Python range, stated once. `setup.cfg`, the root test matrix in
# ci-cd.yml, the CLI floor job and every document that states the range must agree with it, so a
# change to one surface alone fails here. The collection's control-node Python is a separate policy,
# owned by its compatibility document and test_compatibility_contract.py.
SUPPORTED_PYTHONS = ("3.11", "3.12", "3.13", "3.14")
# Each document and the sentences in it that state the range; `{floor}`, `{newest}` and `{listed}`
# are filled from SUPPORTED_PYTHONS.
PYTHON_RANGE_STATEMENTS = {
    "README.md": ("- Python {floor}+", "Tests across Python {floor}-{newest}"),
    "docs/getting-started/install.md": ("**Python**: {floor} or later", "Should show: Python {floor}.x or later"),
    "docs/development/testing.md": ("Unit tests (Python {floor}-{newest})",),
    "docs/project/deliverables.md": (
        "**Python versions**: {listed}",
        "Multi-version testing (Python {floor}-{newest})",
    ),
    "docs/project/summary.md": ("- Python {floor}+",),
    "ansible_collections/tomazb/acm_switchover/docs/compatibility.md": (
        "The repository's Python CLI targets {floor} – {newest}",
    ),
}


def test_python_cli_range_agrees_across_metadata_ci_and_documents():
    floor, newest = SUPPORTED_PYTHONS[0], SUPPORTED_PYTHONS[-1]
    minors = [int(version.split(".")[1]) for version in SUPPORTED_PYTHONS]
    assert minors == list(range(minors[0], minors[-1] + 1)), "the supported range must have no hole"

    config = configparser.ConfigParser()
    config.read(SETUP_CFG)
    problems = []
    if config.get("options", "python_requires") != f">={floor}":
        problems.append(f"setup.cfg python_requires is {config.get('options', 'python_requires')}")
    if config.get("mypy", "python_version") != floor:
        problems.append(f"setup.cfg mypy python_version is {config.get('mypy', 'python_version')}")

    matrix = [str(version) for version in _ci_job("test")["strategy"]["matrix"]["python-version"]]
    if matrix != list(SUPPORTED_PYTHONS):
        problems.append(f"ci-cd.yml test matrix is {matrix}")
    if _job_python("kubernetes-min-client-cli") != floor:
        problems.append(f"kubernetes-min-client-cli runs Python {_job_python('kubernetes-min-client-cli')}")

    values = {"floor": floor, "newest": newest, "listed": ", ".join(SUPPORTED_PYTHONS)}
    for path, statements in PYTHON_RANGE_STATEMENTS.items():
        text = (REPO_ROOT / path).read_text()
        for statement in statements:
            if statement.format(**values) not in text:
                problems.append(f"{path} does not state {statement.format(**values)!r}")

    assert not problems, "; ".join(problems)


_FLOATING_BRANCH_REFS = frozenset({"master", "main", "refs/heads/master", "refs/heads/main"})
_SHA_PINNED_ACTIONS = frozenset({"aquasecurity/trivy-action", "trufflesecurity/trufflehog"})
_COMMIT_SHA_40 = re.compile(r"^[0-9a-f]{40}$")


def _workflow_action_uses(paths) -> list:
    """Return `(workflow_name, job_id, step_label, uses)` for every `uses:` in `paths`."""
    entries = []
    for path in paths:
        workflow = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        jobs = workflow.get("jobs") or {}
        for job_id, job in jobs.items():
            if not isinstance(job, dict):
                continue
            if isinstance(job.get("uses"), str):
                entries.append((path.name, job_id, "<job>", job["uses"].strip()))
            for index, step in enumerate(job.get("steps") or []):
                if isinstance(step, dict) and isinstance(step.get("uses"), str):
                    label = step.get("name") or f"step[{index}]"
                    entries.append((path.name, job_id, label, step["uses"].strip()))
    return entries


def _action_pinning_problems(paths) -> tuple:
    """Check workflows for floating `@master`/`@main` refs and unpinned security actions.

    Returns `(problems, seen_pinned_actions)`.
    """
    problems = []
    seen = set()
    for workflow_name, job_id, label, uses in _workflow_action_uses(paths):
        action, sep, ref = uses.partition("@")
        location = f"{workflow_name}:{job_id}:{label}"

        if sep and ref.lower() in _FLOATING_BRANCH_REFS:
            problems.append(f"{location} uses floating branch ref {uses!r}")

        repo = "/".join(action.lower().split("/")[:2])
        if repo in _SHA_PINNED_ACTIONS:
            seen.add(repo)
            if not sep or not _COMMIT_SHA_40.match(ref):
                problems.append(f"{location} must pin {repo} to a 40-char lowercase hex SHA, got {uses!r}")

    return problems, seen


@pytest.mark.parametrize(
    ("uses_value", "expected_problem_fragment"),
    [
        ("aquasecurity/trivy-action@master", "floating branch ref"),
        ("aquasecurity/trivy-action@v0.36.0", "40-char lowercase hex SHA"),
        ("aquasecurity/trivy-action/subpath@v0.36.0", "40-char lowercase hex SHA"),
        ("aquasecurity/trivy-action@ED142FD0673E97E23EAC54620CFB913E5CE36C25", "40-char lowercase hex SHA"),
        ("aquasecurity/trivy-action@ed142fd", "40-char lowercase hex SHA"),
        ("trufflesecurity/trufflehog@main", "floating branch ref"),
        ("trufflesecurity/trufflehog@v3.101.0", "40-char lowercase hex SHA"),
        ("some-org/some-action@refs/heads/main", "floating branch ref"),
        ("some-org/some-action@MASTER", "floating branch ref"),
    ],
)
def test_action_pinning_guard_rejects_floating_and_unpinned_refs(tmp_path, uses_value, expected_problem_fragment):
    workflow = tmp_path / "sample.yml"
    workflow.write_text(
        f"name: sample\non: push\njobs:\n  scan:\n    runs-on: ubuntu-latest\n    steps:\n      - uses: {uses_value}\n",
        encoding="utf-8",
    )

    problems, _ = _action_pinning_problems([workflow])
    assert any(expected_problem_fragment in problem for problem in problems), problems


def test_action_pinning_guard_rejects_floating_reusable_workflow_ref(tmp_path):
    workflow = tmp_path / "caller.yml"
    workflow.write_text(
        "name: caller\non: push\njobs:\n  call:\n    uses: some-org/some-repo/.github/workflows/ci.yml@main\n",
        encoding="utf-8",
    )

    problems, _ = _action_pinning_problems([workflow])
    assert any("floating branch ref" in problem for problem in problems), problems


def test_action_pinning_guard_accepts_full_lowercase_sha_with_tag_comment(tmp_path):
    workflow = tmp_path / "sample.yml"
    workflow.write_text(
        "name: sample\n"
        "on: push\n"
        "jobs:\n"
        "  scan:\n"
        "    runs-on: ubuntu-latest\n"
        "    steps:\n"
        "      - uses: actions/checkout@v6\n"
        "      - uses: aquasecurity/trivy-action@ed142fd0673e97e23eac54620cfb913e5ce36c25 # v0.36.0\n"
        "      - uses: trufflesecurity/trufflehog@3dc82c45120c916f3c5bbc5d56f4a75bbb70cb47 # v3.101.0\n",
        encoding="utf-8",
    )

    problems, seen = _action_pinning_problems([workflow])
    assert problems == []
    assert seen == _SHA_PINNED_ACTIONS


def test_workflows_pin_security_actions_and_ban_floating_branch_refs():
    """No workflow may use `@master`/`@main`; Trivy and TruffleHog must be pinned to 40-char SHAs (#510)."""
    workflows = sorted((REPO_ROOT / ".github" / "workflows").glob("*.y*ml"))
    assert workflows, "no GitHub Actions workflows were found"

    problems, seen = _action_pinning_problems(workflows)
    assert not problems, "; ".join(problems)
    assert seen == _SHA_PINNED_ACTIONS, f"expected to verify {_SHA_PINNED_ACTIONS}, only saw {seen}"
