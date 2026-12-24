"""Regression checks for maintained support documentation."""

import ast
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from markdown_it import MarkdownIt
from markdown_it.tree import SyntaxTreeNode

import acm_switchover
from lib.path_safety import validate_safe_filesystem_path
from lib.validation import InputValidator
from scripts.release import run_lab_role_controller as lab_controller_cli
from tests.markdown_code import code_blocks, code_spans
from tests.release.scenarios.catalog import SCENARIOS_BY_ID

REPO_ROOT = Path(__file__).resolve().parents[1]
LAB_CONTROLLER_SCHEMA_DOC = "docs/development/lab-role-controller-live-lab-config-schema.md"
LAB_CONTROLLER_READ_ONLY_DISCOVERY_DOC = "docs/development/lab-role-controller-read-only-discovery-design.md"
LAB_CONTROLLER_READ_ONLY_BACKEND_DOC = "docs/development/lab-role-controller-read-only-backend-design.md"
LAB_CONTROLLER_READ_ONLY_LIVE_TRANSPORT_REVIEW_DOC = (
    "docs/development/lab-role-controller-read-only-live-transport-design-review.md"
)
LAB_CONTROLLER_READ_ONLY_LIVE_PREFLIGHT_PILOT_DOC = (
    "docs/development/lab-role-controller-read-only-live-preflight-pilot-design.md"
)
LAB_CONTROLLER_SAFETY_DOCS = (
    "docs/development/lab-role-controller-live-readiness-design.md",
    LAB_CONTROLLER_SCHEMA_DOC,
    LAB_CONTROLLER_READ_ONLY_DISCOVERY_DOC,
    LAB_CONTROLLER_READ_ONLY_BACKEND_DOC,
    LAB_CONTROLLER_READ_ONLY_LIVE_TRANSPORT_REVIEW_DOC,
    LAB_CONTROLLER_READ_ONLY_LIVE_PREFLIGHT_PILOT_DOC,
    "docs/development/lab-role-controller-agent-instructions.md",
)

CONTRIBUTING_DOC = "CONTRIBUTING.md"
TESTING_DOC = "docs/development/testing.md"
ARCHITECTURE_DOC = "docs/development/architecture.md"
LAB_CONTROLLER_SPEC_DOC = "docs/development/lab-role-controller-spec.md"
LAB_PHASE9_CHECKLIST_DOC = "docs/development/lab-phase9-readiness-checklist.md"
RELEASE_README_DOC = "tests/release/README.md"
CONTRIBUTOR_DOCS = (CONTRIBUTING_DOC, TESTING_DOC, ARCHITECTURE_DOC)


def _read(path: str) -> str:
    return (REPO_ROOT / path).read_text(encoding="utf-8")


def _assert_argocd_script_only_in_deprecated_context(path: str, content: str) -> None:
    lines = content.splitlines()

    for idx, line in enumerate(lines):
        if "argocd-manage.sh" not in line:
            continue

        window_start = max(0, idx - 2)
        window_end = min(len(lines), idx + 3)
        context = "\n".join(lines[window_start:window_end]).lower()
        assert (
            "deprecated" in context or "removed" in context
        ), f"Active argocd-manage.sh guidance remains in {path}: {line}"


def _assert_no_real_live_config_literals(path: str, content: str) -> None:
    lowered = content.lower()
    forbidden_literals = (
        "https://",
        "http://",
        "bearer ",
        "token=",
        "password=",
        "secret=",
        "~/.kube",
        "/home/",
        "/tmp/",
    )
    for literal in forbidden_literals:
        assert literal not in lowered, f"{path} contains forbidden live-config-like literal {literal!r}"

    assert "cluster-id" not in lowered, f"{path} contains a private-cluster-ID-like marker"


def test_docs_index_surfaces_collection_and_tldr_docs():
    """Docs landing page should point readers to newer major documentation areas."""
    content = _read("docs/README.md")

    assert "ansible-collection" in content
    assert "ACM_SWITCHOVER_RUNBOOK_TLDR.md" in content


def test_tests_readmes_cover_current_test_surfaces():
    """Test docs should mention collection, E2E, and newer tool coverage."""
    tests_readme = _read("tests/README.md")
    scripts_readme = _read("tests/README-scripts-tests.md")

    assert "ansible_collections/tomazb/acm_switchover/tests/" in tests_readme
    assert "tests/e2e/README.md" in tests_readme
    assert "check_rbac.py" in scripts_readme
    assert "generate-merged-kubeconfig.sh" in scripts_readme


def test_contributing_matches_current_dev_workflow():
    """Contributor guide should match current environment and test guidance."""
    content = _read("CONTRIBUTING.md")

    for token in (".venv", "requirements-dev.txt", "./run_tests.sh", "CHANGELOG.md"):
        assert token in content, f"Missing {token} from CONTRIBUTING.md"


CI_WORKFLOW = ".github/workflows/ci-cd.yml"

# Matches the governing formatter invocations only: a line whose command is black or isort and
# which passes --line-length explicitly. pylint/flake8 `--max-line-length` is deliberately not
# matched (see _ci_governing_line_length).
_FORMATTER_LINE_LENGTH = re.compile(r"^\s*(?:black|isort)\b[^\n]*?--line-length[ =](\d+)", re.MULTILINE)


def _ci_governing_line_length() -> str:
    """Read the line length CI actually enforces, from its black/isort invocations.

    `setup.cfg` is deliberately NOT the source of truth for this number. CI does consult
    `setup.cfg` — flake8 discovers it from the repository root, so its `[flake8]` `exclude` and
    `ignore` settings apply — but the explicit command-line flags override the individual values
    they name. flake8 itself gets `--max-line-length` only on its second, `--exit-zero` pass, so
    that pass reports a long line and cannot fail the build; the first flake8 pass
    (`--select=E9,F63,F7,F82`, no `--exit-zero`) does block, but only on syntax errors and
    undefined names, never on line length. The value that can break a build over line length is
    the one handed to `black --check` and `isort --check-only`.

    A parse failure raises instead of falling back to a default. A silent fallback would
    reproduce precisely the defect class this guardrail exists to catch: a documented number
    that no longer tracks the value CI enforces.
    """
    workflow = _read(CI_WORKFLOW)
    values = set(_FORMATTER_LINE_LENGTH.findall(workflow))

    assert values, (
        f"could not parse a --line-length from any black/isort invocation in {CI_WORKFLOW}; "
        "this guardrail must fail loudly rather than assume a default"
    )
    assert len(values) == 1, (
        f"{CI_WORKFLOW} passes disagreeing --line-length values to black/isort: {sorted(values)}. "
        "CONTRIBUTING.md cannot document one maximum until CI agrees with itself."
    )
    return values.pop()


def test_contributing_line_length_matches_ci():
    """Contributor line-length guidance must match the line length CI enforces.

    The maximum is parsed from the workflow's black/isort invocations rather than hard-coded or
    read from `setup.cfg`, so this test actually breaks if CI's enforced line length moves and
    CONTRIBUTING.md is not updated to match.
    """
    content = _read(CONTRIBUTING_DOC)
    max_line_length = _ci_governing_line_length()

    assert re.search(rf"[Mm]aximum line length:\s*{re.escape(max_line_length)}\b", content), (
        f"CONTRIBUTING.md must state the {max_line_length}-character maximum line length that "
        f"CI enforces via the black/isort --line-length flags in {CI_WORKFLOW}"
    )

    # "100 characters" is the specific obsolete phrasing this guardrail was written to catch.
    # Skip it only if the configured value is itself 100: the dynamic assertion above already
    # covers correctness then, and this literal would otherwise reject the true value.
    if max_line_length != "100":
        assert "100 characters" not in content, "CONTRIBUTING.md still states the obsolete 100-character limit"


def test_contributing_routes_validation_to_modular_owners():
    """Contributor guide must route changes to current owners, not the retired validator class."""
    content = _read(CONTRIBUTING_DOC)

    for token in (
        "lib/validation.py",
        "modules/preflight/",
        "preflight_coordinator",
        "lib/workflow.py",
        "lib/operation_runners.py",
        "tests/release/checks/",
        "tests/release/lab_controller/",
    ):
        assert token in content, f"CONTRIBUTING.md must route work to {token}"

    assert not re.search(
        r"[Aa]dd (?:a )?method to\s+`?PreflightValidator", content
    ), "CONTRIBUTING.md still teaches the obsolete 'add a method to PreflightValidator' recipe"


def test_contributing_names_primary_branch_and_start_gate():
    """Contributor guide must name the development branch and the mandatory reading gate."""
    content = _read(CONTRIBUTING_DOC)

    assert "AGENTS.md" in content, "CONTRIBUTING.md must direct contributors to AGENTS.md"
    assert re.search(
        r"`ansible`[^\n]*(primary|development) branch", content
    ), "CONTRIBUTING.md must identify `ansible` as the primary development branch"


OPERATOR_DOC_DIRS = ("docs/getting-started", "docs/operations", "docs/deployment")
# The branch policy declares each branch as "`name` is the ... branch".
_BRANCH_DECLARATION = re.compile(r"`([^`\s]+)` is the [^`\n]*?\bbranch\b")
_SHELL_COMMENT = re.compile(r"(?:^|\s)#(?=\s|$).*$")
# Shell control and grouping operators that delimit commands without requiring whitespace.
_SHELL_CONTROL_CHARS = "()&|;"
_SHELL_GROUP_TOKENS = {"{", "}"}
# Where each command word `git` starts: at start of line, after whitespace, or after a shell
# control/grouping operator (`(`, `;`, `&`, `|`, `{`).
_GIT_START = re.compile(r"(?<![^\s(;&|{])(?=git\s)")
# Subcommands whose positional operands are refs. A `--branch`/`-b` value is a ref for any subcommand.
_REF_SUBCOMMANDS = {"checkout", "fetch", "merge", "pull", "rebase", "reset", "switch"}
# URLs that fetch a ref by name: GitHub archives, raw files, and pip VCS installs.
_REF_URLS = (
    re.compile(r"/archive/([^/\s\"'`]+?)\.(?:zip|tar\.gz)\b"),
    re.compile(r"raw\.githubusercontent\.com/[^/\s]+/[^/\s]+/([^/\s\"'`]+)/"),
    re.compile(r"\bgit\+[^\s@\"'`]+@([^\s#\"'`]+)"),
)


def _operator_docs() -> list:
    in_dirs = (path for directory in OPERATOR_DOC_DIRS for path in (REPO_ROOT / directory).glob("*.md"))
    return ["README.md"] + sorted(str(path.relative_to(REPO_ROOT)) for path in in_dirs)


def _policy_branch_names() -> set:
    """Branches the AGENTS.md branch policy declares, in the form "`name` is the ... branch"."""
    return set(_BRANCH_DECLARATION.findall(_agents_section(r"repository identity")))


def _branch_install_logical_lines(markdown: str):
    """Yield (line number, text) for every line, code and prose alike.

    A line that ends in a backslash continues on the next one; the joined line is reported at
    its first line. Backticks and `# ` comments are removed.
    """
    pending, start = "", 0
    for number, line in enumerate(markdown.splitlines(), start=1):
        start = start if pending else number
        pending += line
        if pending.endswith("\\"):
            pending = pending[:-1] + " "
            continue
        yield start, _SHELL_COMMENT.sub("", pending.replace("`", " "))
        pending = ""


def _shell_command_words(text: str) -> list:
    """Tokenize one shell command starting at `text`, stopping at any control or grouping operator.

    Preserves quoted operands and returns all tokens parsed before an unmatched prose apostrophe.
    """
    lexer = shlex.shlex(text, posix=True, punctuation_chars=_SHELL_CONTROL_CHARS)
    lexer.whitespace_split = True
    lexer.commenters = ""
    words = []
    while True:
        try:
            token = lexer.get_token()
        except ValueError:  # an unmatched apostrophe in later prose
            break
        if token is None:
            break
        if token in _SHELL_GROUP_TOKENS or (token and all(ch in _SHELL_CONTROL_CHARS for ch in token)):
            break
        words.append(token)
    return words


def _git_ref_operands(segment: str) -> set:
    """Whole ref operands of a git invocation: `--branch`/`-b` values and the positional operands
    of a ref-taking subcommand. Clone URLs and directories, and config values, are not refs."""
    words = _shell_command_words(segment)
    if not words or words[0] != "git":
        return set()
    words = words[1:]
    while words and words[0].startswith("-"):  # global options; -C and -c take a value
        words = words[2:] if words[0] in ("-C", "-c") else words[1:]
    subcommand, operands = (words[0], words[1:]) if words else ("", [])
    refs = set()
    for index, word in enumerate(operands):
        if word.startswith("--branch="):
            refs.add(word.split("=", 1)[1])
        elif word in ("-b", "--branch") and index + 1 < len(operands):
            refs.add(operands[index + 1])
        elif word.startswith("-b") and word != "-b":  # the attached form, `-bmain`
            refs.add(word[2:])
        elif subcommand in _REF_SUBCOMMANDS and not word.startswith("-"):
            refs.add(word)
    return refs


def _named_branches(refs: set, branches: set) -> set:
    """Branches that a ref names whole: `main`, `origin/main`, `refs/heads/main`, `+main:local`."""
    sources = {ref.lstrip("+").split(":", 1)[0] for ref in refs}
    return {
        branch
        for branch in branches
        for source in sources
        if re.fullmatch(rf"(?:refs/heads/|refs/remotes/[^/]+/|[^/]+/)?{re.escape(branch)}", source)
    }


def _branch_install_offenders(name: str, markdown: str, branches: set) -> list:
    """Lines that install or upgrade from a branch, as "path:line reason" entries.

    Every line counts, code and prose alike: a branch ref (`refs/heads/`), a URL that fetches a
    branch by name, and a git command whose ref operand names a branch.
    """
    offenders = []
    for number, text in _branch_install_logical_lines(markdown):
        if "refs/heads/" in text:
            offenders.append((number, f"names a branch ref: {text.strip()}"))
        fetched = branches.intersection(ref for pattern in _REF_URLS for ref in pattern.findall(text))
        if fetched:
            offenders.append((number, f"fetches branch {sorted(fetched)}: {text.strip()}"))
        for match in _GIT_START.finditer(text):
            command = text[match.start() :]
            refs = _git_ref_operands(command)
            named = _named_branches(refs, branches)
            if named:
                offenders.append((number, f"git command names branch {sorted(named)}: {command.strip()}"))
    return [f"{name}:{number} {reason}" for number, reason in sorted(offenders)]


def test_policy_branch_names_hold_branches_only():
    """The guardrail's branch set is what the policy declares a branch, and nothing else (#546)."""
    names = _policy_branch_names()

    assert {"main", "ansible"} <= names
    assert not names & {"ansible-core", "v2.0.x", "vX.Y.Z", "origin/ansible", "git clone"}


def test_branch_install_guardrail_flags_fenced_and_inline_commands():
    sample = "\n".join(
        [
            "```bash",
            "wget https://github.com/tomazb/rh-acm-switchover/archive/refs/heads/main.zip",
            "git pull origin main",
            "```",
            "Then run `git checkout ansible` to follow development.",
        ]
    )

    offenders = _branch_install_offenders("sample.md", sample, {"main", "ansible"})

    assert [entry.split(" ", 1)[0] for entry in offenders] == ["sample.md:2", "sample.md:3", "sample.md:5"]


@pytest.mark.parametrize(
    "command",
    [
        "git clone --branch=main https://github.com/tomazb/rh-acm-switchover.git",
        "git clone -b main https://github.com/tomazb/rh-acm-switchover.git",
        "git clone -bmain https://github.com/tomazb/rh-acm-switchover.git",
        "git -C rh-acm-switchover pull origin main",
        'git -C "" pull origin main',
        '(git -C "" pull origin main)',
        "git fetch origin +main:main",
        "git merge origin/main",
        "git rebase refs/remotes/origin/main",
        "git reset --hard origin/main",
        "git switch main",
        "(cd rh-acm-switchover && git pull origin main)",
        "(git pull origin main)",
        "{ git pull origin main; }",
        "wget https://github.com/tomazb/rh-acm-switchover/archive/main.zip",
        "curl -fsSLO https://github.com/tomazb/rh-acm-switchover/archive/main.tar.gz",
        "pip install git+https://github.com/tomazb/rh-acm-switchover.git@main",
        "curl -fsSLO https://raw.githubusercontent.com/tomazb/rh-acm-switchover/main/scripts/setup.sh",
    ],
)
def test_branch_install_guardrail_flags_each_branch_form(command):
    offenders = _branch_install_offenders("sample.md", f"```bash\n{command}\n```", {"main", "ansible"})

    assert [entry.split(" ", 1)[0] for entry in offenders] == ["sample.md:2"], offenders


@pytest.mark.parametrize(
    "sample",
    [
        "Download the latest release:\n[archive](https://github.com/tomazb/rh-acm-switchover/archive/main.zip)",
        "Fetch the script from\n<https://raw.githubusercontent.com/tomazb/rh-acm-switchover/main/scripts/setup.sh>",
        "~~~bash\ngit pull origin main\n~~~",
    ],
)
def test_branch_install_guardrail_reads_links_and_tilde_fences(sample):
    offenders = _branch_install_offenders("sample.md", sample, {"main", "ansible"})

    assert [entry.split(" ", 1)[0] for entry in offenders] == ["sample.md:2"], offenders


@pytest.mark.parametrize(
    "line",
    [
        "Check `git status`, then run `git pull origin main`.",
        "git pull git main",
        "git clone git -b main",
        "Use git to fetch: git fetch git +main:main",
        """Run `git pull origin "main"`, then run `git status` if it's needed.""",
        "Run `git clone -b 'ansible' ./local`, then run `git status` to see what's changed.",
        "Run git pull origin main if it's a fresh install.",
        "See #546 before you run git pull origin main to upgrade.",
    ],
)
def test_branch_install_guardrail_reads_every_git_command_in_prose(line):
    """A second git command on a line, an operand that is the word `git`, an apostrophe, a quoted operand before an
    apostrophe in later prose, and a `#` that starts no comment do not hide a command."""
    offenders = _branch_install_offenders("sample.md", line, {"main", "ansible"})

    assert [entry.split(" ", 1)[0] for entry in offenders] == ["sample.md:1"], offenders


def test_branch_install_guardrail_joins_continued_lines():
    sample = "\n".join(
        ["```bash", "git clone \\", "  --branch main \\", "  https://github.com/tomazb/rh-acm-switchover.git", "```"]
    )

    offenders = _branch_install_offenders("sample.md", sample, {"main", "ansible"})

    assert [entry.split(" ", 1)[0] for entry in offenders] == ["sample.md:2"], offenders


def test_branch_install_guardrail_accepts_tag_pins_and_prose():
    sample = "\n".join(
        [
            "A plain `git clone` checks out `main`, the latest release. Development is on `ansible`.",
            "```bash",
            "git clone https://github.com/tomazb/rh-acm-switchover.git",
            'git clone --branch "v${VERSION}" https://github.com/tomazb/rh-acm-switchover.git',
            "git clone -bv2.0.0 https://github.com/tomazb/rh-acm-switchover.git",
            "git fetch --tags origin",
            'git checkout "v${VERSION}"',
            '(cd rh-acm-switchover && git checkout "v${VERSION}")',
            "git clone https://github.com/tomazb/rh-acm-switchover.git && pip install ansible-core",
            "git clone https://github.com/tomazb/rh-acm-switchover.git && pip install ansible",
            "# Do not run git pull origin main to upgrade; check out a release tag.",
            'pip install "git+https://github.com/tomazb/rh-acm-switchover.git@v${VERSION}"',
            'curl -fsSLO "https://github.com/tomazb/rh-acm-switchover/archive/refs/tags/v${VERSION}.tar.gz"',
            "git clone https://github.com/tomazb/rh-acm-switchover.git main",
            "git clone https://github.com/ansible/awx-operator.git",
            "git clone https://github.com/tomazb/rh-acm-switchover.git /opt/ansible/switchover",
            "git config init.defaultBranch main",
            "```",
        ]
    )

    assert _branch_install_offenders("sample.md", sample, _policy_branch_names()) == []


def test_operator_docs_do_not_install_or_upgrade_from_a_branch():
    """Operators install a release: no branch archive or download, no git command that names a branch (#546)."""
    branches = _policy_branch_names()
    docs = _operator_docs()
    assert branches and INSTALL_DOC in docs, "the guardrail found no policy branch or no install guide to check"

    offenders = [entry for path in docs for entry in _branch_install_offenders(path, _read(path), branches)]
    assert not offenders, "\n".join(offenders)


def test_removed_kustomize_and_quick_start_are_absent_and_unreferenced():
    """Removed deploy/kustomize and quick-start.sh entrypoints must not stay or drift back into docs."""
    assert not (REPO_ROOT / "deploy" / "kustomize").exists(), "deploy/kustomize must remain removed (#467)"
    assert not (REPO_ROOT / "quick-start.sh").exists(), "quick-start.sh must remain removed (#474)"

    for path in (
        "README.md",
        "docs/deployment/rbac-deployment.md",
        "docs/development/rbac-implementation.md",
        "docs/getting-started/install.md",
        "docs/operations/quickref.md",
        ARCHITECTURE_DOC,
        "docs/development/code-walkthrough.md",
        "lib/rbac_validator.py",
    ):
        content = _read(path)
        assert "deploy/kustomize" not in content, f"{path} still references removed deploy/kustomize (#467)"
        assert "quick-start.sh" not in content, f"{path} still references removed quick-start.sh (#474)"


def test_argocd_guardrail_matches_script_without_dot_slash_prefix():
    """The guardrail should match deprecated script guidance regardless of path prefix."""
    _assert_argocd_script_only_in_deprecated_context(
        "sample.md",
        "Bash alternative (deprecated): `scripts/argocd-manage.sh` is deprecated.\n",
    )


def test_argocd_guardrail_accepts_deprecation_marker_in_nearby_context():
    """A nearby deprecation marker should satisfy the guardrail for a code example."""
    _assert_argocd_script_only_in_deprecated_context(
        "sample.md",
        "Deprecated:\n`argocd-manage.sh --context hub --mode pause`\n",
    )


def test_argocd_guardrail_rejects_non_deprecated_script_guidance():
    """Any active argocd-manage.sh recommendation should still fail the guardrail."""
    with pytest.raises(AssertionError):
        _assert_argocd_script_only_in_deprecated_context(
            "sample.md",
            "Run `argocd-manage.sh --context hub --mode pause` before the switchover.\n",
        )


def test_install_quick_test_mentions_supported_virtualenv_names():
    """Quick-test guidance should clarify both supported virtualenv directory names."""
    content = _read("docs/getting-started/install.md")
    quick_test_section = content.split("### Quick Test", 1)[1].split("### Enable Bash Completions", 1)[0]

    assert "source .venv/bin/activate" in quick_test_section
    assert "source venv/bin/activate" in quick_test_section


def test_active_operator_docs_do_not_recommend_deprecated_argocd_script():
    """Active operator guidance may mention the script only as deprecated, never as the recommended path."""
    guarded_paths = (
        "docs/operations/usage.md",
        "docs/operations/quickref.md",
        "docs/ACM_SWITCHOVER_RUNBOOK.md",
        ".claude/skills/operations/preflight-validation.skill.md",
    )

    for path in guarded_paths:
        _assert_argocd_script_only_in_deprecated_context(path, _read(path))


def test_removed_bash_argocd_script_routes_to_supported_paths():
    """The argocd-manage.sh removal note must route operators to the supported form factors."""
    content = _read("scripts/README.md")

    assert "argocd-manage.sh" in content
    assert "removed" in content
    assert "--argocd-resume-only" in content
    assert "argocd_manage" in content


def test_collection_migration_map_tracks_current_cli_surface():
    """The collection migration map must not preserve stale Python option names."""
    content = _read("ansible_collections/tomazb/acm_switchover/docs/cli-migration-map.md")

    assert "--generate-kubeconfig" not in content
    assert "--skip-kubeconfig-generation" in content
    assert "--manage-auto-import-strategy" in content
    assert "--log-format" in content


def _settings_leaf_keys(value: dict, prefix: str = "") -> set[str]:
    keys: set[str] = set()
    for key, item in value.items():
        if isinstance(item, dict):
            keys |= _settings_leaf_keys(item, f"{prefix}{key}.")
        else:
            keys.add(f"{prefix}{key}")
    return keys


@pytest.mark.parametrize(
    "name",
    [
        "acm_switchover_operation",
        "acm_switchover_features",
        "acm_switchover_execution",
        "acm_switchover_rbac_bootstrap",
    ],
)
def test_collection_settings_keys_agree_across_table_reference_defaults_and_example(name):
    """#630: the keys the collection requires are the documented, defaulted and exemplified ones."""
    from ansible_collections.tomazb.acm_switchover.plugins.module_utils.constants import SETTINGS_DICTIONARY_KEYS

    collection = REPO_ROOT / "ansible_collections/tomazb/acm_switchover"
    required = set(SETTINGS_DICTIONARY_KEYS[name])

    section = _read("ansible_collections/tomazb/acm_switchover/docs/variable-reference.md").split(f"### `{name}`\n")[1]
    table = re.search(r"(?:^\|.*\n)+", section, flags=re.M)
    assert table and set(re.findall(r"^\| `([a-z_.]+)` \|", table.group(0), flags=re.M)) == required

    sources = [*sorted(collection.glob("roles/*/defaults/main.yml")), collection / "examples/group_vars/all.yml"]
    supplied = {path: yaml.safe_load(path.read_text(encoding="utf-8")) or {} for path in sources}
    defining = {path: value[name] for path, value in supplied.items() if name in value}
    assert defining
    for path, value in defining.items():
        assert _settings_leaf_keys(value) == required, path.relative_to(REPO_ROOT)


def test_collection_variable_reference_documents_checkpoint_and_klusterlet_controls():
    """Variable docs must cover the current checkpoint and post-activation control surface."""
    content = _read("ansible_collections/tomazb/acm_switchover/docs/variable-reference.md")

    assert "acm_switchover_execution.checkpoint.reset_from" in content
    assert "acm_switchover_execution.concurrency.klusterlet_probe_workers" in content
    assert "acm_switchover_execution.concurrency.klusterlet_remediation_workers" in content
    assert "acm_switchover_execution.timeouts.klusterlet_recheck_seconds" in content
    assert "acm_switchover_execution.timeouts.klusterlet_recheck_interval_seconds" in content
    assert "acm_switchover_features.klusterlet.strict_remediation" in content
    assert "acm_switchover_discovery.bridge_script" in content
    assert "scripts/discover-hub.sh" in content


def test_ssa_01_documentation_contract_is_complete():
    """Safety-critical SSA-01 facts must stay visible in their operator and developer owners."""
    required_contracts = {
        "CHANGELOG.md": ("distinct physical-hub",),
        "README.md": ("same physical Kubernetes cluster", "kube-system", "Namespace UID"),
        "ansible_collections/tomazb/acm_switchover/README.md": (
            "same physical Kubernetes cluster",
            "kube-system",
            "Namespace UID",
        ),
        "docs/development/architecture.md": (
            "_collect_hub_identities",
            "validate_distinct_hub_identities",
            "ensure_hub_identities",
        ),
        "ansible_collections/tomazb/acm_switchover/docs/architecture.md": (
            "identity_barrier",
            "action-local",
            "post-barrier",
        ),
        "docs/operations/usage.md": ("same physical Kubernetes cluster", "fresh"),
        "docs/reference/validation-rules.md": ("same physical Kubernetes cluster", "fails closed"),
        "docs/ansible-collection/parity-matrix.md": ("distinct physical-hub",),
        "docs/ansible-collection/behavior-map.md": ("distinct physical-hub",),
        "ansible_collections/tomazb/acm_switchover/docs/coexistence.md": (
            "distinct physical-hub",
            "independent",
        ),
        "ansible_collections/tomazb/acm_switchover/docs/variable-reference.md": (
            "acm_switchover_test_overrides.non_live_hub_identities",
            "native",
            "Ansible check mode",
        ),
        "ansible_collections/tomazb/acm_switchover/docs/cli-migration-map.md": (
            "same physical Kubernetes cluster",
            "restore-only",
            "decommission",
        ),
        "docs/ansible-collection/scenario-catalog.md": ("distinct-physical-hub",),
        "docs/ansible-collection/test-migration-catalog.md": (
            "test_distinct_hub_identity_barrier.py",
            "test_validation_parity.py",
        ),
        "thermos-resolution-plan.md": ("SSA-A2", "SSA-P2", "#267"),
    }

    for path, required_terms in required_contracts.items():
        content = re.sub(r"\s+", " ", _read(path))
        for term in required_terms:
            assert term in content, f"{path} must document SSA-01 term {term!r}"

    tracker = _read("thermos-resolution-plan.md")
    ssa_01_section = tracker.split("#### SSA-01: Distinct Physical Hub Guard", 1)[1].split("#### SSA-02:", 1)[0]
    for term in ("SSA-A2", "SSA-P2", "issue #267", "Implementation evidence", "same-context refusal"):
        assert term in ssa_01_section, f"SSA-01 tracker evidence must retain {term!r}"

    root_readme = _read("README.md")
    released_hardening = root_readme.split("## Production Resilience Hardening In 1.7.10", 1)[1].split("---", 1)[0]
    assert "distinct physical" not in released_hardening.lower()
    assert "## Current normal two-hub safety" in root_readme

    scenario_catalog = _read("docs/ansible-collection/scenario-catalog.md")
    assert "may use the explicit non-live test override" in scenario_catalog
    assert "otherwise the action reads live UIDs" in scenario_catalog

    collection_architecture = _read("ansible_collections/tomazb/acm_switchover/docs/architecture.md")
    for term in (
        "Fail before Kubernetes mutation or mutation-capable recovery",
        "Checkpoint identity handling, including disabled checkpoints",
        "Failure after post-barrier preflight or switchover phases",
        "Controller reporting may still write",
    ):
        assert term in collection_architecture


def test_decommission_outcome_and_target_identity_contracts_are_published():
    """R4-03 operator docs must keep the five substep outcomes and the identity limit.

    Pins outcome identifiers and relations, then parses the operator-facing
    identity table to bind each property's status and ownership to that property.
    Prose spelling and nested negation are not the identity-status authority.
    """
    usage = _read("docs/operations/usage.md")
    section = usage.split("## Decommission Old Hub", 1)[1].split("## Troubleshooting", 1)[0]
    decommission = re.sub(r"\s+", " ", section)
    for outcome in ("not_requested", "precondition_noop", "completed", "refused", "failed"):
        assert f"`{outcome}`" in decommission, f"usage decommission section must name {outcome}"
    assert "would_change" in decommission
    assert "non-zero" in decommission
    assert "intended old hub" in decommission
    assert "outstanding observability teardown record" in decommission
    assert "does not require `changed`" in decommission
    assert "does not emit `refused`" in decommission
    assert "does not bind the switchover" in decommission
    assert re.search(r"precondition_noop.{0,700}not `completed`", decommission)
    assert re.search(r"namespace is still present is not this outcome", decommission)

    identity_section = section.split("**What that identity does not prove.**", 1)[1].split("**Modes.**", 1)[0]
    rows = [
        [" ".join(cell.translate(str.maketrans("", "", "*_`")).split()) for cell in line.strip().strip("|").split("|")]
        for line in identity_section.splitlines()
        if line.strip().startswith("|")
    ]
    assert rows[0] == ["Identity property", "R4-03 status", "Owner"]
    assert len(rows[1]) == 3 and all(re.fullmatch(r":?-+:?", cell) for cell in rows[1])
    identity_status = {}
    identity_owner = {}
    for row in rows[2:]:
        assert len(row) == 3, "identity contract rows must contain property, status, and owner"
        property_name, status, owner = row
        assert property_name not in identity_status, "identity properties must have one unambiguous status"
        identity_status[property_name] = status
        identity_owner[property_name] = owner
    assert identity_status == {
        "Recorded resource / UID identity": "provided by R4-03",
        "Collection standalone resume continuity to the recorded physical cluster": "provided by R4-03",
        "Initial wrong-hub / expected-target selection": "not provided by R4-03",
    }
    assert identity_owner["Initial wrong-hub / expected-target selection"] == "SSA-02"

    parity = re.sub(r"\s+", " ", _read("docs/ansible-collection/parity-matrix.md"))
    for outcome in ("not_requested", "precondition_noop", "completed", "refused", "failed"):
        assert f"`{outcome}`" in parity
    assert "The collection role does not emit `refused`" in parity
    assert re.search(r"precondition_noop.{0,80}not `completed`", parity)
    assert re.search(r"not initial wrong-target protection.{0,30}SSA-02", parity)
    assert "usage.md#decommission-old-hub" in parity

    readme = re.sub(r"\s+", " ", _read("ansible_collections/tomazb/acm_switchover/README.md"))
    assert re.search(r"different property.{0,120}intended old hub", readme)
    assert "docs/operations/usage.md" in readme


def test_collection_artifact_schema_documents_current_checkpoint_contract():
    """Checkpoint docs must describe schema 2.0 and non-mutating validate/dry-run behavior."""
    content = _read("ansible_collections/tomazb/acm_switchover/docs/artifact-schema.md")

    assert '"schema_version": "2.0"' in content
    assert "operation_identity" in content
    assert '"primary_cluster_uid": "d1f2b8a0-0000-4000-9000-111111111111"' in content
    assert '"secondary_cluster_uid": "e3a4c9b1-0000-4000-9000-222222222222"' in content
    assert '"primary_kubeconfig": "./kubeconfigs/primary.kubeconfig"' not in content
    assert '"secondary_kubeconfig": "./kubeconfigs/secondary.kubeconfig"' not in content
    assert "checkpoint.reset_from" in content
    assert "validate" in content
    assert "dry_run" in content
    assert "locked_by" not in content


def test_rbac_docs_match_observability_route_and_scale_permissions():
    """Operator-facing RBAC docs must not drift from the enforced observability matrix."""
    rbac_requirements = _read("docs/deployment/rbac-requirements.md")

    assert "- **Verbs**: `get`" in rbac_requirements
    assert "- **Verbs**: `get`, `list`\n- **Scope**: Namespace-scoped (various)" not in rbac_requirements
    assert "`statefulsets/scale` (get, patch)" in rbac_requirements


def test_rbac_requirements_document_current_cluster_read_permissions():
    """RBAC requirements must include the cluster-wide read surface shipped in manifests."""
    content = _read("docs/deployment/rbac-requirements.md")

    assert "- **Resources**: `namespaces`\n- **Verbs**: `get`, `list`" in content
    assert "#### Nodes" in content
    assert "- **Resources**: `nodes`\n- **Verbs**: `get`, `list`" in content
    assert "#### ClusterOperators" in content
    assert "- **Resources**: `clusteroperators`\n- **Verbs**: `get`, `list`" in content
    assert "#### ClusterVersions" in content
    assert "- **Resources**: `clusterversions`\n- **Verbs**: `get`, `list`" in content


def test_rbac_requirements_document_current_namespace_permissions():
    """Namespace-scoped RBAC docs must include read resources and verbs from shipped Roles."""
    content = _read("docs/deployment/rbac-requirements.md")
    namespace_section = content.split("### Namespace-Scoped Resources", 1)[1].split("### Managed-Cluster", 1)[0]

    assert "- `pods` (get, list)" in namespace_section
    assert "- `backupstoragelocations` (get, list - velero.io)" in namespace_section
    assert "- `configmaps` (get, list, create, patch, delete)" in namespace_section


def test_rbac_requirements_document_the_import_secret_read_extension():
    """#628: post-activation needs the opt-in import Secret read; the docs must not deny it."""
    content = _read("docs/deployment/rbac-requirements.md")

    assert "sufficient for validation, switchover, and post-activation" not in content
    section = content.split("### Optional Import Secret Read Extension", 1)[1].split("\n### ", 1)[0]
    assert "`acm-switchover-import-secret-read`" in section
    assert "`<cluster>-import`" in section
    assert "deploy/rbac/extensions/import-secret-read/" in section
    for switch in (
        "setup-rbac.sh --include-import-secret-read",
        "rbac.includeImportSecretReadClusterRole=true",
        "include_import_secret_read: true",
        "check_rbac.py --include-import-secret-read",
    ):
        assert switch in section, switch
    assert "**Security:**" in section


def test_rbac_requirements_document_managed_cluster_namespace_read():
    """The spoke RBAC section must list the agent Namespace read and the policy re-apply (#433)."""
    content = _read("docs/deployment/rbac-requirements.md")
    spoke_section = content.split("### Managed-Cluster (Spoke) RBAC", 1)[1].split("\n## ", 1)[0]

    assert "`namespaces` (`get`)" in spoke_section
    assert "policy-managed-cluster-rbac.yaml" in spoke_section
    # The check that shows what re-applying the shipped file would change (#433 review round 2).
    assert "kubectl --context <governing-hub> diff -f deploy/acm-policies/policy-managed-cluster-rbac.yaml" in (
        spoke_section
    )
    # Each fixed reason has its own entry; the upgrade note also names agent_namespace_forbidden,
    # so a bare substring check would survive deleting that entry.
    for reason in ("agent_namespace_forbidden", "agent_namespace_missing", "agent_namespace_api_unavailable"):
        assert f"\n- `{reason}`: " in spoke_section, reason


def test_policies_readme_direct_apply_role_grants_the_operator_matrix():
    """The README's kubectl fallback Role must match the managed-cluster operator matrix (#433)."""
    from lib.constants import MANAGED_CLUSTER_AGENT_NAMESPACE
    from lib.rbac_validator import RBACValidator

    content = _read("deploy/acm-policies/README.md")
    heredoc = content.split("kubectl --context <managed-cluster-context> apply -f - <<EOF\n", 1)[1].split("\nEOF", 1)[0]
    docs = [doc for doc in yaml.safe_load_all(heredoc) if doc]
    role = next(doc for doc in docs if doc["kind"] == "Role")
    binding = next(doc for doc in docs if doc["kind"] == "RoleBinding")
    service_account = next(doc for doc in docs if doc["kind"] == "ServiceAccount")
    granted = {
        (group, resource, verb)
        for rule in role["rules"]
        for group in rule["apiGroups"]
        for resource in rule["resources"]
        for verb in rule["verbs"]
    }
    table = RBACValidator.OPERATOR_MANAGED_CLUSTER_NAMESPACE_PERMISSIONS[MANAGED_CLUSTER_AGENT_NAMESPACE]

    assert role["metadata"]["namespace"] == MANAGED_CLUSTER_AGENT_NAMESPACE
    assert [rule for rule in role["rules"] if "resourceNames" in rule] == []
    assert granted == {(group, resource, verb) for group, resource, verbs in table for verb in verbs}
    # The example binding must grant that Role to the example service account.
    assert binding["metadata"]["namespace"] == MANAGED_CLUSTER_AGENT_NAMESPACE
    assert (binding["roleRef"]["kind"], binding["roleRef"]["name"]) == ("Role", role["metadata"]["name"])
    assert binding["subjects"] == [
        {
            "kind": "ServiceAccount",
            "name": service_account["metadata"]["name"],
            "namespace": service_account["metadata"]["namespace"],
        }
    ]


def test_policies_readme_commands_name_objects_the_policy_files_define():
    """A Policy or PlacementRule that a README command names must be one the shipped files define (#433)."""
    content = _read("deploy/acm-policies/README.md")
    managed_cluster_file = "deploy/acm-policies/policy-managed-cluster-rbac.yaml"
    shipped = {
        path: {(doc["kind"].lower(), doc["metadata"]["name"]) for doc in yaml.safe_load_all(_read(path)) if doc}
        for path in ("deploy/acm-policies/policy-rbac.yaml", managed_cluster_file)
    }
    named = set(
        re.findall(
            r"kubectl(?: --context \S+)? (?:get|describe|edit) (policy|placementrule) ([a-z0-9][a-z0-9.-]*)", content
        )
    )
    defined = set().union(*shipped.values())

    assert sorted(named - defined) == []
    # The README still shows how to read the managed-cluster policy and its placement by name.
    assert {pair for pair in shipped[managed_cluster_file] if pair[0] != "placementbinding"} <= named


def test_rbac_deployment_recommends_collection_bootstrap_before_deprecated_script():
    """Operator bootstrap docs should prefer the collection playbook over the deprecated script."""
    content = _read("docs/deployment/rbac-deployment.md")
    quick_start = content.split("## Quick Start", 1)[1].split("### Option 1", 1)[0]

    assert "playbooks/rbac_bootstrap.yml" in quick_start
    assert "scripts/setup-rbac.sh" in quick_start
    assert quick_start.index("playbooks/rbac_bootstrap.yml") < quick_start.index("scripts/setup-rbac.sh")
    assert "deprecated" in quick_start.lower()


def test_rbac_cleanup_removes_every_opt_in_extension_and_checks_revocation():
    """#628 round 2: a plain `kubectl delete -f deploy/rbac/` skips deploy/rbac/extensions/.

    The extension bindings name the operator service account, so leftovers grant cluster-wide Secret `get`
    (or the decommission deletes) to an account re-created later with the same name.
    """
    content = _read("docs/deployment/rbac-deployment.md")
    cleanup = content.split("## Cleanup", 1)[1].split("\n## ", 1)[0]
    commands = [" ".join(line.split()) for block in code_blocks(cleanup) for line in block.lines]

    manifest_deletes = [c for c in commands if c.startswith("kubectl delete") and "-f deploy/rbac/" in c]
    assert manifest_deletes, "the cleanup must still show the manifest delete"
    for command in manifest_deletes:
        assert " -R " in f" {command} " or "--recursive" in command, command

    extensions = {}
    for path in sorted((REPO_ROOT / "deploy" / "rbac" / "extensions").glob("*/*.yaml")):
        document = yaml.safe_load(path.read_text(encoding="utf-8"))
        extensions.setdefault(document["kind"], set()).add(document["metadata"]["name"])
    assert set(extensions) == {"ClusterRole", "ClusterRoleBinding"}
    for kind, names in extensions.items():
        resource = kind.lower()
        explicit = [c for c in commands if c.startswith(f"kubectl delete {resource} ") and names & set(c.split())]
        assert explicit, f"no explicit {resource} delete of the extensions in the cleanup"
        assert all("--ignore-not-found" in c for c in explicit)
        deleted = {word for c in explicit for word in c.split()}
        assert names <= deleted, f"{kind} left behind: {sorted(names - deleted)}"

    operator = "--as=system:serviceaccount:acm-switchover:acm-switchover-operator"
    assert f"oc auth can-i get secrets -A {operator}" in commands
    assert f"oc auth can-i delete managedclusters {operator}" in commands
    assert "answer `no`" in cleanup


def test_rbac_token_duration_docs_use_24h_default():
    """Operator-facing RBAC docs must match the generated kubeconfig token default."""
    docs = {
        "docs/deployment/rbac-deployment.md": _read("docs/deployment/rbac-deployment.md"),
        "scripts/README.md": _read("scripts/README.md"),
        "ansible_collections/tomazb/acm_switchover/docs/variable-reference.md": _read(
            "ansible_collections/tomazb/acm_switchover/docs/variable-reference.md"
        ),
    }

    for path, content in docs.items():
        assert "`24h`" in content or "24 hours" in content, f"{path} must document the 24h token default"

    for stale in ("Default 48-hour token", "`48h` | Token validity duration", "| `token_duration` | str | `48h`"):
        assert stale not in "\n".join(docs.values())


def test_helm_validator_custom_rules_document_read_only_guardrail():
    """Helm docs must describe validator custom rules as read-only, not unrestricted RBAC extension points."""
    content = _read("deploy/helm/acm-switchover-rbac/README.md")

    assert "`rbac.customValidatorRules`" in content
    assert "read-only" in content.lower()
    assert "`get`, `list`, and `watch`" in content
    assert "mutating verbs" in content.lower()


def test_collection_rbac_bootstrap_example_uses_absolute_kubeconfig_path():
    """JSON extra-vars do not shell-expand '~', so the recommended copy/paste example must avoid it."""
    content = _read("docs/deployment/rbac-deployment.md")
    collection_example = content.split("ansible-playbook ansible_collections", 1)[1].split("```", 1)[0]

    assert "~/.kube/admin.yaml" not in collection_example
    assert '"/home/admin/.kube/admin.yaml"' in collection_example


def test_collection_readme_points_to_current_support():
    content = _read("ansible_collections/tomazb/acm_switchover/README.md")

    assert "Foundation Ansible Collection" not in content
    assert "(docs/compatibility.md)" in content


def test_project_docs_do_not_link_missing_ansible_design_spec():
    """Docs must not link the removed 2026-04-10 Ansible rewrite spec."""
    stale_spec = "2026-04-10-ansible-collection-rewrite-design.md"

    docs_paths = sorted(path for path in (REPO_ROOT / "docs").rglob("*.md") if path.is_file())
    for doc_path in docs_paths:
        content = doc_path.read_text(encoding="utf-8")
        assert stale_spec not in content

    for path in ("docs/project/summary.md", "docs/project/prd.md"):
        content = _read(path)
        assert "../ansible-collection/" in content


def test_report_artifact_docs_do_not_claim_identical_top_level_fields():
    """Report docs must describe aligned contracts without promising field-for-field identity."""
    artifact_schema = _read("ansible_collections/tomazb/acm_switchover/docs/artifact-schema.md")
    validation_rules = _read("docs/reference/validation-rules.md")
    architecture = _read("docs/development/architecture.md")

    forbidden = "same top-level status fields"
    assert forbidden not in artifact_schema
    assert "not identical across all report types" in artifact_schema
    assert "field parity with collection JSON artifacts" not in validation_rules
    assert "same core fields" not in architecture


def test_changelog_unreleased_keeps_standard_groups():
    """The active changelog section should keep all standard project groups present."""
    content = _read("CHANGELOG.md")
    unreleased = content.split("## [Unreleased]", 1)[1].split("\n## [", 1)[0]

    for heading in ("### Added", "### Changed", "### Fixed", "### Removed"):
        assert heading in unreleased


def _agents_headings() -> list:
    return re.findall(r"^## (.+)$", _read("AGENTS.md"), re.MULTILINE)


def _agents_section(heading_pattern: str) -> str:
    """Return the body of the AGENTS.md `##` section whose heading matches.

    Sections are located by regex rather than by an exact heading literal so that policy
    semantics, not one historical phrasing, are what these guardrails pin. Exactly one
    section may match: a decoy section that satisfies a guardrail while a later duplicate
    contradicts it is the failure mode this rejects.
    """
    content = _read("AGENTS.md")
    sections = re.split(r"^## ", content, flags=re.MULTILINE)[1:]
    matches = [s for s in sections if re.search(heading_pattern, s.splitlines()[0], re.IGNORECASE)]

    assert matches, f"AGENTS.md has no `##` section matching {heading_pattern!r}"
    assert len(matches) == 1, f"AGENTS.md has {len(matches)} sections matching {heading_pattern!r}; expected one"
    return matches[0]


_LIST_ITEM = re.compile(r"^\s*(?:[-*]\s+|\d+\.\s+|\|\s*)")


def _statements(section: str) -> list:
    """Flattened list items and table rows — the units policy rules are written in.

    Anchoring an assertion to the start of a statement is what distinguishes a stated rule
    from the same words appearing anywhere in the section, including inside a sentence that
    negates them.
    """
    items: list = []
    current = None

    for line in section.splitlines():
        if _LIST_ITEM.match(line):
            if current is not None:
                items.append(_flatten(current).strip())
            current = _LIST_ITEM.sub("", line, count=1)
        elif current is not None and line.startswith((" ", "\t")) and line.strip():
            current += " " + line.strip()
        elif current is not None:
            items.append(_flatten(current).strip())
            current = None

    if current is not None:
        items.append(_flatten(current).strip())
    return items


def _assert_rules(section: str, label: str, *patterns: str) -> None:
    """Each pattern must match the start of a statement, i.e. be stated as its own rule."""
    statements = _statements(section)
    for pattern in patterns:
        assert any(
            re.search(pattern, statement, re.IGNORECASE) for statement in statements
        ), f"{label} should state, as its own rule: {pattern}"


def _flatten(text: str) -> str:
    """Collapse whitespace so policy guardrails do not depend on where lines wrap."""
    return re.sub(r"\s+", " ", text)


def _assert_states(section: str, label: str, *patterns: str) -> None:
    flattened = _flatten(section)
    for pattern in patterns:
        assert re.search(pattern, flattened, re.IGNORECASE), f"{label} should state: {pattern}"


def _enforced_version_surfaces() -> tuple:
    """Version surfaces the collection metadata guardrail actually enforces.

    Read from that test's source rather than restated here, so this guardrail cannot drift
    away from the check it is describing. The file is read as text, not imported: root
    `tests/` jobs do not install `ansible-core`.
    """
    source = _read("ansible_collections/tomazb/acm_switchover/tests/unit/test_collection_metadata.py")
    enforcing = "test_all_release_version_surfaces_match_repo_release_version"

    functions = [
        node for node in ast.walk(ast.parse(source)) if isinstance(node, ast.FunctionDef) and node.name == enforcing
    ]
    assert len(functions) == 1, f"Expected exactly one {enforcing}"

    mappings = [node for node in ast.walk(functions[0]) if isinstance(node, ast.Dict)]
    assert len(mappings) == 1, f"Expected exactly one version-surface mapping in {enforcing}"

    surfaces = []
    for key in mappings[0].keys:
        # Fail loudly rather than silently dropping a surface declared via a constant or an
        # f-string: a missed surface is exactly the drift this guardrail exists to catch.
        assert isinstance(key, ast.Constant) and isinstance(
            key.value, str
        ), f"{enforcing} declares a version surface this guardrail cannot read: {ast.dump(key)}"
        surfaces.append(key.value)

    assert len(surfaces) >= 8, "Expected the enforcing test to declare the full version-surface set"
    return tuple(surfaces)


def test_agents_release_governance_separates_development_from_release_work():
    """Version policy must not turn every development PR into a release."""
    policy = _agents_section(r"(version|release).*(governance|management)")

    _assert_states(
        policy,
        "Ordinary development policy",
        r"ordinary development",
        r"may modify code, tests, documentation, and tooling",
        r"\[Unreleased\]",
        r"not change released version identifiers or create release tags",
        r"next explicit release version from accumulated changes",
        r"not require every individual development PR to bump a version",
    )
    _assert_states(
        policy,
        "Explicit release policy",
        r"explicit release",
        r"Python and Bash released versions must match",
        r"changelog release heading",
        r"changelog comparison links",
        # The tag goes on the release commit that `main` was fast-forwarded to (#546).
        r"exact release commit.{0,240}?tag for that same commit",
        r"partial metadata bump",
        r"incomplete release",
    )

    # A governance or process correction is not a release. The durable rule is what matters;
    # naming the issue that once prompted it is not a policy requirement.
    _assert_states(
        policy,
        "Non-release correction policy",
        r"(governance|process|documentation)[^.]{0,80}correction is not a release",
    )
    assert "#165" not in policy, "Release policy must state the durable rule, not cite a historical issue"

    contradictory = "When making changes to either Python or Bash code, update BOTH version files"
    assert contradictory not in policy


def test_agents_release_governance_names_every_enforced_version_surface():
    """A release bump that misses an enforced surface leaves the suite red; policy must list them all."""
    policy = _agents_section(r"(version|release).*(governance|management)")

    for surface in _enforced_version_surfaces():
        assert surface in policy, f"Release governance omits enforced version surface {surface}"

    _assert_states(
        policy,
        "Collection version lifecycle",
        r"galaxy\.yml",
        r"no independent\s+release lifecycle|follows the repository release version",
    )


def test_agents_defines_a_mandatory_start_gate():
    """Agents must have a deterministic, fail-closed way to start work."""
    gate = _agents_section(r"start gate")

    # Each step must be stated as an instruction, not merely mentioned. Vocabulary that
    # appears only inside a sentence relaxing the gate must not satisfy these.
    _assert_rules(
        gate,
        "Start gate",
        r"^fetch current .{0,4}origin/ansible",
        r"^confirm repository identity",
        r"^read the current .{0,4}AGENTS\.md",
        r"^read the governing issue",
        r"^when the work will mutate",
        r"^record, before the first edit",
    )
    _assert_states(gate, "Start gate", r"isolated .{0,40}/worktrees/", r"base SHA", r"head SHA", r"merge base")
    _assert_states(gate, "Start gate hard-fail rule", r"hard-fail", r"stop and return to the operator")
    _assert_rules(
        gate,
        "Start gate hard-fail conditions",
        r"^authorization .{0,30}missing",
        r"^the scope is ambiguous",
        r"^the base is stale",
        r"^an independent-validation checkout is dirty",
        r"^mandatory evidence is unavailable",
    )


def test_agents_defines_an_ordered_authority_hierarchy():
    """Conflicts between sources must resolve deterministically, not by preference."""
    hierarchy = _flatten(_agents_section(r"authority hierarchy"))

    tiers = (
        r"`AGENTS\.md`",
        r"governing issue",
        r"domain authority",
        r"current source, tests",
        r"hypothes[ei]s",
    )
    positions = []
    for tier in tiers:
        match = re.search(tier, hierarchy, re.IGNORECASE)
        assert match, f"Authority hierarchy is missing tier: {tier}"
        positions.append(match.start())

    assert positions == sorted(positions), "Authority tiers must appear in precedence order"

    _assert_states(
        hierarchy,
        "Conflict handling",
        r"stop",
        r"surface",
        r"not silently",
    )


def test_agents_protected_file_policy_scopes_hook_enforcement_honestly():
    """The hook is defense-in-depth; the policy is the control."""
    content = _read("AGENTS.md")
    assert "\n## Protected Critical Files\n" in content, "`.claude/settings.json` cites this heading by name"

    policy = _agents_section(r"protected critical files")

    _assert_states(
        policy,
        "Protected-file policy",
        r"ACM_SWITCHOVER_RUNBOOK\.md",
        r"\*\.skill\.md",
        r"explicit operator approval",
        r"diff",
        r"sync",
        r"no speculative or cosmetic",
    )
    # Case-sensitive and literal: `.claude/skills/**/*.skill.md` does not match a file named
    # `SKILL.md`, which left the release, refactor-simplify, and mutation-testing skills
    # outside the protected set. Pin both the recursive scope and the uppercase form so that
    # gap cannot reopen.
    assert ".claude/skills/**" in policy, "Protected-file policy must cover the whole .claude/skills tree"
    assert "SKILL.md" in policy, "Protected-file policy must name the uppercase SKILL.md definitions"

    _assert_states(
        policy,
        "Hook enforcement scope",
        r"defense-in-depth",
        r"not universal enforcement",
        r"regardless of tool",
    )
    _assert_states(
        policy,
        "Independent protected-file verification",
        r"builder.{0,80}validator.{0,80}resolver",
    )


def test_agents_verification_matrix_covers_every_changed_surface():
    """Generic full-suite wording is replaced by a matrix keyed to the change."""
    matrix = _flatten(_agents_section(r"verification matrix"))

    for surface in (
        r"documentation",
        r"Python CLI",
        r"Ansible Collection",
        r"parity",
        r"RBAC",
        r"release-validation",
        r"lab-controller",
        r"release / version|release and version|version work",
    ):
        assert re.search(surface, matrix, re.IGNORECASE), f"Verification matrix omits surface: {surface}"

    _assert_states(
        matrix,
        "Verification rules",
        r"targeted tests first",
        r"every gate the actual edit invalidates",
        r"before terminal validation",
        r"not rerun unrelated full suites",
        r"exact-head CI",
    )
    _assert_states(
        matrix,
        "Collection gate surfaces",
        r"integration",
        r"scenario",
        r"syntax",
        r"build",
    )


def test_agents_defines_governed_finding_disposition():
    """Findings are dispositioned against the governing gate, and deferrals are tracked."""
    review = _agents_section(r"review priorities")

    # Each disposition must head its own row of the classification table.
    _assert_rules(
        review,
        "Finding disposition model",
        r"^\*\*blocking, in scope\*\*",
        r"^\*\*valid, deferred\*\*",
        r"^\*\*non-blocking observation\*\*",
        r"^\*\*invalid",
    )
    _assert_states(
        review,
        "Deferral tracking rule",
        r"deferral is complete only when it is filed",
        r"reply alone is not durable tracking",
    )


def test_agents_does_not_restate_status_owned_by_another_authority():
    """Volatile status and stale implementation snapshots must not live in policy."""
    content = _read("AGENTS.md")

    forbidden = {
        "Phase 9B remains blocked": "phase status is owned by the GitHub issues",
        "monolithic orchestrator": "the Python CLI is a layered entrypoint",
        "Each phase handler checks": "phase eligibility is owned by the workflow layer",
        "lab-phase9-readiness-checklist": "lab readiness lives in the Phase 9 checklist and GitHub issues",
    }
    for literal, reason in forbidden.items():
        assert literal not in content, f"AGENTS.md still states {literal!r}; {reason}"

    for absent_gate in ("molecule", "ansible-lint", "ansible-test"):
        assert absent_gate not in content, f"AGENTS.md claims a {absent_gate} gate that this repository does not run"


def test_agents_sections_are_unique_and_ordered():
    """Policy is navigable only when each concern has exactly one home, in a stable order."""
    headings = _agents_headings()

    duplicates = [h for h in headings if headings.count(h) > 1]
    assert not duplicates, f"AGENTS.md has duplicate `##` headings: {sorted(set(duplicates))}"

    required_order = (
        r"repository identity",
        r"start gate",
        r"authority hierarchy",
        r"invariants",
        r"protected critical files",
        r"parity contract",
        r"rbac",
        r"builder",
        r"terminal validation and review convergence",
        r"verification matrix",
        r"review priorities",
        r"version governance",
        r"lab-controller",
        r"evidence rules",
        r"authoritative document index",
    )

    positions = []
    for pattern in required_order:
        matched = [i for i, h in enumerate(headings) if re.search(pattern, h, re.IGNORECASE)]
        assert len(matched) == 1, f"Expected exactly one AGENTS.md section matching {pattern!r}, found {len(matched)}"
        positions.append(matched[0])

    assert positions == sorted(positions), "AGENTS.md sections must follow the documented policy order"


def test_agents_policy_is_not_relaxed_by_escape_hatches():
    """A rule plus a sentence retracting it is not policy. Reject the known retraction shapes.

    This is a blocklist and cannot be exhaustive: no text guardrail can prove that arbitrary
    prose does not negate a rule somewhere else in the document. It raises the cost of an
    accidental relaxation; review and the authority hierarchy remain the real control.
    """
    content = _flatten(_read("AGENTS.md")).lower()

    for retraction in (
        "may proceed without authorization",
        "do not classify findings",
        "historical vocabulary only",
        "is obsolete",
        "may be skipped",
        "no longer applies",
        "for reference only",
        "is discretionary",
        "at your discretion",
        "continue after any failure",
        "continue working anyway",
    ):
        assert retraction not in content, f"AGENTS.md contains a policy retraction: {retraction!r}"


def test_agents_hard_fail_conditions_are_not_softened():
    """A hard-fail condition that also permits continuing is not a hard fail."""
    gate = _agents_section(r"start gate")

    conditions = (
        r"^authorization .{0,30}missing",
        r"^the scope is ambiguous",
        r"^the base is stale",
        r"^an independent-validation checkout is dirty",
        r"^mandatory evidence is unavailable",
    )
    softeners = ("continue", "proceed", "anyway", "assume", "ignore", "skip", "discretion", "optional")

    matched = 0
    for statement in _statements(gate):
        if not any(re.search(condition, statement, re.IGNORECASE) for condition in conditions):
            continue
        matched += 1
        for softener in softeners:
            assert softener not in statement.lower(), f"Hard-fail condition is softened by {softener!r}: {statement}"

    assert matched == len(conditions), f"Expected {len(conditions)} hard-fail conditions, matched {matched}"


def test_agents_document_links_resolve():
    """Delegation only works when every named authority actually exists."""
    content = _read("AGENTS.md")

    for target in re.findall(r"\]\(([^)]+)\)", content):
        if target.startswith(("#", "http://", "https://", "mailto:")):
            continue
        path = target.split("#", 1)[0]
        assert (REPO_ROOT / path).exists(), f"AGENTS.md links to missing path: {path}"


def test_agents_internal_anchors_resolve():
    """Cross-references inside the policy must not rot when sections move."""
    content = _read("AGENTS.md")

    slugs = set()
    for heading in re.findall(r"^#{2,3} (.+)$", content, re.MULTILINE):
        slug = re.sub(r"[^a-z0-9\s-]", "", heading.lower())
        slugs.add(re.sub(r"\s+", "-", slug.strip()))

    for target in re.findall(r"\]\(#([^)]+)\)", content):
        assert target in slugs, f"AGENTS.md has a dangling internal anchor: #{target}"

    assert "terminal-validation-and-review-convergence" in slugs, "Other documents anchor to this section"


def test_lab_role_controller_agent_instructions_document_non_live_authority_boundary():
    """Phase 7B Agent guidance must preserve the controller-owned non-live boundary."""
    content = _read("docs/development/lab-role-controller-agent-instructions.md")

    required = (
        "The Python lab role controller owns truth",
        "The Agent owns only orchestration convenience and explanation",
        "This is not live ACM certification",
        "does not execute `oc`, `kubectl`, `ansible-playbook`",
        "Use the Phase 7A CLI as the only supported command boundary",
        "must not invent ad hoc live cluster commands",
        "must not override controller final decisions",
        "live_certification_evidence=false",
        "Dry-run materialization is not execution evidence",
        "Local harness evidence is not live ACM certification evidence",
        "`safe_to_continue` is non-live controller metadata",
    )

    for token in required:
        assert token in content


def test_lab_role_controller_agent_instructions_cover_decisions_and_artifact_fields():
    """Agent guidance must explain controller decision handling and required artifact reads."""
    content = _read("docs/development/lab-role-controller-agent-instructions.md")

    for decision in ("PASS", "NO_GO", "RECOVERY_REQUIRED", "INFRA_RETRYABLE", "BLOCKED"):
        assert decision in content

    for field in (
        "final_decision",
        "safe_to_continue",
        "retry_allowed",
        "manual_recovery_required",
        "first_blocking_segment",
        "first_blocking_scenario",
        "first_blocking_reason",
        "recovery_category",
        "operator_action_hint",
        "final_state_proven",
        "segment_decisions",
        "role_transition_graph",
        "summary_counts",
        "runtime_parity",
        "redaction_status",
        "real_execution_evidence",
        "live_certification_evidence",
        "materialized_release_framework",
        "execution_harness_summary",
    ):
        assert field in content


def test_lab_role_controller_agent_instruction_examples_are_supported_and_safe():
    """Documented runnable examples should stay on the supported non-live CLI surface."""
    content = _read("docs/development/lab-role-controller-agent-instructions.md")
    command_lines = [
        line.strip()
        for line in content.splitlines()
        if line.strip().startswith("python scripts/release/run_lab_role_controller.py")
    ]

    assert command_lines
    assert any("--mode fake" in line and "--artifact-dir" in line for line in command_lines)
    assert any("--mode release-framework-dry-run" in line and "--output-format json" in line for line in command_lines)
    assert any("--mode fake" in line and "--no-write" in line for line in command_lines)
    assert any("--mode fake" in line and "--strict" in line for line in command_lines)
    assert any("--mode release-framework-local" in line and "--allow-local-execution" in line for line in command_lines)

    runnable_examples = [
        line for line in command_lines if "--mode live" not in line and "--mode release-framework-live" not in line
    ]
    for line in runnable_examples:
        assert "--plan ping-pong" in line
        assert ".release" not in line
        assert "--kubeconfig" not in line
        assert "https://" not in line
        assert "token=" not in line.lower()
        assert "bearer " not in line.lower()
        if "--mode release-framework-local" in line:
            assert "--allow-local-execution" in line


def test_lab_role_controller_agent_instructions_require_human_retry_for_no_go():
    """NO_GO handling should not imply automatic reruns from Agent intuition."""
    content = _read("docs/development/lab-role-controller-agent-instructions.md")

    assert "NO_GO" in content
    assert "retry_allowed=true" in content
    assert "human explicitly requests a new non-live run" in content


def test_lab_role_controller_live_readiness_design_preserves_non_live_boundary():
    """Phase 8A design must not imply live execution is currently enabled."""
    content = _read("docs/development/lab-role-controller-live-readiness-design.md")

    required = (
        "This is a proposed live-readiness design",
        "It does not enable live execution",
        "It does not approve live ACM certification",
        "Phase 7C remains non-live",
        "Any future live execution must be implemented in a later phase and pass independent audit",
        "`live_certification_evidence=true`",
        "unsupported through the",
        "lab role controller",
        "Phase 8A does not implement any of these checks",
        "Recommendation: READY_FOR_PHASE_8B_GUARDRAILS",
    )

    for token in required:
        assert token in content


def test_lab_role_controller_live_readiness_design_documents_safety_boundaries():
    """The live-readiness design should lock down recovery, Agent, and first-live boundaries."""
    content = _read("docs/development/lab-role-controller-live-readiness-design.md")

    required = (
        "No automatic live recovery",
        "Agent cannot override controller decisions",
        "Agent cannot invent live commands",
        "Agent must stop on `NO_GO`, `RECOVERY_REQUIRED`, or `BLOCKED`",
        "read-only live discovery plus preflight-only evidence",
        "Passive switchover",
        "no mutation",
        "Human approval is required before any live action",
        "L10: final mutation confirmation",
        "Controller owns truth and safety",
        "Agent owns only orchestration convenience and explanation",
        "Runtime-only lab config reference supplied outside Git",
        "Real kubeconfig paths must not appear in artifact-facing summaries",
        "Raw API URLs must be fingerprinted or redacted",
        "Private cluster identifiers must be redacted",
        "Shell/arbitrary subprocess",
    )

    for token in required:
        assert token in content

    assert "live_certification_evidence=true" in content
    assert "unsupported through the\nlab role controller" in content


def test_lab_role_controller_live_readiness_design_has_required_matrices():
    """Command and scenario policy tables should stay present in the Phase 8A design."""
    content = _read("docs/development/lab-role-controller-live-readiness-design.md")

    assert "## Allowed / Forbidden Command Matrix" in content
    assert "## Scenario Live Eligibility Matrix" in content

    for command_family in (
        "Read-only `oc`/`kubectl` discovery",
        "Mutating `oc`/`kubectl` actions",
        "`ansible-playbook` execution",
        "Shell/arbitrary subprocess",
        "Agent-invented commands",
    ):
        assert command_family in content

    for scenario_id in (
        "`preflight`",
        "`static-gates`",
        "`lab-readiness`",
        "`baseline-check`",
        "`runtime-parity`",
        "`final-baseline-check`",
        "`bash-discovery`",
        "`bash-postflight`",
        "`rbac-bootstrap`",
        "`rbac-bootstrap-live`",
        "`python-passive-switchover`",
        "`ansible-passive-switchover`",
        "`python-restore-only`",
        "`ansible-restore-only`",
        "`argocd-managed-switchover`",
        "`checkpoint-resume`",
        "`failure-injection`",
        "`full-restore`",
        "`decommission`",
        "`soak`",
    ):
        assert scenario_id in content


def test_lab_role_controller_live_readiness_scenarios_match_catalog():
    """The Phase 8A live eligibility matrix should use current catalog scenario IDs."""
    content = _read("docs/development/lab-role-controller-live-readiness-design.md")
    marker = "| `static-gates` |"
    assert marker in content
    table = content.split(marker, 1)[1].split("\n\nAll requested scenario names exist", 1)[0]
    documented_ids = {"static-gates"}
    for line in table.splitlines():
        stripped = line.strip()
        if not stripped.startswith("| `"):
            continue
        documented_ids.add(stripped.split("`", 2)[1])

    assert documented_ids == set(SCENARIOS_BY_ID)


def test_lab_role_controller_live_readiness_design_avoids_sensitive_examples():
    """The Phase 8A design must not carry real credential, API, or private lab examples."""
    content = _read("docs/development/lab-role-controller-live-readiness-design.md")
    _assert_no_real_live_config_literals("docs/development/lab-role-controller-live-readiness-design.md", content)


def test_lab_role_controller_live_readiness_design_references_phase8b_schema_design():
    """Phase 8A/8B docs should point future implementers to the external config schema design."""
    content = _read("docs/development/lab-role-controller-live-readiness-design.md")

    assert LAB_CONTROLLER_SCHEMA_DOC in content
    assert "READY_FOR_PHASE_8C_EXTERNAL_LIVE_CONFIG_MODEL" in content


def test_lab_role_controller_live_readiness_design_records_phase8k_phase8l_sequence():
    """The live-readiness roadmap should keep Phase 8K design-only and Phase 8L rehearsal-only."""
    content = _read("docs/development/lab-role-controller-live-readiness-design.md")

    for token in (
        "Phase 8K: read-only live preflight pilot design, no pilot execution",
        "Phase 8L: read-only live preflight pilot dry-run or fake-backed rehearsal",
        "Later audited phase: read-only live pilot audit and closeout after separately approved live contact",
        "before any live mutation path exists",
    ):
        assert token in content

    for stale in (
        "Phase 8K: read-only live preflight artifact pilot",
        "Phase 8L: read-only live pilot audit and closeout",
    ):
        assert stale not in content


def test_lab_role_controller_live_lab_config_schema_design_is_non_live():
    """Phase 8B schema design must exist without enabling live config loading or execution."""
    content = _read(LAB_CONTROLLER_SCHEMA_DOC)

    required = (
        "design-only",
        "does not introduce live config loading",
        "does not provide a real config",
        "does not execute anything live",
        "live config files must remain outside Git",
        "examples are sanitized and fake",
        "runtime-only fields must not appear in artifacts",
        "future implementation must validate redaction before artifact creation",
        "production JSON schema finalization remains unsupported",
    )

    for token in required:
        assert token in content


def test_lab_role_controller_live_lab_config_schema_sections_and_sensitivity():
    """The conceptual schema should separate runtime-only inputs from artifact-safe metadata."""
    content = _read(LAB_CONTROLLER_SCHEMA_DOC)

    for section in (
        "schema_version",
        "lab_id",
        "plan_id",
        "physical_hubs",
        "managed_clusters",
        "approval",
        "credentials",
        "identity_expectations",
        "role_discovery",
        "rbac_prerequisites",
        "scenario_allowlist",
        "artifact_policy",
        "redaction_policy",
        "execution_policy",
    ):
        assert section in content

    for runtime_only_field in (
        "context_ref",
        "kubeconfig_ref",
        "credentials.runtime_only",
        "persist_to_artifacts: false",
        "inherit_environment: false",
        "allowed_env_vars",
        "forbidden_env_patterns",
    ):
        assert runtime_only_field in content

    for artifact_safe_field in (
        "expected_identity_fingerprint",
        "expected_api_fingerprint",
        "cluster_identity_fingerprints",
        "approval_timestamp",
        "approver_reference",
        "redaction_policy",
    ):
        assert artifact_safe_field in content

    for conceptual_field in (
        "mismatch_policy",
        "ambiguity_policy",
        "read_only_checks_required",
        "mutation_checks_required",
        "allowlist_version",
        "reject_raw_api_urls",
        "fingerprint_identity_values",
        "forbidden committed values",
    ):
        assert conceptual_field in content


def test_lab_role_controller_live_lab_config_schema_documents_safe_defaults():
    """Future live execution policy defaults must remain fail-closed in the schema design."""
    content = _read(LAB_CONTROLLER_SCHEMA_DOC)

    for token in (
        "live_execution_enabled: false",
        "read_only_discovery_enabled: false",
        "mutation_enabled: false",
        "automatic_recovery_enabled: false",
        "live_certification_evidence_enabled: false",
        "artifact_dir must be caller-provided",
        "no default `.release` output",
        "no committed live artifacts",
        "stdout/stderr sanitization required",
    ):
        assert token in content


def test_lab_role_controller_live_lab_config_schema_documents_l0_l10_gates():
    """The future gate model must represent L0-L10 as design-only concepts."""
    content = _read(LAB_CONTROLLER_SCHEMA_DOC)

    assert "Gate ID" in content
    assert "Purpose" in content
    assert "Input evidence" in content
    assert "Artifact evidence" in content
    assert "Failure decision" in content
    assert "Retry/recovery stance" in content
    assert "Current Phase 8B status" in content

    expected_gates = {
        "L0: explicit live mode selected",
        "L1: clean working tree and expected branch/commit verified",
        "L2: external live lab config provided from outside Git",
        "L3: runtime-only kubeconfig/credential references validated",
        "L4: physical hub identity proof passes",
        "L5: logical role discovery proof passes",
        "L6: managed cluster set exactly matches expectation",
        "L7: RBAC/live prerequisites pass",
        "L8: scenario live allowlist permits scenario",
        "L9: dry-run/materialized invocation reviewed",
        "L10: final human confirmation before mutation",
    }
    for gate in expected_gates:
        assert gate in content

    assert content.count("design-only / not executable") >= len(expected_gates)


def test_lab_role_controller_live_lab_config_schema_scenario_policy_matches_catalog():
    """Phase 8B scenario policy should use actual catalog IDs and keep first live scope read-only."""
    content = _read(LAB_CONTROLLER_SCHEMA_DOC)

    for scenario_id in SCENARIOS_BY_ID:
        assert f"`{scenario_id}`" in content

    assert "first future live scenario remains read-only/preflight-only" in content
    assert "passive switchover is not the first live scenario" in content
    assert "restore, decommission, failure injection, and mutating scenarios are later-phase only" in content
    assert "decommission is disposable-lab-only unless separately designed" in content
    assert "arbitrary shell commands are forbidden" in content
    assert "Agent-invented live commands are forbidden" in content


def test_lab_role_controller_live_lab_config_schema_uses_sanitized_placeholders_only():
    """The schema design example must avoid real kubeconfig, API, credential, or private ID values."""
    content = _read(LAB_CONTROLLER_SCHEMA_DOC)

    for placeholder in (
        "<runtime-only-kubeconfig-ref>",
        "<runtime-only-context-ref>",
        "<redacted-api-fingerprint>",
        "<operator-provided-approval-ref>",
        "<caller-provided-artifact-dir>",
    ):
        assert placeholder in content

    for example_section in (
        "identity_expectations:",
        "role_discovery:",
        "rbac_prerequisites:",
        "scenario_allowlist:",
        "redaction_policy:",
    ):
        assert example_section in content

    _assert_no_real_live_config_literals(LAB_CONTROLLER_SCHEMA_DOC, content)


def test_lab_role_controller_live_lab_config_schema_documents_phase8c_model_boundary():
    """Phase 8C model docs must not imply config loading or live execution exists."""
    content = _read(LAB_CONTROLLER_SCHEMA_DOC)

    required = (
        "Phase 8C adds a pure typed Python model only",
        "no live config loading exists",
        "no YAML or JSON file loading of real config exists",
        "no live execution exists",
        "examples remain sanitized and fake",
        "Recommendation: READY_FOR_PHASE_8D_READ_ONLY_DISCOVERY_DESIGN",
    )

    for token in required:
        assert token in content


def test_lab_role_controller_read_only_discovery_design_is_non_live():
    """Phase 8D discovery design must not imply discovery is implemented."""
    content = _read(LAB_CONTROLLER_READ_ONLY_DISCOVERY_DOC)

    required = (
        "This is a proposed design",
        "It does not implement read-only discovery",
        "It does not contact live clusters",
        "It does not read kubeconfigs",
        "It does not\nenable live ACM certification",
        "It does not enable mutation",
        "It does not enable automatic recovery",
        "The current lab role\ncontroller implementation remains non-live",
        "Phase 8D does not load real config files",
        "Recommendation: READY_FOR_PHASE_8G_READ_ONLY_BACKEND_INTERFACE_SKELETON",
    )

    for token in required:
        assert token in content


def test_lab_role_controller_read_only_discovery_design_documents_required_contracts():
    """The Phase 8D design should define gates, inputs, interfaces, artifacts, and failure decisions."""
    content = _read(LAB_CONTROLLER_READ_ONLY_DISCOVERY_DOC)

    for section in (
        "## Definition of Read-Only Discovery",
        "## Required Live Gates Before Discovery",
        "## Runtime-Only Input Contract",
        "## Discovery Backend Interface Design",
        "## Physical Hub Identity Evidence",
        "## Logical Role Discovery Evidence",
        "## Managed Cluster Set Verification",
        "## Read-Only Query / Command Policy",
        "## Discovery Artifact Design",
        "## Redaction Policy For Discovery",
        "## Failure Decision Model",
        "## Test / Guardrail Requirements For Future Implementation",
    ):
        assert section in content

    for conceptual_type in (
        "ReadOnlyDiscoveryBackend",
        "ReadOnlyDiscoveryRequest",
        "ReadOnlyDiscoveryResult",
        "HubDiscoveryEvidence",
        "PhysicalIdentityEvidence",
        "LogicalRoleEvidence",
        "ManagedClusterSetEvidence",
        "ReadOnlyResourceQueryPlan",
        "DiscoveryRedactionReport",
        "DiscoveryDecision",
    ):
        assert conceptual_type in content

    for field in (
        "discovery_mode: read_only",
        "runtime_inputs_redacted: true",
        "live_certification_evidence",
        "physical_identity_evidence",
        "logical_role_evidence",
        "managed_cluster_set_evidence",
        "command_query_summary",
    ):
        assert field in content


def test_lab_role_controller_read_only_discovery_design_documents_gates_and_forbidden_commands():
    """The read-only discovery design must document live gates and keep mutation forbidden."""
    content = _read(LAB_CONTROLLER_READ_ONLY_DISCOVERY_DOC)

    for gate in (
        "L0: explicit live mode selected",
        "L1: clean working tree and expected branch/commit verified",
        "L2: external live lab config provided from outside Git",
        "L3: runtime-only kubeconfig and credential references validated",
        "L4: physical hub identity proof gate initialized",
        "L5: logical role discovery gate initialized",
        "L6: managed cluster set expectation available",
        "L7: RBAC/read prerequisites available",
        "L8: scenario allowlist permits read-only discovery/preflight",
        "L9: materialized read-only invocation reviewed",
        "L10: final confirmation before mutation",
    ):
        assert gate in content

    for token in (
        "L10 is not required for\nread-only discovery",
        "Arbitrary shell commands",
        "Mutation-capable commands",
        "Agent-invented commands",
        "Forbidden in read-only discovery",
        "Any mutation moves out of Phase 8D scope",
    ):
        assert token in content


def test_lab_role_controller_read_only_discovery_scenarios_match_catalog():
    """The Phase 8D scenario policy should use current catalog IDs."""
    content = _read(LAB_CONTROLLER_READ_ONLY_DISCOVERY_DOC)

    for scenario_id in SCENARIOS_BY_ID:
        assert f"`{scenario_id}`" in content

    for initially_allowed in ("lab-readiness", "baseline-check", "preflight", "final-baseline-check"):
        assert f"`{initially_allowed}`" in content


def test_lab_role_controller_read_only_discovery_design_documents_phase8e_guardrail_status():
    """Phase 8E status must stay guardrail-only and non-live, with no backend implementation claim."""
    content = _read(LAB_CONTROLLER_READ_ONLY_DISCOVERY_DOC)

    required = (
        "## Phase 8E Status",
        "Phase 8E adds guardrail code and no backend implementation",
        "tests/release/lab_controller/read_only_discovery.py",
        "tests/release/test_lab_controller_phase8e_read_only_discovery_guardrails.py",
        "Phase 8E remains non-live",
        "does not implement read-only discovery",
        "even with L10 present, Phase 8E never authorizes mutation",
        "fail-closed read-only query plan validation",
        "fail-closed read-only discovery artifact field contracts",
        "live_certification_evidence=false",
        "## Phase 8F Status",
        "lab-role-controller-read-only-backend-design.md",
        "READY_FOR_PHASE_8G_READ_ONLY_BACKEND_INTERFACE_SKELETON",
        "Live read-only discovery is still not implemented",
    )

    for token in required:
        assert token in content


def test_lab_role_controller_read_only_backend_design_is_non_live():
    """Phase 8F/8G/8H backend docs must not imply real transport or live execution exists."""
    content = _read(LAB_CONTROLLER_READ_ONLY_BACKEND_DOC)

    required = (
        "This is a proposed backend design",
        "it does not implement\na transport backend",
        "It does not contact live clusters",
        "It does not read kubeconfigs",
        "It does not load real live config files",
        "It does not\nexecute `oc`, `kubectl`, or `ansible-playbook`",
        "It does not invoke live adapters",
        "It does not enable live ACM\ncertification",
        "It does not enable mutation",
        "It does not enable automatic recovery",
        "The current implementation remains\nnon-live",
        "Transport execution is not part of Phase 8F or Phase 8G",
        "## Phase 8G Status",
        "tests/release/lab_controller/read_only_backend.py",
        "UnimplementedReadOnlyDiscoveryBackend",
        "## Phase 8H Status",
        "It adds fake transport contracts only",
        "tests/release/lab_controller/read_only_transport.py",
        "FakeReadOnlyTransport",
        "Phase 8H remains non-live",
        "not live mutation",
        "Recommendation: READY_FOR_PHASE_8I_READ_ONLY_LIVE_TRANSPORT_DESIGN_REVIEW",
    )

    for token in required:
        assert token in content


def test_lab_role_controller_read_only_backend_design_documents_contracts():
    """Phase 8F should define backend contracts while preserving fail-closed guardrail use."""
    content = _read(LAB_CONTROLLER_READ_ONLY_BACKEND_DOC)

    for section in (
        "## Backend Architecture Overview",
        "## Request Contract",
        "## Result Contract",
        "## Transport Abstraction",
        "## Query Planner Design",
        "## Evidence Collection Design",
        "## Decision Classification",
        "## Artifact Contract",
        "## Redaction Model",
        "## Integration With Existing Controller",
        "## Test Requirements For Future Backend Implementation",
        "## Future Implementation Sequence",
    ):
        assert section in content

    for component in (
        "ReadOnlyDiscoveryOrchestrator",
        "ReadOnlyDiscoveryBackend",
        "ReadOnlyQueryPlanner",
        "ReadOnlyTransport",
        "HubEvidenceCollector",
        "IdentityEvidenceCollector",
        "RoleEvidenceCollector",
        "ManagedClusterEvidenceCollector",
        "RbacReadinessCollector",
        "DiscoveryArtifactBuilder",
        "DiscoveryRedactor",
        "DiscoveryDecisionClassifier",
    ):
        assert component in content

    for field in (
        "runtime_only_hub_refs",
        "mutation_enabled=false",
        "live_certification_evidence=false",
        "runtime_inputs_redacted=true",
        "query_plan_summary",
        "transport_summary",
    ):
        assert field in content

    for guardrail in (
        "Phase 8C `ExternalLiveLabConfig`",
        "Phase 8E guardrail validation",
        "L0-L9",
        "not use L10 to authorize mutation",
        "not accept arbitrary shell strings",
        "backend rejects mutating verbs",
        "backend rejects Agent-invented commands",
        "Do not implement mutation next",
    ):
        assert guardrail in content


def test_lab_role_controller_read_only_live_transport_review_is_design_only():
    """Phase 8I review must stay design-only and must not imply live transport exists."""
    content = _read(LAB_CONTROLLER_READ_ONLY_LIVE_TRANSPORT_REVIEW_DOC)

    required = (
        "This is a design review.",
        "It does not implement live transport.",
        "It does not contact live clusters.",
        "It does not read kubeconfigs.",
        "It does not load real live config files.",
        "It does not run `oc`, `kubectl`, or `ansible-playbook`.",
        "It does not invoke live release adapters.",
        "It does not enable live ACM certification.",
        "It does not enable mutation.",
        "It does not enable automatic recovery.",
        "The current implementation remains non-live.",
        "READY_FOR_PHASE_8I_READ_ONLY_LIVE_TRANSPORT_DESIGN_REVIEW",
        "Recommendation: READY_FOR_PHASE_8J_OPT_IN_READ_ONLY_LIVE_TRANSPORT_IMPLEMENTATION",
        "is **not** live ACM certification evidence",
    )
    for token in required:
        assert token in content


def test_lab_role_controller_read_only_live_transport_review_documents_contract():
    """Phase 8I review must define transport policy, gates, decisions, and the artifact contract."""
    content = _read(LAB_CONTROLLER_READ_ONLY_LIVE_TRANSPORT_REVIEW_DOC)

    for section in (
        "## Status",
        "## Final Recommendation",
        "## Scope",
        "## Current Foundation",
        "## Transport Mechanism Decision",
        "## Live Contact Boundary",
        "## Required Gates Before Future Live Contact",
        "## Runtime Credential and Kubeconfig Boundary",
        "## Read-Only Query Surface",
        "## Query Plan Enforcement",
        "## Response Handling and Redaction",
        "## Evidence Mapping",
        "## Decision Mapping",
        "## Artifact Contract",
        "## Test Matrix For Phase 8J",
        "## Operational Safeguards",
        "## Risk Register",
        "## Phase 8J Entry Criteria",
        "## Documentation Integration",
    ):
        assert section in content

    for token in (
        "### Recommended Transport Policy",
        "structured API-client abstraction",
        "Rejected for the first read-only live implementation",
        "FakeReadOnlyTransport",
        "L0-L9 are required before read-only contact",
        "authorize read-only contact or mutation in Phase 8J",
        "mutation_enabled=false",
        "live_certification_evidence=false",
        "live_contact_attempted",
        "discovery_mode=read_only",
        "runtime_inputs_redacted=true",
    ):
        assert token in content


def test_lab_role_controller_cli_and_docs_do_not_claim_live_mode_support():
    """The CLI and Agent docs should keep live and release-framework-live unsupported."""
    help_text = lab_controller_cli._parser().format_help().lower()
    agent_doc = _read("docs/development/lab-role-controller-agent-instructions.md").lower()
    schema_doc = _read(LAB_CONTROLLER_SCHEMA_DOC).lower()

    assert "live" not in lab_controller_cli.SUPPORTED_MODES
    assert "release-framework-live" not in lab_controller_cli.SUPPORTED_MODES
    assert "live" in lab_controller_cli.LIVE_MODES
    assert "release-framework-live" in lab_controller_cli.LIVE_MODES
    assert "live modes are unsupported" in help_text
    assert "supported: fake, release-framework-dry-run, release-framework-local" in help_text
    assert "live mode is supported" not in agent_doc
    assert "live execution is supported" not in agent_doc
    assert ".release is the default" not in agent_doc
    assert ".release is the default" not in schema_doc


def test_lab_role_controller_safety_docs_avoid_real_live_config_examples():
    """Lab-controller safety docs must not introduce real-looking live config or credential examples."""
    for path in LAB_CONTROLLER_SAFETY_DOCS:
        _assert_no_real_live_config_literals(path, _read(path))


def test_lab_role_controller_backend_design_records_phase8j_status():
    """The backend design must record Phase 8J as an opt-in, non-live, gated implementation."""
    content = _read(LAB_CONTROLLER_READ_ONLY_BACKEND_DOC)

    for token in (
        "## Phase 8J Status",
        "tests/release/lab_controller/read_only_live_transport.py",
        "ReadOnlyLiveTransport",
        "disabled by default",
        "an injected client",
        "L0-L9 gate evidence",
        "mutation_attempted=false",
        "live_certification_evidence=false",
        "Tokens, passwords, secrets, and credentials are rejected outright",
        "ACM_ENABLE_LAB_CONTROLLER_LIVE_TRANSPORT_PILOT",
        "READY_FOR_PHASE_8K_READ_ONLY_LIVE_PREFLIGHT_PILOT_DESIGN",
        "Phase 8J: first opt-in read-only live transport implementation behind explicit gates (complete)",
        "Phase 8K: read-only live preflight pilot design, no pilot execution (complete)",
        "Phase 8L: read-only live preflight pilot dry-run or fake-backed rehearsal (next)",
    ):
        assert token in content


def test_lab_role_controller_backend_design_records_phase8k_status():
    """The backend design should point to the Phase 8K pilot design and keep Phase 8L narrow."""
    content = _read(LAB_CONTROLLER_READ_ONLY_BACKEND_DOC)

    for token in (
        "## Phase 8K Status",
        "lab-role-controller-read-only-live-preflight-pilot-design.md",
        "It is design/documentation only.",
        "does not run a pilot",
        "run `oc`, `kubectl`, `ansible-playbook`, release adapters, or the pytest\nrelease framework",
        "scenario/query allowlists",
        "manual recovery/retry policy",
        "READY_FOR_PHASE_8L_READ_ONLY_LIVE_PREFLIGHT_PILOT_DRY_RUN",
        "Phase 8L is not a broad live rollout",
        "Recommendation: READY_FOR_PHASE_8L_READ_ONLY_LIVE_PREFLIGHT_PILOT_DRY_RUN",
    ):
        assert token in content


def test_lab_role_controller_live_transport_review_records_phase8j_implementation():
    """The Phase 8I review must point at the opt-in Phase 8J implementation while staying design-only."""
    content = _read(LAB_CONTROLLER_READ_ONLY_LIVE_TRANSPORT_REVIEW_DOC)

    assert "## Phase 8J Implementation Status" in content
    for token in (
        "This document remains a design review.",
        "read_only_live_transport.py",
        "disabled by default",
        "never sets `live_certification_evidence` true",
        "ACM_ENABLE_LAB_CONTROLLER_LIVE_TRANSPORT_PILOT",
        "READY_FOR_PHASE_8K_READ_ONLY_LIVE_PREFLIGHT_PILOT_DESIGN",
    ):
        assert token in content
    # The review's own design-only recommendation must remain unchanged.
    assert "Recommendation: READY_FOR_PHASE_8J_OPT_IN_READ_ONLY_LIVE_TRANSPORT_IMPLEMENTATION" in content


def test_lab_role_controller_live_transport_review_records_phase8k_design():
    """The Phase 8I review should point to Phase 8K without changing its own recommendation."""
    content = _read(LAB_CONTROLLER_READ_ONLY_LIVE_TRANSPORT_REVIEW_DOC)

    for token in (
        "## Phase 8K Pilot Design Status",
        "lab-role-controller-read-only-live-preflight-pilot-design.md",
        "It is design/documentation only.",
        "does not run a pilot",
        "does not run a pilot, contact live clusters, read kubeconfigs",
        "READY_FOR_PHASE_8L_READ_ONLY_LIVE_PREFLIGHT_PILOT_DRY_RUN",
        "fake-backed or\nnon-contact rehearsal",
    ):
        assert token in content
    assert "Recommendation: READY_FOR_PHASE_8J_OPT_IN_READ_ONLY_LIVE_TRANSPORT_IMPLEMENTATION" in content


def test_lab_role_controller_phase8k_preflight_pilot_design_is_design_only():
    """Phase 8K must remain design-only and must not imply live pilot execution exists."""
    content = _read(LAB_CONTROLLER_READ_ONLY_LIVE_PREFLIGHT_PILOT_DOC)

    for token in (
        "# Lab Role Controller Read-Only Live Preflight Pilot Design",
        "This is a pilot design.",
        "It does not run a pilot.",
        "It does not contact live clusters.",
        "It does not read kubeconfigs.",
        "It does not load live config files.",
        "It does not execute the Phase 8J live transport.",
        "It does not run `oc`, `kubectl`, `ansible-playbook`, release adapters, or the pytest release framework",
        "It does not enable mutation.",
        "It does not produce live ACM certification evidence.",
        "It does not enable automatic recovery.",
        "It does not add Agent-driven live behavior.",
        "Current defaults remain non-live.",
        "READY_FOR_PHASE_8L_READ_ONLY_LIVE_PREFLIGHT_PILOT_DRY_RUN",
        "not a broad\nlive rollout",
    ):
        assert token in content


def test_lab_role_controller_phase8k_preflight_pilot_design_documents_required_contract():
    """Phase 8K should define the pilot objective, gates, evidence, decisions, and next entry criteria."""
    content = _read(LAB_CONTROLLER_READ_ONLY_LIVE_PREFLIGHT_PILOT_DOC)

    for section in (
        "## Final Recommendation",
        "## Scope",
        "## Current Foundation",
        "## Pilot Objective",
        "## Pilot Non-Goals",
        "## Pilot Environment Assumptions",
        "## Operator Prerequisites",
        "## Runtime-Only Inputs",
        "## Pilot Scenario Allowlist",
        "## Pilot Query Allowlist",
        "## Gate Sequence",
        "## Invocation Shape",
        "## Artifact Contract For Pilot",
        "## Evidence Acceptance Criteria",
        "## Decision Interpretation",
        "## Abort Criteria",
        "## Manual Recovery And Retry Policy",
        "## Operator Checklist",
        "## Pilot Runbook Boundary",
        "## Human Approval And Rollback Posture",
        "## Audit Requirements Before Any Actual Pilot May Run",
        "## Risk Register",
        "## Phase 8L Entry Criteria",
        "## Recommendation",
    ):
        assert section in content

    for token in (
        "pass L0-L9 gates",
        "construct allowlisted read-only queries",
        "distinguish live contact evidence from live certification evidence",
        "`lab-readiness`",
        "`baseline-check`",
        "`preflight`",
        "`final-baseline-check`",
        "`cluster_identity`",
        "`namespace_uid`",
        "`cluster_version`",
        "`acm_mce_mch_status`",
        "`managed_cluster_status`",
        "`backup_restore_status`",
        "`live_certification_evidence=false`",
        "`mutation_enabled=false`",
        "`mutation_attempted=false`",
        "`INFRA_RETRYABLE`",
        "retry only when decision is `INFRA_RETRYABLE`",
        "human approval required before any live contact",
        "Recommendation: READY_FOR_PHASE_8L_READ_ONLY_LIVE_PREFLIGHT_PILOT_DRY_RUN",
    ):
        assert token in content

    for forbidden_claim in (
        "Recommendation: READY_WITH_FOLLOW_UPS",
        "Recommendation: FAIL_BLOCKED",
        "live ACM certification evidence=true",
        "mutation_enabled=true is allowed",
        "automatic recovery is enabled",
    ):
        assert forbidden_claim not in content


def test_lab_role_controller_phase8l_preflight_pilot_rehearsal_status_is_non_contact():
    """Phase 8L documentation should pin fake-only rehearsal boundaries and the next safe recommendation."""
    content = _read(LAB_CONTROLLER_READ_ONLY_LIVE_PREFLIGHT_PILOT_DOC)

    for token in (
        "## Phase 8L Rehearsal Status",
        "read_only_preflight_pilot.py",
        "test_lab_controller_phase8l_read_only_preflight_pilot_dry_run.py",
        "`dry_run_no_contact`",
        "`fake_backed_rehearsal`",
        "`live_read_only_unsupported_in_phase_8l`",
        "`simulated_contact_attempted`",
        "`live_contact_attempted=false`",
        "`live_contact_succeeded=false`",
        "`real_execution_evidence=false`",
        "`live_certification_evidence=false`",
        "`mutation_enabled=false`",
        "`mutation_attempted=false`",
        "does not read live config files, read kubeconfigs, read environment credentials",
        "does not read live config files, read kubeconfigs, read environment credentials,\ncreate real Kubernetes/OpenShift clients",
        "CLI/planner defaults remain non-live",
        "READY_FOR_PHASE_8M_READ_ONLY_LIVE_PREFLIGHT_PILOT_APPROVAL_PACKAGE",
        "This is not broad live rollout and is not authorization for live contact.",
    ):
        assert token in content


COLLECTION_VERIFICATION_TOKENS = (
    "ansible_collections/tomazb/acm_switchover/tests/unit/",
    "ansible_collections/tomazb/acm_switchover/tests/integration/",
    "ansible_collections/tomazb/acm_switchover/tests/scenario/",
    "--syntax-check",
    "ansible-galaxy collection build",
    "scripts/release/check_collection_archive.py",
    "tests/e2e",
    "tests/release",
    "certification",
)

COMMANDS_BY_SURFACE_HEADING = "### Commands by surface"

# Each numbered surface must carry its own runnable command inside its own segment of the
# "Commands by surface" block. Whole-file substring checks cannot enforce that: the
# "Folded into surface 3" subsection repeats the `.../tests/unit/` path, so deleting surface 3's
# command outright still satisfies a file-wide search for that prefix. Likewise "certification"
# occurs in prose throughout the document, so a file-wide search for it says nothing about
# surface 9. Each value below is therefore the invocation itself, matched per segment.
SURFACE_COMMANDS = {
    "1": "python -m pytest tests/ --ignore=tests/release",
    "2": "python -m pytest tests/release",
    "3": "python -m pytest ansible_collections/tomazb/acm_switchover/tests/unit/",
    "4": "python -m pytest ansible_collections/tomazb/acm_switchover/tests/integration/",
    "5": "python -m pytest ansible_collections/tomazb/acm_switchover/tests/scenario/",
    "6": "--syntax-check",
    "7": "ansible-galaxy collection build",
}

# Surfaces 8 and 9 are documented in their own sections rather than in that block, so they are
# scoped to those sections by heading. Surface 9's marker is the certification-mode invocation,
# not the bare word "certification".
SECTIONED_SURFACE_COMMANDS = {
    "8": ("### E2E Tests (On Demand)", "python -m pytest tests/e2e/"),
    "9": ("### Release Validation Framework", "--release-mode certification"),
}

_SURFACE_MARKER = re.compile(r"^# (\d+)\.\s", re.MULTILINE)
_ANY_HEADING = re.compile(r"^#{2,4} ", re.MULTILINE)


def _doc_section(content: str, heading: str) -> str:
    """Return the text of `heading`'s section, up to the next heading of any level."""
    start = content.find(heading)
    assert start != -1, f"{TESTING_DOC} no longer contains the heading {heading!r}"

    rest = content[start + len(heading) :]
    following = _ANY_HEADING.search(rest)
    return rest[: following.start()] if following else rest


def _commands_by_surface_segments(content: str) -> dict:
    """Split the "Commands by surface" bash block into one segment per numbered surface."""
    section = _doc_section(content, COMMANDS_BY_SURFACE_HEADING)

    fence = _BASH_FENCE.search(section)
    assert fence, (
        f"{TESTING_DOC} has no ```bash block under {COMMANDS_BY_SURFACE_HEADING!r}. This "
        "guardrail must fail loudly rather than fall back to inspecting the whole file, which "
        "is precisely the weakness it was written to remove."
    )
    block = fence.group(1)

    markers = list(_SURFACE_MARKER.finditer(block))
    assert markers, f"{TESTING_DOC}'s commands block carries no `# <n>.` surface markers"

    segments = {}
    for index, marker in enumerate(markers):
        end = markers[index + 1].start() if index + 1 < len(markers) else len(block)
        segments[marker.group(1)] = block[marker.start() : end]
    return segments


def test_testing_guide_covers_every_collection_verification_surface():
    """The gate inventory must name every maintained verification surface separately.

    Two assertions, deliberately: the file-wide tokens below stay as a coarse net, and each
    surface is then checked inside its own command segment. Only the second can catch an entire
    documented gate being deleted while some other part of the file keeps its vocabulary alive.
    """
    content = _read(TESTING_DOC)

    for token in COLLECTION_VERIFICATION_TOKENS:
        assert token in content, f"testing.md must document the verification surface using {token}"

    segments = _commands_by_surface_segments(content)

    assert set(segments) == set(SURFACE_COMMANDS), (
        f"{TESTING_DOC}'s commands block documents surfaces {sorted(segments)}, but this "
        f"guardrail expects {sorted(SURFACE_COMMANDS)}. A surface was added or removed: update "
        "SURFACE_COMMANDS deliberately rather than letting the inventory drift."
    )

    for number, command in SURFACE_COMMANDS.items():
        assert command in segments[number], (
            f"{TESTING_DOC} surface {number} no longer carries its own command {command!r} in "
            "the 'Commands by surface' block. A surface marker without its command is not a "
            "documented gate."
        )

    for number, (heading, command) in SECTIONED_SURFACE_COMMANDS.items():
        section = _doc_section(content, heading)
        assert command in section, (
            f"{TESTING_DOC} surface {number} must document {command!r} inside its own "
            f"{heading!r} section; an occurrence elsewhere in the file does not count."
        )


def test_testing_guide_states_run_tests_is_not_complete():
    """The runner must not be presented as the complete verification surface."""
    content = _read(TESTING_DOC)

    assert "./run_tests.sh" in content
    assert (
        "is not a complete verification surface" in content
    ), "testing.md must state that ./run_tests.sh is not a complete verification surface"


def test_testing_guide_links_compatibility_authority():
    """Compatibility facts must be linked to their authority, never restated."""
    content = _read(TESTING_DOC)

    assert (
        "ansible_collections/tomazb/acm_switchover/docs/compatibility.md" in content
    ), "testing.md must link the compatibility authority"
    assert not re.search(
        r"ansible-core\s*==", content
    ), "testing.md must not pin ansible-core versions; link the compatibility authority instead"


ARCHIVE_INSTALL_DOCS = (TESTING_DOC, "ansible_collections/tomazb/acm_switchover/docs/compatibility.md")


@pytest.mark.parametrize("path", ARCHIVE_INSTALL_DOCS)
def test_documented_archive_install_carries_force(path):
    """Without --force, `ansible-galaxy collection install <archive> -p <directory>` installs nothing and exits 0
    when another directory on the collections path holds the same version, as ~/.ansible/collections can.

    A line that installs the built archive must begin with the command and the option, so that a commented-out
    install, or a `--force` in a comment or on another command of the line, does not count. The option in another
    place of the command, or the install after another command on its line, fails this test as well."""
    installs = [
        line.strip()
        for line in _read(path).splitlines()
        if "ansible-galaxy collection install" in line and "tomazb-acm_switchover-" in line
    ]

    assert installs, f"{path} no longer documents the install of the built archive"
    assert all(
        line.startswith("ansible-galaxy collection install --force ") for line in installs
    ), f"{path} has a line that does not begin with the archive install and --force: {installs}"


def test_architecture_names_workflow_and_runner_extraction():
    """Architecture prose must describe the extracted flow, runner, and run-record layers."""
    content = _read(ARCHITECTURE_DOC)

    for token in (
        "run_phase_flow",
        "handle_completed_state",
        "execute_operation",
        "OperationDispatchHooks",
    ):
        assert token in content, f"architecture.md must describe {token} in prose"

    for path in ("lib/workflow.py", "lib/operation_runners.py", "lib/run_record.py"):
        assert content.count(path) >= 2, (
            f"architecture.md must reference {path} at least twice — a section heading plus a "
            "prose cross-reference — not merely list it in the file tree."
        )


def test_architecture_uses_run_record_vocabulary():
    """Architecture must use RunRecord vocabulary, not the config wording CONTEXT.md forbids."""
    content = _read(ARCHITECTURE_DOC)

    assert "RunRecord" in content, "architecture.md must name the RunRecord facade"
    assert (
        "config discovered during execution" not in content
    ), "architecture.md uses state-config wording that CONTEXT.md lists under Avoid"


def test_architecture_links_authorities_without_restating_status():
    """Architecture must link authority documents and must not carry volatile status or a version."""
    content = _read(ARCHITECTURE_DOC)

    for token in ("release-validation-framework.md", "lab-role-controller-spec.md"):
        assert token in content, f"architecture.md must link {token}"

    assert not re.search(
        r"^\*\*Version\*\*:", content, re.MULTILINE
    ), "architecture.md must not carry a document version that reads as a product release"
    assert not re.search(
        r"Phase 9[A-Z]?\s+(is|remains|has|was)\b", content
    ), "architecture.md must not restate Phase 9 status; the issue tracker owns it"


def _run_record_avoid_terms():
    """Extract the CONTEXT.md `_Avoid_` terms for the Run record concept (CONTEXT.md:21).

    Reads the terms from CONTEXT.md itself, under the `**Run record**:` entry, so this test
    tracks the authority instead of duplicating its vocabulary. If CONTEXT.md's Run record
    entry or its `_Avoid_` line goes missing, the extraction fails loudly rather than silently
    checking nothing.
    """
    context = _read("CONTEXT.md")
    match = re.search(r"\*\*Run record\*\*:.*?^_Avoid_:\s*(.+)$", context, re.DOTALL | re.MULTILINE)
    assert match, "CONTEXT.md must define an _Avoid_ line under the Run record entry (see CONTEXT.md:21)"

    avoid_line = re.sub(r"\([^)]*\)\s*$", "", match.group(1)).strip()

    terms = []
    for chunk in avoid_line.split(","):
        chunk = chunk.strip()
        if "/" in chunk:
            terms.extend(part.strip() for part in chunk.split("/") if part.strip())
        elif chunk:
            terms.append(chunk)
    return terms


def test_contributor_docs_avoid_run_record_config_vocabulary():
    """Contributor docs must not use the config-key wording CONTEXT.md bans for Run record."""
    terms = _run_record_avoid_terms()
    assert terms, "CONTEXT.md Run record _Avoid_ line must yield at least one banned term"

    for doc in CONTRIBUTOR_DOCS:
        content_lower = _read(doc).lower()
        for term in terms:
            assert term.lower() not in content_lower, (
                f"{doc} uses the term '{term}', which CONTEXT.md's Run record entry "
                "(CONTEXT.md:21, under _Avoid_) forbids outside the RunRecord facade; "
                "reword to RunRecord/persisted-key vocabulary instead"
            )


def test_lab_role_controller_spec_attributes_uid_binding_to_owning_authority():
    """Cluster-UID binding must be attributed to its owning authorities, not to AGENTS.md."""
    content = _read(LAB_CONTROLLER_SPEC_DOC)

    assert (
        "records hub identities by" in content
    ), "lab-role-controller-spec.md must still describe cluster-UID identity recording"
    assert not re.search(
        r"records hub identities by[^.]*`AGENTS\.md`", content
    ), "cluster-UID binding must cite docs/operations/usage.md and architecture.md, not AGENTS.md"
    assert "docs/operations/usage.md" in content

    sentence_match = re.search(
        r"The Python CLI already records hub identities by.*?(?=The release framework\s+already builds)",
        content,
        re.DOTALL,
    )
    assert sentence_match, (
        "lab-role-controller-spec.md must contain the cluster-UID attribution sentence "
        "immediately preceding the sentence about the release framework's environment "
        "fingerprints; if that neighbouring sentence moved, update this anchor"
    )
    sentence = sentence_match.group(0)

    assert "AGENTS.md" not in sentence, "the cluster-UID attribution sentence must not cite AGENTS.md"
    assert "docs/operations/usage.md" in sentence, (
        "the cluster-UID attribution sentence must cite docs/operations/usage.md, not merely "
        "mention it elsewhere in the file"
    )
    assert "docs/development/architecture.md" in sentence, (
        "the cluster-UID attribution sentence must cite docs/development/architecture.md, not "
        "merely mention it elsewhere in the file"
    )


def test_current_status_docs_do_not_claim_phase9b_live_exit_is_blocked():
    """Issue #188 closed the Phase 9B live-exit gate; current-status docs must not contradict that."""
    stale_phrases = (
        "the Phase 9B live exit gate remains blocked",
        "implementation status is blocked for live exit evidence",
        "Until an operator-authorized two-hub read-only run satisfies the Phase 9B live exit gate",
        "Required before Issue #188 live exit evidence",
    )
    current_status_docs = (
        LAB_CONTROLLER_SPEC_DOC,
        RELEASE_README_DOC,
        LAB_PHASE9_CHECKLIST_DOC,
        "docs/development/release-validation-framework.md",
    )
    for path in current_status_docs:
        content = _read(path)
        for phrase in stale_phrases:
            assert phrase not in content, f"{path} still claims {phrase!r}; Issue #188 is closed"

    spec = _read(LAB_CONTROLLER_SPEC_DOC)
    release_readme = _read(RELEASE_README_DOC)
    checklist = _read(LAB_PHASE9_CHECKLIST_DOC)
    assert re.search(
        r"#188[\s\S]{0,400}satisfied the Phase 9B live exit gate",
        spec,
    ), f"{LAB_CONTROLLER_SPEC_DOC} must bind Issue #188 to the satisfied Phase 9B live-exit clause"
    assert re.search(
        r"Phase 9C logical-role[\s\S]{0,300}remain blocked",
        spec,
    ), f"{LAB_CONTROLLER_SPEC_DOC} must still state that Phase 9C remains blocked"
    assert re.search(
        r"#188[\s\S]{0,400}Phase 9B[\s\S]{0,200}live-exit evidence",
        release_readme,
    ), f"{RELEASE_README_DOC} must bind Issue #188 to Phase 9B live-exit evidence"
    assert "Phase 9C remains blocked" in release_readme
    assert "Issue #188 is closed" in checklist
    assert "physical-identity only" in spec
    assert "physical-identity only" in release_readme
    assert "certification_eligible=false" in spec
    assert "live_certification_evidence=false" in spec
    assert "mutation_attempted=false" in spec
    assert "certification_eligible: false" in release_readme
    assert "live_certification_evidence: false" in release_readme
    assert "mutation_attempted: false" in release_readme


OBSOLETE_CLI_PATTERNS = (
    (re.compile(r"acm_switchover\.py\s+switchover"), "the obsolete `switchover` subcommand"),
    (re.compile(r"(?<![-\w])passive-sync"), "the obsolete `passive-sync` method value"),
)

# A repo-root target anywhere in a black/isort command, not merely as the line's final token.
# The previous end-of-line anchor missed both `black --check . --line-length 120` and a `.`
# carried on a backslash continuation, which are repo-wide runs just the same.
#
# The real documented commands survive this. They are anchored at the start of a line, so prose
# that merely mentions black or isort mid-sentence is out of scope; and within them `.` occurs
# only inside filenames such as `acm_switchover.py`, never preceded by whitespace, so the
# lookbehind never fires on them.
BARE_DOT_FORMATTER = re.compile(
    r"^[ \t]*(?:\$[ \t]*)?(?:black|isort)\b[^\n]*?(?<=[ \t])\.(?:/)?(?=[ \t]|$)",
    re.MULTILINE,
)

# Folded before matching so a continuation line carrying the `.` is still read as part of its
# command. CI's real multi-line commands are unaffected: every one of their continuations ends
# in an explicit path.
_LINE_CONTINUATION = re.compile(r"\\\n[ \t]*")

FORMATTER_GUIDANCE_DOCS = (CONTRIBUTING_DOC, TESTING_DOC)


def test_active_docs_avoid_obsolete_cli_shapes():
    """Contributor-facing docs must not show CLI shapes the parser rejects.

    The non-empty guard is deliberate. This assertion is purely negative, so an emptied
    ``CONTRIBUTOR_DOCS`` or ``OBSOLETE_CLI_PATTERNS`` would make it pass while inspecting
    nothing — which is how the drift it guards against comes back unnoticed.
    """
    inspected = 0
    for doc in CONTRIBUTOR_DOCS:
        content = _read(doc)
        for pattern, label in OBSOLETE_CLI_PATTERNS:
            inspected += 1
            match = pattern.search(content)
            assert match is None, f"{doc} still documents {label}: {match.group(0)!r}"

    assert inspected, (
        "no document/pattern pair was inspected; this guardrail must fail loudly rather than "
        "pass vacuously when CONTRIBUTOR_DOCS or OBSOLETE_CLI_PATTERNS is empty"
    )


def test_formatter_guidance_avoids_repo_wide_traversal():
    """Documented formatter commands must not target the repository root.

    Backslash continuations are folded first, so a `.` split onto a continuation line is caught
    as part of the command it belongs to rather than read as a line of its own.

    As above, the counter exists so that emptying ``FORMATTER_GUIDANCE_DOCS`` fails this test
    instead of silently retiring it.
    """
    inspected = 0
    for doc in FORMATTER_GUIDANCE_DOCS:
        content = _LINE_CONTINUATION.sub(" ", _read(doc))
        inspected += 1
        match = BARE_DOT_FORMATTER.search(content)
        assert match is None, (
            f"{doc} documents repo-wide formatting, which walks generated trees black and isort "
            f"do not exclude by default (`completions/`, `.claude/worktrees/`, `graphify-out/`, "
            f"`review/`): {match.group(0).strip()!r}"
        )

    assert inspected, (
        "no document was inspected; this guardrail must fail loudly rather than pass vacuously "
        "when FORMATTER_GUIDANCE_DOCS is empty"
    )


_BASH_FENCE = re.compile(r"^```bash\n(.*?)^```", re.MULTILINE | re.DOTALL)
_SHELL_LOOP = re.compile(r"^[ \t]*for\s+\w+\s+in\s+.+?;\s*do\s*$(.*?)^[ \t]*done\s*$", re.MULTILINE | re.DOTALL)
# A real pipe, not the `||` operator.
_REAL_PIPE = re.compile(r"(?<!\|)\|(?!\|)")


def test_documented_verification_loops_aggregate_failures():
    """A documented loop over verification commands must not swallow an early failure.

    A bare ``for f in ...; do cmd "$f"; done`` exits with the status of the LAST iteration only.
    A failing playbook followed by a passing one therefore returns 0, and the documented gate
    reports success while a real defect sits in the log. CI does not make that mistake; the
    documentation must not either.

    This asserts the *meaning* rather than any particular prose or variable name. Each loop must
    either:

    * fail immediately inside the loop (``|| exit 1`` / ``|| return 1``), or
    * accumulate a status flag that is initialised before the loop and consulted after it in a
      branch that exits non-zero.

    Additionally, a loop whose command is piped (for example through ``tee`` into a log) must be
    preceded by ``set -o pipefail`` in the same block: without it, ``|| flag=1`` observes the
    exit status of the last stage of the pipeline instead of the command being verified, and the
    aggregation is decorative.

    The non-empty guard is deliberate. If no documented loop can be found at all, this test
    FAILS rather than passing vacuously — a guardrail that quietly inspects nothing is how the
    defect it guards against comes back.
    """
    content = _read(TESTING_DOC)

    inspected = 0
    for block in _BASH_FENCE.findall(content):
        for match in _SHELL_LOOP.finditer(block):
            inspected += 1
            head, body, tail = block[: match.start()], match.group(1), block[match.end() :]

            fails_inside = "|| exit 1" in body or "|| return 1" in body

            aggregated = False
            accumulator = re.search(r"\|\|\s*(\w+)=1\b", body)
            if accumulator:
                name = re.escape(accumulator.group(1))
                initialised = re.search(rf"^[ \t]*{name}=0\b", head, re.MULTILINE)
                acted_on = re.search(rf"\$\{{?{name}\b.*?\bexit\s+1\b", tail, re.DOTALL)
                aggregated = bool(initialised) and bool(acted_on)

            assert fails_inside or aggregated, (
                f"{TESTING_DOC} documents a loop that exits with only the last iteration's "
                f"status, so an early failure is silently swallowed:\n{match.group(0).strip()}\n"
                "Fail inside the loop, or accumulate a flag initialised before the loop and "
                "exit non-zero on it afterwards, as CI does."
            )

            if _REAL_PIPE.search(body):
                # Anchored to the start of a line so a prose comment *mentioning* pipefail
                # cannot satisfy the check — only an actual command can.
                assert re.search(r"^[ \t]*set -o pipefail\b", head, re.MULTILINE), (
                    f"{TESTING_DOC} documents a loop whose command is piped, without "
                    "`set -o pipefail` earlier in the same block. The failure check then "
                    "observes the last stage of the pipe (for example `tee`), which almost "
                    f"always succeeds, so the aggregation cannot fire:\n{match.group(0).strip()}"
                )

    assert inspected, (
        f"no shell loop was found in any ```bash block of {TESTING_DOC}. This guardrail exists "
        "to keep documented multi-command verification surfaces from swallowing early failures; "
        "if the loop was replaced, re-point this test at whatever replaced it rather than "
        "leaving it inspecting nothing."
    )


PARITY_MATRIX_DOC = "docs/ansible-collection/parity-matrix.md"
BEHAVIOR_MAP_DOC = "docs/ansible-collection/behavior-map.md"
CLI_MIGRATION_MAP_DOC = "ansible_collections/tomazb/acm_switchover/docs/cli-migration-map.md"
VARIABLE_REFERENCE_DOC = "ansible_collections/tomazb/acm_switchover/docs/variable-reference.md"
INSTALL_DOC = "docs/getting-started/install.md"
RBAC_REQUIREMENTS_DOC = "docs/deployment/rbac-requirements.md"


def _table_row(path: str, prefix: str) -> str:
    """The one table row of `path` starting with `prefix`."""
    rows = [line for line in _read(path).splitlines() if line.startswith(prefix)]
    assert len(rows) == 1, f"{path} must carry exactly one {prefix.strip()} row, found {len(rows)}"
    return rows[0]


def _decommission_variable_section() -> str:
    """The `### acm_switchover_decommission` section of the variable reference doc, from that
    heading to the next line starting with `### `."""
    heading = "### `acm_switchover_decommission`"
    content = _read(VARIABLE_REFERENCE_DOC)
    start = content.index(heading)
    tail = content[start + len(heading) :]
    next_heading = re.search(r"^### ", tail, re.MULTILINE)
    section = tail[: next_heading.start()] if next_heading else tail
    assert section.strip(), f"{VARIABLE_REFERENCE_DOC} has an empty {heading!r} section"
    return section


@pytest.mark.parametrize(
    "path, row_prefix",
    [
        (PARITY_MATRIX_DOC, "| decommission |"),
        (CLI_MIGRATION_MAP_DOC, "| Decommission old hub |"),
        (VARIABLE_REFERENCE_DOC, None),
    ],
)
def test_mch_teardown_docs_do_not_regress_to_warning_only(path, row_prefix):
    """MultiClusterHub teardown is a fail-closed contract; no doc may sell it as a warning (#290)."""
    text = _decommission_variable_section() if path == VARIABLE_REFERENCE_DOC else _table_row(path, row_prefix)

    for forbidden in ("does not fail that substep", "only warns on timeout", "warns and continues"):
        assert forbidden not in text, f"{path} still describes MultiClusterHub teardown as warning-only: {forbidden!r}"

    assert "MultiClusterHub" in text, f"{path} must still describe MultiClusterHub teardown"
    assert "fail" in text, f"{path} must state that MultiClusterHub teardown fails closed"


def test_current_rbac_docs_do_not_call_multiclusterhub_cluster_scoped():
    """MultiClusterHub is namespace-scoped in `open-cluster-management`; only the grant is cluster-wide."""
    guarded_paths = (
        RBAC_REQUIREMENTS_DOC,
        "docs/deployment/rbac-deployment.md",
        "docs/deployment/rbac-live-certification.md",
        "docs/deployment/rbac-live-certification-summary.md",
        "docs/development/rbac-implementation.md",
        INSTALL_DOC,
        "docs/operations/usage.md",
    )

    for path in guarded_paths:
        lines = _read(path).splitlines()
        for index, line in enumerate(lines):
            if "multiclusterhub" not in line.lower():
                continue
            window = lines[max(0, index - 1) : index + 2]
            if not any("cluster-scoped" in neighbour for neighbour in window):
                continue
            assert "not a cluster-scoped" in line or "namespace-scoped" in line, (
                f"{path}:{index + 1} places MultiClusterHub next to cluster-scoped wording without saying it is "
                f"namespace-scoped: {line}"
            )


def test_install_doc_references_shipped_rbac_instead_of_inline_rules():
    """install.md must route to the shipped manifests, not carry its own drifting ClusterRole copies."""
    content = _read(INSTALL_DOC)

    assert "kind: ClusterRole" not in content, "install.md must not inline ClusterRole YAML; deploy/rbac/ owns it"
    assert "deploy/rbac/" in content
    assert "rbac-requirements.md" in content

    lines = content.splitlines()
    for index, line in enumerate(lines):
        if "multiclusterhubs" not in line:
            continue
        window = "\n".join(lines[index : index + 3])
        assert 'verbs: ["delete"]' not in window, f"install.md:{index + 1} still inlines a multiclusterhubs delete rule"


def test_behavior_map_maps_mch_identity_modules():
    """The behavior map must map the MultiClusterHub identity surface to its collection counterparts (#290)."""
    content = _read(BEHAVIOR_MAP_DOC)

    for path in (
        "modules/decommission_identity.py",
        "plugins/modules/acm_pod_owner_classify.py",
        "plugins/module_utils/pod_owner_classify.py",
        "roles/decommission/tasks/delete_multiclusterhub.yml",
    ):
        assert path in content, f"behavior-map.md must map {path}"


def test_rbac_requirements_document_decommission_namespace_reads():
    """The decommission reads in `open-cluster-management` must stay documented with their verbs."""
    content = _read(RBAC_REQUIREMENTS_DOC)

    assert "`clusterserviceversions` (get, list - operators.coreos.com)" in content
    assert "`replicasets` (get - apps)" in content
    assert "`get`, `list` on `clusterserviceversions`" in content


def _changelog_entries(markdown):
    """Read each list item's own paragraphs, excluding sibling and nested entries."""
    document = SyntaxTreeNode(MarkdownIt("commonmark").parse(markdown))
    for item in document.walk():
        if item.type == "list_item":
            paragraphs = (child for child in item.children if child.type == "paragraph")
            words = (
                node.content
                for paragraph in paragraphs
                for node in paragraph.walk()
                if node.type in {"text", "code_inline"}
            )
            yield " ".join(" ".join(words).split())


def test_changelog_records_mch_teardown_rbac_upgrade():
    """Keep the #290 upgrade instruction with its entry through changelog promotion."""
    entries = [
        entry
        for entry in _changelog_entries(_read("CHANGELOG.md"))
        if re.search(r"#290\b", entry) and "MultiClusterHub" in entry
    ]
    assert any("clusterserviceversions" in entry for entry in entries), "#290 must record the new RBAC reads"
    instruction = re.compile(
        r"(?:^|[.:] )re-?apply (?:the )?(?:shipped )?RBAC(?: \([^()]*\))? before (?:running )?decommission\b",
        re.IGNORECASE,
    )
    assert any(
        instruction.search(entry) for entry in entries
    ), "#290 must tell operators to reapply RBAC before decommission"


def _extract_container_run_invocation(tokens: list[str]) -> tuple[bool, list[str]] | None:
    """Parse `(has_entrypoint, cmd_args)` from a `podman/docker run` token list."""
    value_flags = {"-v", "--volume", "-e", "--env", "--entrypoint", "--platform", "--name", "--user", "-u"}
    idx = 2
    has_entrypoint = False
    while idx < len(tokens):
        tok = tokens[idx]
        if tok == "--entrypoint":
            has_entrypoint = True
            idx += 2
            continue
        if tok.startswith("--entrypoint="):
            has_entrypoint = True
            idx += 1
            continue
        if tok in value_flags:
            idx += 2
            continue
        if tok.startswith("-"):
            idx += 1
            continue
        if "acm-switchover" in tok:
            return has_entrypoint, tokens[idx + 1 :]
        idx += 1
    return None


def _extract_container_cli_invocations(content: str) -> list[tuple[bool, list[str], str]]:
    """Extract (has_entrypoint, cmd_args, raw_command) tuples from bash code blocks."""
    invocations: list[tuple[bool, list[str], str]] = []

    for block in re.findall(r"```bash\n(.*?)```", content, re.DOTALL):
        joined = re.sub(r"\\\n\s*", " ", block)
        for raw_line in joined.splitlines():
            line = raw_line.strip()
            if not line or line.startswith("#") or line.startswith("alias "):
                continue
            try:
                tokens = shlex.split(line)
            except ValueError:
                continue
            if not tokens:
                continue

            if len(tokens) >= 2 and tokens[0] in {"podman", "docker"} and tokens[1] == "run":
                parsed = _extract_container_run_invocation(tokens)
                if parsed is not None:
                    invocations.append((parsed[0], parsed[1], line))
            elif tokens[0] == "acm-switchover":
                invocations.append((False, tokens[1:], line))

    return invocations


def test_container_docs_state_dirs_and_cli_examples_are_valid(monkeypatch: pytest.MonkeyPatch):
    """Container docs must use safe state dirs, valid --entrypoint overrides, and full CLI flags (#469, #470)."""
    container_doc = _read("docs/getting-started/container.md")
    assert "ACM_SWITCHOVER_STATE_DIR=/state" not in container_doc
    assert ":/state" not in container_doc
    assert ":/root/.kube" not in _read("docs/getting-started/install.md")

    state_dirs = re.findall(r"ACM_SWITCHOVER_STATE_DIR=([^\s\\\"']+)", container_doc)
    assert state_dirs, "Expected explicit ACM_SWITCHOVER_STATE_DIR examples in container.md"
    for state_dir in state_dirs:
        validate_safe_filesystem_path(state_dir, "ACM_SWITCHOVER_STATE_DIR")

    cli_checked = 0
    entrypoint_checked = 0
    doc_paths = (
        "docs/getting-started/container.md",
        "docs/operations/quickref.md",
        "docs/development/ci.md",
        "docs/getting-started/install.md",
    )
    for path in doc_paths:
        text = _read(path)
        for has_entrypoint, cmd_args, raw_line in _extract_container_cli_invocations(text):
            if has_entrypoint:
                entrypoint_checked += 1
                continue
            if not cmd_args or cmd_args == ["--help"]:
                continue
            assert cmd_args[0] not in {
                "sh",
                "bash",
                "/bin/bash",
                "python3",
                "python3.12",
                "id",
            }, f"{path} runs {cmd_args[0]!r} against fixed ENTRYPOINT without --entrypoint: {raw_line}"

            monkeypatch.setattr(sys, "argv", ["acm_switchover.py", *cmd_args])
            parsed = acm_switchover.parse_args()
            InputValidator.validate_all_cli_args(parsed)
            cli_checked += 1

        for yaml_block in re.findall(r"```yaml\n(.*?)```", text, re.DOTALL):
            if "acm-switchover" not in yaml_block:
                continue
            manifest = yaml.safe_load(yaml_block)
            containers = (
                manifest.get("spec", {}).get("template", {}).get("spec", {}).get("containers")
                or manifest.get("spec", {})
                .get("jobTemplate", {})
                .get("spec", {})
                .get("template", {})
                .get("spec", {})
                .get("containers")
                or []
            )
            for container in containers:
                for mount in container.get("volumeMounts", []):
                    assert mount.get("mountPath") not in {
                        "/state",
                        "/.state",
                    }, f"{path} uses rejected container state mountPath {mount.get('mountPath')!r}"
                args = container.get("args") or []
                if args and args != ["--help"]:
                    monkeypatch.setattr(sys, "argv", ["acm_switchover.py", *[str(a) for a in args]])
                    parsed = acm_switchover.parse_args()
                    InputValidator.validate_all_cli_args(parsed)
                    cli_checked += 1

    assert cli_checked >= 12, f"Expected at least 12 parsed container CLI examples, checked {cli_checked}"
    assert entrypoint_checked >= 6, f"Expected at least 6 --entrypoint override examples, checked {entrypoint_checked}"


CONTAINER_BUILD_WORKFLOW = ".github/workflows/container-build.yml"
UPSTREAM_REPOSITORY = "tomazb/rh-acm-switchover"
PUBLISHED_IMAGE_STATEMENT_DOCS = (
    "docs/getting-started/container.md",
    "docs/getting-started/install.md",
    "docs/operations/quickref.md",
)
OPERATOR_IMAGE_DOCS = (*PUBLISHED_IMAGE_STATEMENT_DOCS, "deploy/helm/acm-switchover-rbac/README.md")
CI_SETUP_DOC = "docs/development/ci.md"
LOCAL_IMAGE_NAME = "localhost/acm-switchover"
SIGNING_ISSUER = "https://token.actions.githubusercontent.com"
# The Fulcio certificate identity of an image signed by a run of container-build.yml for a release tag.
_WORKFLOW_PATH_PATTERN = CONTAINER_BUILD_WORKFLOW.replace(".", "\\.")
SIGNING_IDENTITY_REGEXP = (
    rf"^https://github\.com/{UPSTREAM_REPOSITORY}/{_WORKFLOW_PATH_PATTERN}@refs/tags/v[0-9]+\.[0-9]+\.[0-9]+$"
)
_SIGNER_FLAGS = ("--certificate-identity-regexp", SIGNING_IDENTITY_REGEXP, "--certificate-oidc-issuer", SIGNING_ISSUER)
# The one cosign command the documents may show, as shell words. One published image follows it.
COSIGN_VERIFY = ("cosign", "verify", *_SIGNER_FLAGS)
# The documents say "cosign 2.0 or later". That holds while the workflow signs with cosign 2.x, which stores the
# signature under the legacy `sha256-<digest>.sig` tag; cosign 3 `verify` falls back to that tag when the image has
# no Sigstore bundle. A cosign 3 signer stores a bundle instead, which cosign 2 `verify` does not read by default.
COSIGN_INSTALLER = "sigstore/cosign-installer@v3"
SIGNING_CONDITION = "github.event_name != 'pull_request'"
# The whole `run` script of the signing step.
SIGNING_SCRIPT = """set -euo pipefail
while IFS= read -r tag; do
  [[ -z "${tag}" ]] && continue
  cosign sign --yes "${tag}@${IMAGE_DIGEST}"
done <<< "${META_TAGS}"
"""
_PUBLISHED_IMAGE_HEADING = re.compile(r"^#{2,4} Published image\n", re.MULTILINE)
# A run of the characters an image reference can hold, so quotes, `=`, `$(` and `*` end a word. One `*` directly
# after a `:` belongs to the word: `name:*` names a tag set.
_CODE_WORD = re.compile(r"[\w.:/@-]+(?:(?<=:)\*)?")
# An image name: a registry host with an optional port, or a first path component, then more path components.
_IMAGE_NAME = re.compile(r"[\w.-]+(?::\d+)?(?:/[\w.-]+)*")
_DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
# The tags the workflow's semver patterns produce. No release is below 2.0.0.
_RELEASE_TAG = re.compile(r"(?:[2-9]|[1-9]\d+)(?:\.\d+){0,2}")
_DEVELOPMENT_TAG = re.compile(rf"{_RELEASE_TAG.pattern}|latest|sha-[\w.-]*|\*")
# A shell word as written: unquoted characters, escapes and quoted strings. An unclosed quote runs to the end.
# A shell operator does not end a word, so a `#` directly after one (`;#`) starts no comment and the text is read.
_SHELL_WORD = re.compile(r"""(?:[^\s"'\\]|\\.|'[^']*'?|"(?:[^"\\]|\\.)*"?)+""")
# `cosign` as a name of its own, not inside a longer name such as `cosign-installer`.
_COSIGN = re.compile(r"(?<![\w.-])cosign(?![\w.-])")


def _published_image_names() -> tuple[str, ...]:
    """Return the image names `container-build.yml` pushes release tags to, Quay first."""
    workflow = yaml.safe_load(_read(CONTAINER_BUILD_WORKFLOW))
    env = workflow["env"]
    assert env["GHCR_IMAGE_NAME"] == "${{ github.repository_owner }}/acm-switchover", (
        "container-build.yml no longer names the GHCR image after the repository owner; "
        "update this guardrail and the documents together"
    )
    steps = {step.get("id"): step for step in (workflow["jobs"].get("build-and-push") or {}).get("steps", [])}
    assert "meta" in steps, "container-build.yml has no job `build-and-push` with a step `id: meta`"
    tag_rules = [line.strip() for line in steps["meta"]["with"]["tags"].splitlines()]
    for pattern in ("{{version}}", "{{major}}.{{minor}}", "{{major}}"):
        assert (
            f"type=semver,pattern={pattern}" in tag_rules
        ), f"container-build.yml no longer publishes the {pattern} release tag that the documents describe"
    return (
        f"{env['QUAY_REGISTRY']}/{env['QUAY_IMAGE_NAME']}",
        f"{env['GHCR_REGISTRY']}/{UPSTREAM_REPOSITORY.split('/')[0]}/acm-switchover",
    )


def _signing_problem(workflow_text: str) -> str:
    """Return how the workflow's cosign installer and signing steps differ from the allowlist, or ""."""
    workflow = yaml.safe_load(workflow_text)
    job = workflow["jobs"].get("build-and-push")
    if job is None:
        return "there is no job `build-and-push`"
    installers = [step for step in job["steps"] if str(step.get("uses")).startswith("sigstore/cosign-installer@")]
    signers = [step for step in job["steps"] if "cosign sign" in str(step.get("run"))]
    environments = [workflow.get("env"), job.get("env"), *(step.get("env") for step in signers)]
    variables = {name for env in environments for name in env or {} if name.startswith("COSIGN_")}
    found = (
        [(step["uses"], (step.get("with") or {}).get("cosign-release"), step.get("if")) for step in installers],
        [(step["run"], step.get("if")) for step in signers],
        sorted(variables - {"COSIGN_EXPERIMENTAL"}),
        (job.get("permissions") or {}).get("id-token"),
    )
    expected = ([(COSIGN_INSTALLER, None, SIGNING_CONDITION)], [(SIGNING_SCRIPT, SIGNING_CONDITION)], [], "write")
    return "" if found == expected else f"found {found}, expected {expected}"


def _published_image_statement(path: str, problems: list[str]) -> str:
    """Return the body of the one `Published image` section, or "" after recording why there is none."""
    content = _read(path)
    headings = list(_PUBLISHED_IMAGE_HEADING.finditer(content))
    if len(headings) != 1:
        problems.append(f"{path}: expected one 'Published image' heading, found {len(headings)}")
        return ""
    rest = content[headings[0].end() :]
    following = _ANY_HEADING.search(rest)
    body = (rest[: following.start()] if following else rest).strip()
    if not body:
        problems.append(f"{path}: the 'Published image' section is empty")
    return body


def _code(path: str, text: str, problems: list[str]) -> tuple[list[tuple[int, str]], list[tuple[int, str]]]:
    """Return `(line, code)` for every line of a fenced or indented block and every inline code span, and
    `(line, command)` for the commands: the spans, and the block lines without comment lines and with continuations
    joined. A comment line inside a continuation, and a continuation still open at the end of its block, are
    problems."""
    code = [(span.line, span.text) for span in code_spans(text)]
    commands = list(code)
    for block in code_blocks(text):
        pending, start = "", 0
        for number, line in enumerate(block.lines, block.line):
            stripped = line.strip()
            code.append((number, stripped))
            if stripped.startswith("#"):
                if pending:
                    problems.append(f"{path}:{number}: a comment line interrupts `{pending.strip()}`")
                continue
            start, pending = (start if pending else number), pending + stripped
            if (len(stripped) - len(stripped.rstrip("\\"))) % 2:  # an odd number of backslashes continues the line
                pending = pending[:-1] + " "
            else:
                commands.append((start, pending.strip()))
                pending = ""
        if pending:
            problems.append(f"{path}:{start}: `{pending.strip()}` is still open at the end of its code block")
    return sorted(code), sorted(commands)


def _cosign_commands(commands: list[tuple[int, str]]) -> list[tuple[int, list[str]]]:
    """Return `(line, words)` for each command that names cosign, as POSIX shell words without a trailing comment.

    A comment starts at an unquoted `#` at the start of a word. A command names cosign when, read without quotes
    and backslashes, it holds `cosign` as a name of its own, whatever stands around it.
    """
    found = []
    for line, command in commands:
        comment = next((word.start() for word in _SHELL_WORD.finditer(command) if word.group()[0] == "#"), None)
        command = command[:comment]
        if _COSIGN.search(re.sub(r"[\"'\\]", "", command)):
            try:
                words = shlex.split(command)
            except ValueError:  # an unclosed quote
                words = command.split()
            found.append((line, words))
    return found


def _image_problem(word: str, published: tuple[str, ...], development: bool, unpinned: bool) -> str | None:
    """Return None for a word that is not the project's image or is not checked, "" for a correct one, else why not.

    A word is the project's image when its name is valid, ends in `acm-switchover`, and comes with a registry or
    namespace, a `:` or a digest. `unpinned` lets a name go without a tag or digest; the local build name is free.
    """
    reference, at, digest = word.removeprefix("docker://").partition("@")
    name, colon, tag = reference.rpartition(":")
    if not colon or "/" in tag:  # the tag follows the last `:` that has no `/` behind it
        name, colon, tag = reference, "", ""
    if not _IMAGE_NAME.fullmatch(name) or name.split("/")[-1] != "acm-switchover" or not ("/" in name or colon or at):
        return None
    if name == LOCAL_IMAGE_NAME or (unpinned and not (colon or at)):
        return None
    tags = _DEVELOPMENT_TAG if development else _RELEASE_TAG
    if name in published and (tags.fullmatch(tag) if colon else at) and (not at or _DIGEST.fullmatch(digest)):
        return ""
    allowed = "a release tag" + (", `latest`, `sha-<commit>`" if development else "")
    return f"`{word}` is not {' or '.join(published)} at {allowed} or an `@sha256:` digest of 64 hex digits"


def _document_problems(path: str, statement: str, published: tuple[str, ...]) -> list[str]:
    """Check the image references and the cosign commands in the code of one document."""
    content = _read(path)
    problems: list[str] = []
    code, commands = _code(path, content, problems)
    development = path == CI_SETUP_DOC
    # The statement's registry list names the published images without a tag; only those spans may: on each list
    # line, one span that is the item's own name. A span reports the line its paragraph starts on, so a span on an
    # item's continuation line carries the item's line too, and the spans of one line come sorted by text.
    first = content.count("\n", 0, content.find(statement)) + 1
    bullets = {f"- `{name}`": name for name in published}
    listed = {first + offset: bullets[text] for offset, text in enumerate(statement.splitlines()) if text in bullets}
    for line, text in code:
        unpinned = development or (listed.get(line) == text and listed.pop(line) == text)
        for word in _CODE_WORD.findall(text):
            problem = _image_problem(word, published, development, unpinned)
            if problem:
                problems.append(f"{path}:{line}: {problem}")
    for line, words in _cosign_commands(commands):
        if (
            tuple(words[:-1]) != COSIGN_VERIFY
            or words[-1].startswith("docker://")
            or _image_problem(words[-1], published, False, False) != ""
        ):
            problems.append(
                f"{path}:{line}: `{shlex.join(words)}` is not `{shlex.join(COSIGN_VERIFY)}` "
                "followed by one published image at a release tag or digest"
            )
    return problems


def _container_image_problems() -> list[str]:
    """Return every way the documents' code disagrees with the images, tags and signer the workflow publishes."""
    published = _published_image_names()
    problems: list[str] = []
    statements = {path: _published_image_statement(path, problems) for path in PUBLISHED_IMAGE_STATEMENT_DOCS}
    first, reference = PUBLISHED_IMAGE_STATEMENT_DOCS[0], statements[PUBLISHED_IMAGE_STATEMENT_DOCS[0]]
    for path, statement in statements.items():
        if statement and statement != reference:
            problems.append(f"{path}: 'Published image' statement differs from {first}")
    # The other copies equal the first, so its registry list and its cosign command stand for all three.
    bullets = [text for text in reference.splitlines() if text.startswith("- `")]
    if reference and bullets != [f"- `{name}`" for name in published]:
        problems.append(f"{first}: 'Published image' statement lists {bullets}, not exactly {list(published)}")
    cosign = _cosign_commands(_code(first, reference, [])[1])
    if reference and len(cosign) != 1:
        problems.append(f"{first}: 'Published image' statement needs one cosign command, found {len(cosign)}")
    for path in (*OPERATOR_IMAGE_DOCS, CI_SETUP_DOC):
        problems.extend(_document_problems(path, statements.get(path, ""), published))
    return problems


def test_container_image_references_match_release_workflow():
    """The documents' code may name only the images, tags and signer that container-build.yml publishes (#545)."""
    problems = _container_image_problems()
    assert not problems, "Container image documentation disagrees with the release workflow:\n" + "\n".join(problems)


def test_container_build_signs_as_the_documents_assume():
    """The documents' "cosign 2.0 or later" rests on how container-build.yml installs and runs cosign (#545)."""
    problem = _signing_problem(_read(CONTAINER_BUILD_WORKFLOW))
    assert not problem, (
        f"{CONTAINER_BUILD_WORKFLOW} changed its cosign steps (installers, signing script, COSIGN_* variables, "
        f"id-token permission): {problem}. Re-check the documents' 'cosign 2.0 or later' and the signature format, "
        "then update the allowlist."
    )


def _fenced(body: str, info: str = "bash") -> str:
    """Return `body` as a fenced block to append to a document."""
    return f"\n\n```{info}\n{body}\n```\n"


_CONTAINER, _INSTALL, _QUICKREF = PUBLISHED_IMAGE_STATEMENT_DOCS
_HELM = OPERATOR_IMAGE_DOCS[-1]
_QUAY = "quay.io/tomazborstnar/acm-switchover"
_GHCR = "ghcr.io/tomazb/acm-switchover"
_GHCR_BULLET = f"- `{_GHCR}`\n"
_HEX = "a" * 64
_GOOD_VERIFY = shlex.join(COSIGN_VERIFY)
_STATEMENT = _published_image_statement(_CONTAINER, [])
# Each row changes the documents and says whether the guard must reject the result. A row marked "limit" records
# what the guard does not see or refuses on purpose; the PR for #545 lists the same limits. A name in brackets is
# the probe of the review harness that the row repeats.
_IMAGE_GUARD_PROBES = [
    # (id, documents, text to replace or "" to append, new text, rejected)
    # A. Words that are not the project's image are not this guard's business.
    ("A file:line reference", (CI_SETUP_DOC,), "", "\nSee `acm_switchover.py:42`.\n", False),
    ("A base image", (_CONTAINER,), "", _fenced("podman pull registry.access.redhat.com/ubi9/ubi-minimal:9.4"), False),
    (
        "A must-gather image",
        (_CONTAINER,),
        "",
        _fenced("oc adm must-gather --image=quay.io/stolostron/must-gather:2.11"),
        False,
    ),
    ("A label key", (_CONTAINER,), "", "\nThe hub carries `open-cluster-management.io/role:hub`.\n", False),
    (
        "A URL with a port",
        (_CONTAINER,),
        "",
        _fenced("curl https://quay.io:443/api/v1/repository/tomazborstnar/acm-switchover"),
        False,
    ),
    (
        "A link to the Quay page",
        (_INSTALL,),
        "",
        f"\n[{_QUAY}](https://quay.io/repository/tomazborstnar/acm-switchover)\n",
        False,
    ),
    (
        "A service account",
        (_HELM,),
        "",
        _fenced("- system:serviceaccount:acm-switchover:acm-switchover-operator", "yaml"),
        False,
    ),
    (
        "A state volume and a local build",
        (_CONTAINER,),
        "",
        _fenced("podman run -v ./state:/var/lib/acm-switchover:Z localhost/acm-switchover:dev"),
        False,
    ),
    # A. A word that names the project's image must be a published name at an allowed tag or a full digest.
    ("A digest pin", (_CONTAINER,), "", _fenced(f"podman pull {_QUAY}@sha256:{_HEX}"), False),
    ("A release tag and digest", (_CONTAINER,), "", _fenced(f"podman pull {_QUAY}:2.0.0@sha256:{_HEX}"), False),
    ("A ci.md sha- tag", (CI_SETUP_DOC,), "", _fenced("podman pull ghcr.io/tomazb/acm-switchover:sha-1a2b3c4"), False),
    ("A ci.md v-prefixed tag", (CI_SETUP_DOC,), "", _fenced("podman pull ghcr.io/tomazb/acm-switchover:v2.0.0"), True),
    (
        "A namespace without a registry",
        (_QUICKREF,),
        f"{_QUAY}:2 --help",
        "tomazborstnar/acm-switchover:latest --help",
        True,
    ),
    ("A namespace in a Job", (_INSTALL,), f"image: {_QUAY}:2", "image: tomazb/acm-switchover:1.0.0", True),
    (
        "A capital letter in the namespace",
        (_CONTAINER,),
        "",
        _fenced("podman pull quay.io/Tomazborstnar/acm-switchover:latest"),
        True,
    ),
    ("A latest before a digest", (_CONTAINER,), "", _fenced(f"podman pull {_QUAY}:latest@sha256:{_HEX}"), True),
    ("A v-prefixed tag before a digest", (_CONTAINER,), "", _fenced(f"podman pull {_QUAY}:v1.0.0@sha256:{_HEX}"), True),
    ("A empty tag before a digest", (_CONTAINER,), "", _fenced(f"podman pull {_QUAY}:@sha256:{_HEX}"), True),
    ("A empty tag on the bare name", (_CONTAINER,), "", _fenced('podman run acm-switchover:"latest"'), True),
    ("A empty tag on a published name in ci.md", (CI_SETUP_DOC,), "", _fenced(f"podman pull {_GHCR}:${{TAG}}"), True),
    ("A empty tag on another name in ci.md", (CI_SETUP_DOC,), "", "\nSee `evil.io/x/acm-switchover:`.\n", True),
    ("A tag set of the other published name in ci.md", (CI_SETUP_DOC,), f"`{_QUAY}:*`", f"`{_GHCR}:*`", False),
    ("A tag set of another name in ci.md", (CI_SETUP_DOC,), f"`{_QUAY}:*`", "`evil.io/x/acm-switchover:*`", True),
    ("A tag set in an operator document", (_CONTAINER,), "", f"\nSee `{_QUAY}:*`.\n", True),
    ("A major of 10", (_QUICKREF,), f"{_QUAY}:2 --help", f"{_QUAY}:10.0.1 --help", False),
    ("A name followed by an asterisk", (_CONTAINER,), "", _fenced(f"podman images {_QUAY}*"), True),
    ("A short digest", (_CONTAINER,), "", _fenced(f"podman pull {_QUAY}:2.0.0@sha256:abcd1234"), True),
    ("A 63-hex digest", (_CONTAINER,), "", _fenced(f"podman pull {_QUAY}@sha256:{_HEX[1:]}"), True),
    ("A 65-hex digest", (_CONTAINER,), "", _fenced(f"podman pull {_QUAY}@sha256:{_HEX}a"), True),
    ("A tag with a suffix", (_CONTAINER,), "", _fenced(f"podman pull {_QUAY}:2x"), True),
    ("A four-part tag", (_CONTAINER,), "", _fenced(f"podman pull {_QUAY}:2.0.0.1"), True),
    (
        "A registry port",
        (_QUICKREF,),
        f"{_QUAY}:2 --help",
        "quay.io:443/tomazborstnar/acm-switchover:latest --help",
        True,
    ),
    (
        "A registry port without a tag",
        (_CONTAINER,),
        "",
        _fenced("podman pull quay.io:443/tomazborstnar/acm-switchover"),
        True,
    ),
    ("A latest tag", (_QUICKREF,), f"{_QUAY}:2 --help", f"{_QUAY}:latest --help", True),
    ("A pre-2.0 tag", (_QUICKREF,), f"{_QUAY}:2 --help", f"{_QUAY}:1.6.3 --help", True),
    ("A variable tag", (_INSTALL,), f"image: {_QUAY}:2", f"image: {_QUAY}:${{TAG}}", True),
    ("A assignment", (_CONTAINER,), "", _fenced(f'IMAGE="{_QUAY}:latest"'), True),
    ("A comment in a fence", (_CONTAINER,), "", _fenced(f"# podman pull {_QUAY}:latest"), True),
    ("A docker:// transport", (_CONTAINER,), "", _fenced(f"skopeo inspect docker://{_QUAY}:latest"), True),
    ("A no tag, fenced", (_CONTAINER,), "", _fenced(f"podman pull {_QUAY}"), True),
    ("A no tag, inline", (_INSTALL,), "", f"\nThe image `{_QUAY}` is multi-arch.\n", True),
    (
        "A no tag in the statement",
        PUBLISHED_IMAGE_STATEMENT_DOCS,
        f"podman pull {_QUAY}:2\n",
        f"podman pull {_QUAY}\n",
        True,
    ),
    ("A no tag in a list outside the statement", (_CONTAINER,), "", f"\n- `{_QUAY}`\n", True),
    ("A no tag in the Helm README", (_HELM,), f"image: {_QUAY}:2", f"image: {_QUAY}", True),
    # A. Code that a hand-written reader missed: CommonMark decides what is code.
    ("A inline code that wraps", (_CONTAINER,), "", f"\nRun `podman pull\n{_QUAY}:latest` first.\n", True),
    ("A fence after a list marker", (_CONTAINER,), "", f"\n\n- ```bash\n  podman pull {_QUAY}:latest\n  ```\n", True),
    ("A inline code of three backticks", (_CONTAINER,), "", f"\n\n```podman pull {_QUAY}:latest```\n", True),
    ("A limit: misspelled name", (_INSTALL,), f"image: {_QUAY}:2", "image: amc-switchover:2", False),
    ("A limit: bare acm-switchover", (_CONTAINER,), "", _fenced("podman pull acm-switchover"), False),
    ("A limit: a tag no release will have", (_QUICKREF,), f"{_QUAY}:2 --help", f"{_QUAY}:2.9.9 --help", False),
    ("A limit: a major no release has", (_QUICKREF,), f"{_QUAY}:2 --help", f"{_QUAY}:3 --help", False),
    ("A limit: running text", (_INSTALL,), "", f"\nPull {_QUAY}:latest from Quay.\n", False),
    (
        "A limit: a mirrored copy",
        (_CONTAINER,),
        "",
        _fenced(f"skopeo copy docker://{_QUAY}:2 docker://mirror.example.com/acm-switchover:2"),
        True,
    ),
    (
        "A limit: a name after a variable",
        (_CONTAINER,),
        "",
        _fenced("podman pull ${REGISTRY}/acm-switchover:latest"),
        False,
    ),
    ("A limit: user:group", (_CONTAINER,), "", _fenced("sudo chown acm-switchover:root ./state"), True),
    ("A limit: a Kubernetes resource", (_CONTAINER,), "", _fenced("oc logs job/acm-switchover"), True),
    ("A limit: a period after a reference", (_CONTAINER,), "", _fenced(f"# Pull {_QUAY}:2."), True),
    (
        "A limit: another transport",
        (_CONTAINER,),
        "",
        _fenced(f"skopeo inspect containers-storage:{_QUAY}:latest"),
        False,
    ),
    # S. One identical statement in each document: exactly the published names, one cosign command.
    ("S copies differ", (_QUICKREF,), "Two registries carry it", "Both registries carry it", True),
    ("S published name missing", PUBLISHED_IMAGE_STATEMENT_DOCS, _GHCR_BULLET, "", True),
    (
        "S third registry listed",
        PUBLISHED_IMAGE_STATEMENT_DOCS,
        _GHCR_BULLET,
        _GHCR_BULLET + "- `docker.io/tomazb/acm-switchover`\n",
        True,
    ),
    (
        "S second name on a list item's continuation line",
        PUBLISHED_IMAGE_STATEMENT_DOCS,
        _GHCR_BULLET,
        _GHCR_BULLET + "  `docker.io/tomazb/acm-switchover`\n",
        True,
    ),
    (
        "S published name again on a list item's continuation line",
        PUBLISHED_IMAGE_STATEMENT_DOCS,
        _GHCR_BULLET,
        _GHCR_BULLET + f"  `{_GHCR}`\n",
        True,
    ),
    (
        "S another span on a list item's continuation line",
        PUBLISHED_IMAGE_STATEMENT_DOCS,
        _GHCR_BULLET,
        _GHCR_BULLET + "  `example`\n",
        False,
    ),
    (
        "S other name at a release tag on a list item's continuation line",
        PUBLISHED_IMAGE_STATEMENT_DOCS,
        f"- `{_QUAY}`\n",
        f"- `{_QUAY}`\n  mirrors `{_GHCR}:2`\n",
        False,
    ),
    (
        "S untagged pull on a list item's continuation line",
        PUBLISHED_IMAGE_STATEMENT_DOCS,
        _GHCR_BULLET,
        _GHCR_BULLET + f"  `podman pull {_GHCR}`\n",
        True,
    ),
    (
        "S registry list in the other order",
        PUBLISHED_IMAGE_STATEMENT_DOCS,
        f"- `{_QUAY}`\n{_GHCR_BULLET}",
        f"{_GHCR_BULLET}- `{_QUAY}`\n",
        True,
    ),
    ("S published name listed twice", PUBLISHED_IMAGE_STATEMENT_DOCS, _GHCR_BULLET, _GHCR_BULLET * 2, True),
    ("S heading renamed [3f]", (_QUICKREF,), "### Published image\n", "### Published Image\n", True),
    ("S second heading [3g]", (_INSTALL,), "", "\n### Published image\n\nsee above\n", True),
    ("S empty section in one copy [3a]", (_INSTALL,), _STATEMENT, "", True),
    ("S empty section in all copies [3b]", PUBLISHED_IMAGE_STATEMENT_DOCS, _STATEMENT, "", True),
    (
        "S two cosign commands",
        PUBLISHED_IMAGE_STATEMENT_DOCS,
        "```bash\ncosign verify \\\n",
        f"```bash\n{_GOOD_VERIFY} {_QUAY}:2\ncosign verify \\\n",
        True,
    ),
    # W. The names and the release tags come from container-build.yml.
    (
        "W GHCR name not the owner's",
        (CONTAINER_BUILD_WORKFLOW,),
        "GHCR_IMAGE_NAME: ${{ github.repository_owner }}/acm-switchover",
        "GHCR_IMAGE_NAME: tomazb/acm-switchover",
        True,
    ),
    (
        "W semver major pattern removed [W9]",
        (CONTAINER_BUILD_WORKFLOW,),
        "            type=semver,pattern={{major}}\n",
        "",
        True,
    ),
    ("W meta step renamed", (CONTAINER_BUILD_WORKFLOW,), "        id: meta\n", "        id: metadata\n", True),
    ("W limit: tag trigger removed [W10]", (CONTAINER_BUILD_WORKFLOW,), "    tags:\n      - 'v*.*.*'\n", "", False),
    # C. Code that names cosign must be the statement's verify command, word for word.
    (
        "C statement verify commented out",
        PUBLISHED_IMAGE_STATEMENT_DOCS,
        "cosign verify \\\n",
        "# cosign verify \\\n",
        True,
    ),
    (
        "C statement verify open at its fence",
        PUBLISHED_IMAGE_STATEMENT_DOCS,
        f"  {_QUAY}:2\n```",
        f"  {_QUAY}:2 \\\n```",
        True,
    ),
    (
        "C statement comment line inside the verify",
        PUBLISHED_IMAGE_STATEMENT_DOCS,
        "  --certificate-oidc-issuer",
        "  # the issuer\n  --certificate-oidc-issuer",
        True,
    ),
    (
        "C statement verify of latest [4k]",
        PUBLISHED_IMAGE_STATEMENT_DOCS,
        f"  {_QUAY}:2\n```",
        f"  {_QUAY}:latest\n```",
        True,
    ),
    (
        "C statement verify of two images [4l]",
        PUBLISHED_IMAGE_STATEMENT_DOCS,
        f"  {_QUAY}:2\n```",
        f"  {_QUAY}:2 ghcr.io/tomazb/acm-switchover:2\n```",
        True,
    ),
    (
        "C statement comment",
        PUBLISHED_IMAGE_STATEMENT_DOCS,
        "```bash\ncosign",
        "```bash\n# cosign verify prints the signer\ncosign",
        False,
    ),
    (
        "C statement identity of another repository",
        PUBLISHED_IMAGE_STATEMENT_DOCS,
        "/rh-acm-switchover/\\.github",
        "/other/\\.github",
        True,
    ),
    ("C continuation open at the fence", (_CONTAINER,), "", _fenced(f"cosign verify {_QUAY}:2 \\"), True),
    ("C continuation open in an unclosed fence", (_CONTAINER,), "", f"\n\n```bash\npodman pull {_QUAY}:2 \\\n", True),
    ("C two backslashes end a line", (_CONTAINER,), "", _fenced(f"echo done \\\\\n{_GOOD_VERIFY} {_QUAY}:2"), False),
    (
        "C comment ending in a backslash",
        (_CONTAINER,),
        "",
        _fenced(f"# check the signer \\\ncosign verify {_QUAY}:2"),
        True,
    ),
    ("C bare verify in ci.md", (CI_SETUP_DOC,), "", _fenced("cosign verify ghcr.io/tomazb/acm-switchover:2"), True),
    ("C bare verify after &&", (_CONTAINER,), "", _fenced(f"podman pull {_QUAY}:2 && cosign verify {_QUAY}:2"), True),
    ("C bare verify in $()", (_CONTAINER,), "", _fenced(f"out=$(cosign verify {_QUAY}:2)"), True),
    (
        "C bare verify behind a prompt",
        (_CONTAINER,),
        "",
        _fenced(f"$ sudo COSIGN_X=1 cosign verify {_QUAY}:2", "console"),
        True,
    ),
    ("C bare verify inline", (_CONTAINER,), "", f"\nRun `cosign verify {_QUAY}:2`.\n", True),
    ("C bare verify in an indented block", (_CONTAINER,), "", f"\n\nCheck it:\n\n    cosign verify {_QUAY}:2\n", True),
    (
        "C option before verify",
        (_CONTAINER,),
        "",
        _fenced(_GOOD_VERIFY.replace("cosign verify", "cosign --verbose verify") + f" {_QUAY}:2"),
        True,
    ),
    ("C download sbom", (_CONTAINER,), "", _fenced(f"cosign download sbom {_QUAY}:2"), True),
    ("C verify-attestation", (_CONTAINER,), "", _fenced(f"cosign verify-attestation --type spdxjson {_QUAY}:2"), True),
    (
        "C quoted subcommand",
        (_CONTAINER,),
        "",
        _fenced(_GOOD_VERIFY.replace(" verify ", ' "verify" ') + f" {_QUAY}:2"),
        False,
    ),
    ("C quoted name", (_CONTAINER,), "", _fenced(f'co"sign" verify {_QUAY}:2'), True),
    ("C path to the binary", (_CONTAINER,), "", _fenced(f"/usr/local/bin/{_GOOD_VERIFY} {_QUAY}:2"), True),
    ("C limit: comment directly after a semicolon", (_CONTAINER,), "", _fenced("echo ready;# cosign verify"), True),
    (
        "C cosign in a parameter default after a semicolon",
        (_CONTAINER,),
        "",
        _fenced("echo ${some_var:-left;#$(cosign version)}"),
        True,
    ),
    ("C cosign after a semicolon", (_CONTAINER,), "", _fenced(f"echo ready;cosign verify {_QUAY}:2"), True),
    ("C trailing comment", (_CONTAINER,), "", _fenced(f"{_GOOD_VERIFY} {_QUAY}:2  # checks the signer"), False),
    ("C comment attached to the image", (_CONTAINER,), "", _fenced(f"{_GOOD_VERIFY} {_QUAY}:2#typo"), True),
    ("C piped into jq", (_CONTAINER,), "", _fenced(f"{_GOOD_VERIFY} {_QUAY}:2 | jq ."), True),
    ("C docker:// image", (_CONTAINER,), "", _fenced(f"{_GOOD_VERIFY} docker://{_QUAY}:2"), True),
    ("C unpublished image", (_CONTAINER,), "", _fenced(f"{_GOOD_VERIFY} registry.example.com/ubi9/ubi:9"), True),
    (
        "C ci.md verify of latest",
        (CI_SETUP_DOC,),
        "",
        _fenced(f"{_GOOD_VERIFY} ghcr.io/tomazb/acm-switchover:latest"),
        True,
    ),
    ("C GHCR digest", (_CONTAINER,), "", _fenced(f"{_GOOD_VERIFY} ghcr.io/tomazb/acm-switchover@sha256:{_HEX}"), False),
    (
        "C cosign container image",
        (_CONTAINER,),
        "",
        _fenced(f"podman run ghcr.io/sigstore/cosign/cosign:v2.5.2 verify {_QUAY}:2"),
        True,
    ),
    ("C limit: added flag", (_CONTAINER,), "", _fenced(f"{_GOOD_VERIFY} --output json {_QUAY}:2"), True),
    ("C limit: cosign named inline", (_CONTAINER,), "", "\nInstall `cosign` 2.0 or later.\n", True),
    ("C limit: running text", (_CONTAINER,), "", "\nFetch the SBOM with cosign download sbom.\n", False),
    ("C limit: raw HTML", (_CONTAINER,), "", f"\n\n<pre>cosign verify {_QUAY}:2</pre>\n", False),
    ("C limit: a name built by expansion", (_CONTAINER,), "", _fenced(f"co${{x}}sign verify {_QUAY}:2"), False),
]
_SIGNING_PROBES = [
    # (id, text to replace in container-build.yml, new text, rejected)
    ("B installer v4", "cosign-installer@v3", "cosign-installer@v4", True),
    ("B installer pinned to v3.9.1, harmless but trips", "cosign-installer@v3", "cosign-installer@v3.9.1", True),
    (
        "B cosign-release input",
        "cosign-installer@v3\n",
        "cosign-installer@v3\n        with:\n          cosign-release: v3.1.6\n",
        True,
    ),
    ("B new bundle format", "cosign sign --yes", "cosign sign --yes --new-bundle-format", True),
    ("B referrers mode", "cosign sign --yes", "cosign sign --yes --registry-referrers-mode=oci-1-1", True),
    ("B key", "cosign sign --yes", "cosign sign --yes --key env://COSIGN_KEY", True),
    (
        "B COSIGN_REPOSITORY",
        '      COSIGN_EXPERIMENTAL: "true"\n',
        '      COSIGN_EXPERIMENTAL: "true"\n          COSIGN_REPOSITORY: x\n',
        True,
    ),
    (
        "B COSIGN_REPOSITORY in the workflow env",
        "  GHCR_IMAGE_NAME: ${{ github.repository_owner }}/acm-switchover\n",
        "  GHCR_IMAGE_NAME: ${{ github.repository_owner }}/acm-switchover\n  COSIGN_REPOSITORY: x\n",
        True,
    ),
    (
        "B COSIGN_REPOSITORY in the job env",
        "    name: Build and Push Multi-Arch Container Image\n",
        "    name: Build and Push Multi-Arch Container Image\n    env:\n      COSIGN_REPOSITORY: x\n",
        True,
    ),
    (
        "B COSIGN_REPOSITORY exported in the script",
        "          set -euo pipefail\n          while IFS= read -r tag; do\n",
        "          set -euo pipefail\n          export COSIGN_REPOSITORY=x\n          while IFS= read -r tag; do\n",
        True,
    ),
    (
        "B second signing line",
        'cosign sign --yes "${tag}@${IMAGE_DIGEST}"\n',
        'cosign sign --yes "${tag}@${IMAGE_DIGEST}"\n            cosign sign --yes "${tag}"\n',
        True,
    ),
    (
        "B break after the first tag",
        'cosign sign --yes "${tag}@${IMAGE_DIGEST}"\n',
        'cosign sign --yes "${tag}@${IMAGE_DIGEST}"\n            break\n',
        True,
    ),
    ("B installer step gone", "uses: sigstore/cosign-installer@v3", "run: echo cosign", True),
    ("B id-token permission removed", "      id-token: write  # For cosign signing\n", "", True),
    ("B job renamed", "\n  build-and-push:\n", "\n  build:\n", True),
    ("B steps renamed", "- name: Install cosign", "- name: Install Cosign", False),
    (
        "B if on the signing step",
        "Sign container image\n        if: github",
        "Sign container image\n        if: false && github",
        True,
    ),
    (
        "B if on the installer step",
        "Install cosign\n        if: github",
        "Install cosign\n        if: false && github",
        True,
    ),
]


@pytest.mark.parametrize(
    ("documents", "old", "new", "rejected"), [pytest.param(*row[1:], id=row[0]) for row in _IMAGE_GUARD_PROBES]
)
def test_container_image_guard_probes(monkeypatch, documents, old, new, rejected):
    """Each probe from the #545 reviews, with the outcome the guard must give."""
    texts = {path: _read(path) for path in documents}
    for path in documents:
        assert old in texts[path], f"{path} no longer holds the probe's anchor {old!r}"
        texts[path] = texts[path].replace(old, new, 1) if old else texts[path] + new
    read = _read
    monkeypatch.setattr(sys.modules[__name__], "_read", lambda path: texts[path] if path in texts else read(path))
    try:
        _published_image_names()
    except AssertionError as error:  # the workflow no longer publishes what the documents describe
        problems = [str(error)]
    else:
        problems = _container_image_problems()
    assert bool(problems) is rejected, "\n".join(problems) or "the guard found nothing"


@pytest.mark.parametrize(("old", "new", "rejected"), [pytest.param(*row[1:], id=row[0]) for row in _SIGNING_PROBES])
def test_container_build_signing_probes(old, new, rejected):
    """Each change to the signing steps, with whether the cosign tripwire must fire."""
    workflow = _read(CONTAINER_BUILD_WORKFLOW)
    assert old in workflow, f"{CONTAINER_BUILD_WORKFLOW} no longer holds the probe's anchor {old!r}"
    assert bool(_signing_problem(workflow.replace(old, new, 1))) is rejected


_RELEASE_NOTES = "the generated release notes"
_RELEASE_DIGEST = "sha256:" + "0123456789abcdef" * 4
_STATE_TARGET = "/var/lib/acm-switchover"


def _render_release_notes(workflow_text: str, directory: Path) -> str:
    """Run the workflow's release-notes script as for tag v2.0.0 and return the file it writes."""
    workflow = yaml.safe_load(workflow_text)
    step = next(step for step in workflow["jobs"]["publish-release"]["steps"] if step.get("id") == "release-notes")
    env = {
        **os.environ,
        **workflow["env"],
        "GHCR_IMAGE_NAME": f"{UPSTREAM_REPOSITORY.split('/')[0]}/acm-switchover",
        "PRIMARY_TAG": "2.0.0",
        "IMAGE_DIGEST": _RELEASE_DIGEST,
    }
    subprocess.run(["bash", "-e", "-c", step["run"]], cwd=directory, env=env, check=True, capture_output=True)
    return (directory / "release-notes.md").read_text(encoding="utf-8")


def _release_notes_problems(notes: str) -> list[str]:
    """How the notes' digest and verification commands differ from what the documents describe."""
    problems: list[str] = []
    code, commands = _code(_RELEASE_NOTES, notes, problems)
    if _RELEASE_DIGEST not in [text for _, text in code]:
        problems.append("the notes do not name the image digest")
    found = [words for _, words in _cosign_commands(commands)]
    expected = [[*COSIGN_VERIFY, f"{name}:2.0.0"] for name in _published_image_names()]
    if found != expected:
        problems.append(f"the notes verify the image with {found}, not {expected}")
    return problems


def test_release_notes_verify_the_image_as_documented(tmp_path):
    """The generated notes carry the documented cosign command for both images, and the image digest (#573)."""
    problems = _release_notes_problems(_render_release_notes(_read(CONTAINER_BUILD_WORKFLOW), tmp_path))
    assert not problems, "\n".join(problems)


@pytest.mark.parametrize(
    ("old", "new", "reason"),
    [
        (
            "            --certificate-oidc-issuer https://token.actions.githubusercontent.com \\\\\n",
            "",
            "the notes verify",
        ),
        ("@refs/tags/v[0-9]+", "@refs/heads/main[0-9]*", "the notes verify"),
        ("            quay.io/${QUAY_IMAGE_NAME}:${PRIMARY_TAG}\n", "            quay.io/x\n", "the notes verify"),
        ("\\`${IMAGE_DIGEST}\\`", "in the workflow log", "do not name the image digest"),
    ],
    ids=["no-issuer", "other-identity", "other-image", "no-digest"],
)
def test_release_notes_guard_detects_changes(tmp_path, old, new, reason):
    """Each change to the release-notes script must make the guard name that change."""
    workflow = _read(CONTAINER_BUILD_WORKFLOW)
    assert old in workflow, f"{CONTAINER_BUILD_WORKFLOW} no longer holds the probe's anchor {old!r}"
    problems = _release_notes_problems(_render_release_notes(workflow.replace(old, new, 1), tmp_path))
    assert any(reason in problem for problem in problems), "\n".join(problems) or "the guard found nothing"


def _state_mount_problems(path: str, content: str, directory: Path) -> tuple[int, list[str]]:
    """(mounts checked, problems): run each command that mounts the state directory with a stub `podman`, from a
    directory whose path holds a space, and look at the volume arguments that podman receives."""
    problems: list[str] = []
    commands = _code(path, content, problems)[1]
    here = directory / "a b"
    log = directory / "podman.log"
    stub = directory / "bin" / "podman"
    if not here.exists():
        here.mkdir()
        stub.parent.mkdir()
        stub.write_text(f"#!/bin/bash\nprintf '%s\\0' \"$@\" > '{log}'\n", encoding="utf-8")
        stub.chmod(0o755)
    checked = 0
    for line, command in commands:
        if f"/state:{_STATE_TARGET}" not in command:
            continue
        checked += 1
        script = command
        if command.startswith("-v "):  # the option on its own
            script = f"podman run {command}"
        elif command.startswith("alias acm-switchover="):
            script = f"shopt -s expand_aliases\n{command}\nacm-switchover --help"
        log.write_text("", encoding="utf-8")
        env = {"PATH": str(stub.parent), "HOME": "/home/operator"}  # only the stub can run
        subprocess.run(["/bin/bash", "-c", script], cwd=here, env=env, check=False, capture_output=True)
        words = log.read_text(encoding="utf-8").split("\0")
        volumes = [value for option, value in zip(words, words[1:]) if option == "-v"]
        good = [
            value
            for value in volumes
            if value.startswith((f"{here}/state:{_STATE_TARGET}", f"./state:{_STATE_TARGET}"))
        ]
        if len(good) != 1:
            problems.append(f"{path}:{line}: `{command}` mounts {volumes} when the current path holds a space")
    prepared = [command for _, command in commands]
    if checked and not {"mkdir -p state", "chmod g+rwx state"} <= set(prepared):
        problems.append(f"{path}: mounts the state directory but does not say how to prepare it")
    return checked, problems


def test_state_mount_examples_survive_a_path_with_a_space(tmp_path):
    """Every state mount works when pasted into a directory whose path holds a space, once prepared (#573)."""
    texts = {path: _read(path) for path in (*OPERATOR_IMAGE_DOCS, CI_SETUP_DOC)}
    texts[_RELEASE_NOTES] = _render_release_notes(_read(CONTAINER_BUILD_WORKFLOW), tmp_path)
    results = {path: _state_mount_problems(path, content, tmp_path) for path, content in texts.items()}
    problems = [problem for _, found in results.values() for problem in found]
    assert not problems, "\n".join(problems)
    # container.md has ten and quickref.md five. The floor stops the guard passing while it reads nothing.
    assert sum(checked for checked, _ in results.values()) >= 15, results


@pytest.mark.parametrize(
    ("path", "old", "new", "reason"),
    [
        (_CONTAINER, '"$(pwd)/state:/var/lib/acm-switchover"', "$(pwd)/state:/var/lib/acm-switchover", "holds a space"),
        (
            _CONTAINER,
            '"$(pwd)/state:/var/lib/acm-switchover:Z"',
            "$(pwd)/state:/var/lib/acm-switchover:Z",
            "holds a space",
        ),
        (
            _QUICKREF,
            '`-v "$(pwd)/state:/var/lib/acm-switchover"`',
            "`-v $(pwd)/state:/var/lib/acm-switchover`",
            "holds a",
        ),
        (_QUICKREF, "chmod g+rwx state\n", "", "how to prepare it"),
        (
            _INSTALL,
            "acm-switchover:2 --help\n",
            "acm-switchover:2 --help\n-v ./state:/var/lib/acm-switchover\n",
            "how to",
        ),
    ],
    ids=["unquoted", "unquoted-selinux", "unquoted-table", "no-preparation", "mount-without-preparation"],
)
def test_state_mount_guard_detects_changes(tmp_path, path, old, new, reason):
    """Each change to a document must make the guard name that change."""
    content = _read(path)
    assert old in content, f"{path} no longer holds the probe's anchor {old!r}"
    problems = _state_mount_problems(path, content.replace(old, new, 1), tmp_path)[1]
    assert any(reason in problem for problem in problems), "\n".join(problems) or "the guard found nothing"


def test_state_mount_guard_reads_the_alias(tmp_path):
    """The quickref alias is one long quoted word, so an unquoted `$(pwd)` in it must be seen too (#573)."""
    before, alias, after = _read(_QUICKREF).partition("alias acm-switchover=")
    assert alias
    unquoted = after.replace('"$(pwd)/state:/var/lib/acm-switchover"', "$(pwd)/state:/var/lib/acm-switchover", 1)
    assert unquoted != after
    problems = _state_mount_problems(_QUICKREF, before + alias + unquoted, tmp_path)[1]
    assert len(problems) == 1 and "alias acm-switchover=" in problems[0], problems


def test_help_example_in_install_guide_mounts_no_state_directory():
    """`--help` needs no state, and podman refuses a bind mount whose source is missing (#573)."""
    commands = [command for _, command in _code(_INSTALL, _read(_INSTALL), [])[1]]
    help_runs = [command for command in commands if command.startswith("podman run") and command.endswith(" --help")]
    assert help_runs
    assert not [command for command in help_runs if _STATE_TARGET in command]


def test_custom_registry_section_names_only_workflow_settings():
    """The settings in ci.md's "Custom Image Registry" section must exist in container-build.yml (#573)."""
    section = _read(CI_SETUP_DOC).split("### Custom Image Registry\n", 1)[1].split("\n### ", 1)[0]
    workflow_text = _read(CONTAINER_BUILD_WORKFLOW)
    settings = {*yaml.safe_load(workflow_text)["env"], *re.findall(r"\bsecrets\.(\w+)", workflow_text)}
    code = " ".join(text for _, text in _code(CI_SETUP_DOC, section, [])[0])
    assert set(re.findall(r"\b[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+\b", code)) == settings


def test_container_documents_link_to_existing_repository_pages():
    """A GitHub URL below this repository needs a page name that GitHub has; `/docs` is a 404 (#573)."""
    pages = {"actions", "archive", "blob", "issues", "releases", "tree"}
    for path in (*OPERATOR_IMAGE_DOCS, CI_SETUP_DOC):
        found = set(re.findall(rf"https://github\.com/{UPSTREAM_REPOSITORY}/([\w-]+)", _read(path)))
        assert found <= pages, f"{path} links to {sorted(found - pages)} below the repository URL"


# Operator documents whose CLI examples must get past the argument parser (#543). Globs are
# relative to the repository root, and each must match at least one file.
CLI_EXAMPLE_DOCS = (
    "README.md",
    "docs/getting-started/*.md",
    "docs/operations/*.md",
    "docs/ACM_SWITCHOVER_RUNBOOK.md",
    ".claude/skills/operations/preflight-validation.skill.md",
)
# 85 examples on 2026-12-06. The floor stops the guard passing while it parses nothing.
CLI_EXAMPLE_MIN_CHECKED = 80

# Supported shapes. The guard reads only the command shapes these documents use (examples on 2026-12-06):
#
#   python acm_switchover.py ARGS                                   58
#   python3 acm_switchover.py ARGS                                   1
#   acm-switchover ARGS                                              2
#   podman run OPTIONS IMAGE ARGS, with an acm-switchover image     24
#
# Code blocks come from markdown-it-py (tests/markdown_code.py). In a block whose language is not `yaml`, a line
# that names the CLI is checked; or it is exempt, as a comment, one of _CLI_MENTION_LINES or _CLI_MENTION_COMMANDS,
# or a `podman run --entrypoint` whose arguments do not name the CLI; or it fails as unsupported.
#
# A command may be folded over lines with a trailing `\`, start with a `$ ` prompt and end with a `# comment`.
# Quotes are honoured. `<placeholder>` is one word, `...` stands for the switchover flags, and `$(pwd)` stays as
# text. An operator, a redirection, a subshell and any other `$(…)` or backtick are unsupported. Brace expansion,
# globs, `~` and `$'…'` are not expanded: they reach the parser as text.
#
# Variables: a line that is only `NAME=value`, `NAME="value"` or `NAME='value'` (literal text, possibly empty, and
# an optional `# comment`) sets NAME for the later commands in its block, where `$NAME` and `${NAME}` take the
# value. A command using NAME is unsupported once a later line in the block contains `NAME=` or `NAME+=` with no
# letter, digit, `_` or `-` before it, and so is any other `${…}` that mentions NAME. Any other `$NAME` stays as
# text. Other ways to set a variable are not seen, for example `read`, `unset`, `for NAME in`, `printf -v`,
# `getopts`, `select`, `mapfile`, `let`, `((NAME++))` or a sourced file, and neither is whether an assignment sits
# in a here-document or a conditional.

_NAMES_CLI = re.compile(r"acm_switchover\b|(?<![\w-])acm-switchover(?![\w-])")
_CLI_PLACEHOLDER = re.compile(r"<[A-Za-z](?:[\w -]*[A-Za-z0-9])?>")
_TRACKED_ASSIGNMENT = re.compile(
    r"""[ \t]*([A-Za-z_]\w*)=("[^"'$`\\]*"|'[^'"$`\\]*'|[^\s"'$`\\;&|<>()]*)(?:[ \t]+#.*)?[ \t]*"""
)
# `$NAME`, `${NAME}`, or any other `${…}`.
_VARIABLE_REFERENCE = re.compile(r"\$(?:(\w+)|\{(\w+)\}|\{[^}]*\})")
# Lines in these documents that name the CLI without running it, matched whole.
_CLI_MENTION_LINES = (
    "-v ./state:/var/lib/acm-switchover",
    "alias acm-switchover=podman run -it --rm \n  -v ~/.kube:/app/.kube:ro \n"
    '  -v "$(pwd)/state:/var/lib/acm-switchover" \n  quay.io/tomazborstnar/acm-switchover:2',
    "chmod +x acm_switchover.py",
    "sudo chmod +x /usr/local/bin/acm-switchover",
    "sudo cp acm_switchover.py /usr/local/bin/acm-switchover",
    "sudo rm /usr/local/bin/acm-switchover",
    "├── acm_switchover.py",
)
# Commands in these documents that name the CLI and cannot run it: a command and its subcommand, any arguments.
_CLI_MENTION_COMMANDS = (
    "cosign download sbom ",
    "cosign verify ",
    "docker build ",
    "kubectl config set-context ",
    "kubectl config set-credentials ",
    "kubectl create token ",
    "kubectl get ",
    "podman build ",
    "podman pull ",
    "python3 -m py_compile ",
)
_EXEMPT = "exempt"
_UNSUPPORTED = (
    "unsupported syntax: use a supported shape (listed under CLI_EXAMPLE_DOCS in "
    "tests/test_documentation_guardrails.py), or add a line that does not run the CLI to _CLI_MENTION_LINES"
)
# What an abbreviated example (`acm_switchover.py ... --flag`) stands for.
_ELLIPSIS_SWITCHOVER_ARGS = (
    "--primary-context",
    "primary-hub",
    "--secondary-context",
    "secondary-hub",
    "--method",
    "passive",
    "--old-hub-action",
    "secondary",
)


def _logical_lines(first_line: int, lines: tuple[str, ...]) -> list[tuple[int, str]]:
    """Join a line that ends in an odd number of `\\` to the next, keeping the line number where each command starts.

    The backslash is dropped and a newline marks the join, which _command_words removes. As in a shell, a
    whole-line comment does not continue, and a backslash followed by spaces is not a continuation.
    """
    logical: list[tuple[int, str]] = []
    pending: list[str] = []
    start = first_line
    for offset, line in enumerate(lines):
        if not pending:
            start = first_line + offset
        if (len(line) - len(line.rstrip("\\"))) % 2 and not line.lstrip().startswith("#"):
            pending.append(line[:-1])
            continue
        logical.append((start, "\n".join([*pending, line])))
        pending = []
    if pending:
        logical.append((start, "\n".join(pending)))
    return logical


def _command_words(line: str, variables: dict[str, str | None]) -> list[str] | None:
    """The words a shell splits `line` into, without a trailing `# comment`, with tracked variables set.

    None for shell syntax the guard does not read: an operator, redirection, subshell, `$(…)` other than `$(pwd)`
    or backtick outside single quotes, an unclosed quote, a comment that a continuation runs past, or a tracked
    variable that may have changed (its value is None) or appears in a `${…}` other than `${NAME}`. Brace
    expansion, globs, `~` and `$'…'` are not expanded; they stay as text.
    """
    quote = ""
    word_start = True  # a `#` here starts a comment
    index = 0
    while index < len(line):
        char = line[index]
        reference = _VARIABLE_REFERENCE.match(line, index) if char == "$" and quote != "'" else None
        if reference and variables.keys() & set(re.findall(r"\w+", reference.group(0))):
            value = variables.get(reference.group(1) or reference.group(2) or "")
            if value is None:
                return None
            line = line[:index] + value + line[reference.end() :]
            index += len(value)
            word_start = False
            continue
        if quote == "'":
            quote = "" if char == "'" else quote
        elif char == "\n":  # a continuation: the shell joins the lines with nothing between them
            line = line[:index] + line[index + 1 :]
            continue
        elif line.startswith("$(pwd)", index):
            index += len("$(pwd)") - 1
        elif line.startswith("$(", index) or char == "`":
            return None
        elif char == "\\":
            index += 1
        elif quote:
            quote = "" if char == quote else quote
        elif char in "'\"":
            quote = char
        elif char == "#" and word_start:
            if "\n" in line[index:]:
                return None
            line = line[:index]
            break
        elif char in "|&;<>()":
            return None
        word_start = not quote and char in " \t"
        index += 1
    try:
        return shlex.split(line)
    except ValueError:
        return None


def _classify_cli_line(line: str, variables: dict[str, str | None]) -> list[str] | str:
    """The parser argv of a supported call; _EXEMPT for a comment, a mention, or a `podman run --entrypoint` whose
    arguments do not name the CLI; otherwise _UNSUPPORTED."""
    placeholders = _CLI_PLACEHOLDER.sub(lambda m: "-".join(re.findall(r"[A-Za-z0-9]+", m.group(0))), line)
    words = _command_words(placeholders, variables)
    if words is None:
        return _UNSUPPORTED
    joined = " ".join(words)
    if not words or joined in _CLI_MENTION_LINES or (joined + " ").startswith(_CLI_MENTION_COMMANDS):
        return _EXEMPT
    if words[0] == "$":
        words = words[1:]
    if words[:2] in (["python", "acm_switchover.py"], ["python3", "acm_switchover.py"]):
        args = words[2:]
    elif words[:1] == ["acm-switchover"]:
        args = words[1:]
    elif words[:2] == ["podman", "run"] and (invocation := _extract_container_run_invocation(words)):
        if invocation[0]:  # --entrypoint runs another program in the image, unless its arguments name the CLI
            return _UNSUPPORTED if _NAMES_CLI.search(" ".join(invocation[1])) else _EXEMPT
        args = invocation[1]
    else:
        return _UNSUPPORTED
    return [arg for word in args for arg in (_ELLIPSIS_SWITCHOVER_ARGS if word == "..." else (word,))]


def _extract_cli_examples(content: str) -> list[tuple[int, str, list[str] | str]]:
    """(line, command, outcome) for each line in a code block that names the CLI, in document order.

    The outcome is the parser argv, _EXEMPT or _UNSUPPORTED.
    """
    examples: list[tuple[int, str, list[str] | str]] = []
    for block in code_blocks(content):
        if (block.info or "").split()[:1] == ["yaml"]:  # data, not shell commands
            continue
        variables: dict[str, str | None] = {}  # tracked name -> value, or None once it may have changed
        for line_number, line in _logical_lines(block.line, block.lines):
            for name in variables:
                if re.search(rf"(?<![\w-]){name}\+?=", line):
                    variables[name] = None
            assignment = _TRACKED_ASSIGNMENT.fullmatch(line)
            if assignment and assignment.group(1) not in variables:
                variables[assignment.group(1)] = assignment.group(2).strip("\"'")
            if _NAMES_CLI.search(line):
                examples.append((line_number, " ".join(line.split()), _classify_cli_line(line, variables)))
    return examples


def _cli_example_failures(
    relative: str, content: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> tuple[int, list[str]]:
    """(examples checked, failures) for one document.

    Parser only: no input validation, kubeconfig or cluster. `--help` passes; any other exit fails with the
    example's file, line and argparse's message, and so does an unsupported line.
    """
    checked = 0
    failures: list[str] = []
    for line_number, command, outcome in _extract_cli_examples(content):
        if outcome == _EXEMPT:
            continue
        if outcome == _UNSUPPORTED:
            failures.append(f"{relative}:{line_number}: {command}\n    {_UNSUPPORTED}")
            continue
        checked += 1
        monkeypatch.setattr(sys, "argv", ["acm_switchover.py", *outcome])
        try:
            acm_switchover.parse_args()
        except SystemExit as exc:
            if exc.code != 0:
                errors = [line for line in capsys.readouterr().err.splitlines() if line.strip()]
                message = errors[-1] if errors else f"exit {exc.code}"
                failures.append(f"{relative}:{line_number}: {command}\n    {message}")
    return checked, failures


def _bash_block(*lines: str) -> str:
    """A `bash` fence around `lines`; the first of them is line 2."""
    return "\n".join(["```bash", *lines, "```"])


_METHOD_CALL = 'python acm_switchover.py --method "$METHOD"'
_METHOD_AS_TEXT = ["--method", "$METHOD"]

# Every probe from the #543 reviews, with the outcome the guard gives it: parser argv (checked), _EXEMPT,
# _UNSUPPORTED, or nothing.
_CLI_PROBES = [
    # Supported shapes and the features the documents use.
    pytest.param(_bash_block("python acm_switchover.py --help"), [(2, ["--help"])], id="python"),
    pytest.param(_bash_block("$ python3 acm_switchover.py --help"), [(2, ["--help"])], id="python3-after-prompt"),
    pytest.param(_bash_block("acm-switchover --help"), [(2, ["--help"])], id="installed-command"),
    pytest.param(
        _bash_block(
            "podman run -it --rm -v $(pwd)/state:/var/lib/acm-switchover quay.io/x/acm-switchover:latest --help"
        ),
        [(2, ["--help"])],
        id="container-run",
    ),
    pytest.param(
        _bash_block("python acm_switchover.py --validate-only \\", "  --primary-context <primary hub>  # a comment"),
        [(2, ["--validate-only", "--primary-context", "primary-hub"])],
        id="continuation-placeholder-comment",
    ),
    pytest.param(
        _bash_block("python acm_switchover.py ... --argocd-manage"),
        [(2, [*_ELLIPSIS_SWITCHOVER_ARGS, "--argocd-manage"])],
        id="ellipsis",
    ),
    # A code block is read wherever markdown-it-py finds it.
    pytest.param("1. Step:\n   ```bash\n   acm-switchover --help\n   ```", [(3, ["--help"])], id="fence-in-list-item"),
    pytest.param("- ```bash\n  acm-switchover --help\n  ```", [(2, ["--help"])], id="fence-after-list-marker"),
    pytest.param(  # the runbook, which D2 adds, uses blockquote fences
        "> ```bash\n> python acm_switchover.py --help\n> ```", [(2, ["--help"])], id="blockquote-fence"
    ),
    pytest.param("~~~\nacm-switchover --help\n~~~", [(2, ["--help"])], id="tilde-fence"),
    pytest.param("Run:\n\n    python acm_switchover.py --bogus\n", [(3, ["--bogus"])], id="indented-block"),
    pytest.param("```yml\npython acm_switchover.py --help\n```", [(2, ["--help"])], id="yml-fence"),
    pytest.param(_bash_block("sudo cp acm_switchover.py /usr/local/bin/acm-switchover"), [(2, _EXEMPT)], id="mention"),
    pytest.param(
        _bash_block("podman run --rm --entrypoint id acm-switchover:latest"), [(2, _EXEMPT)], id="other-entrypoint"
    ),
    pytest.param(_bash_block("# python acm_switchover.py --bogus"), [(2, _EXEMPT)], id="commented-out-command"),
    pytest.param("```yaml\n- name: acm-switchover\n```", [], id="yaml-fence"),
    # Quoted arguments stay arguments.
    pytest.param(
        _bash_block("python acm_switchover.py --decommission --primary-context a '|' --misspelled"),
        [(2, ["--decommission", "--primary-context", "a", "|", "--misspelled"])],
        id="quoted-pipe-argument",
    ),
    pytest.param(
        _bash_block("python acm_switchover.py --method=passive#typo"),
        [(2, ["--method=passive#typo"])],
        id="hash-inside-a-word",
    ),
    pytest.param(
        _bash_block('python acm_switchover.py --reason "a | b"'), [(2, ["--reason", "a | b"])], id="quoted-pipe-value"
    ),
    pytest.param(
        _bash_block('python acm_switchover.py --reason "a \\"" | tee run.log'),
        [(2, _UNSUPPORTED)],
        id="escaped-quote-then-pipe",
    ),
    # Variables: a literal assignment alone on its line sets the name for later commands in its block.
    pytest.param(
        _bash_block('METHOD="passive"  # Options: passive, full', _METHOD_CALL),
        [(3, ["--method", "passive"])],
        id="tracked-assignment",
    ),
    pytest.param(_bash_block('METHOD="invalid"', _METHOD_CALL), [(3, ["--method", "invalid"])], id="tracked-invalid"),
    pytest.param(
        _bash_block(
            "METHOD='full'", "ACTION=none", "python acm_switchover.py --method $METHOD --old-hub-action ${ACTION}"
        ),
        [(4, ["--method", "full", "--old-hub-action", "none"])],
        id="tracked-quote-forms",
    ),
    pytest.param(
        _bash_block('PRIMARY="prod hub"', 'python acm_switchover.py --primary-context "$PRIMARY" -c $PRIMARY'),
        [(3, ["--primary-context", "prod hub", "-c", "prod", "hub"])],
        id="tracked-value-with-a-space",
    ),
    pytest.param(
        _bash_block("METHOD=passive", "python acm_switchover.py --method '$METHOD'"),
        [(3, _METHOD_AS_TEXT)],
        id="single-quoted-reference",
    ),
    pytest.param(
        _bash_block("METHOD=passive", _METHOD_CALL, "METHOD=full", _METHOD_CALL),
        [(3, ["--method", "passive"]), (5, _UNSUPPORTED)],
        id="reassignment",
    ),
    pytest.param(
        _bash_block('METHOD="invalid"', _METHOD_CALL, 'METHOD="passive"'),
        [(3, ["--method", "invalid"])],
        id="reassignment-after-the-call",
    ),
    pytest.param(
        _bash_block("METHOD=passive", "METHOD=$(pick a method)", _METHOD_CALL),
        [(4, _UNSUPPORTED)],
        id="substituted-reassignment",
    ),
    pytest.param(
        _bash_block("METHOD=passive", "export METHOD=full", _METHOD_CALL),
        [(4, _UNSUPPORTED)],
        id="export-after-tracked",
    ),
    pytest.param(
        _bash_block("METHOD=pass", "METHOD+=ive", _METHOD_CALL), [(4, _UNSUPPORTED)], id="append-after-tracked"
    ),
    pytest.param(
        _bash_block("METHOD=passive", 'python acm_switchover.py --method "${METHOD:-passive}"'),
        [(3, _UNSUPPORTED)],
        id="default-expansion-of-a-tracked-name",
    ),
    pytest.param(
        _bash_block("PRIMARY=", 'python acm_switchover.py --primary-context "$PRIMARY"'),
        [(3, ["--primary-context", ""])],
        id="empty-assignment",
    ),
    pytest.param(
        _bash_block('method="passive"', 'python acm_switchover.py --method="$method"'),
        [(3, ["--method=passive"])],
        id="option-spelled-like-the-name",
    ),
    pytest.param(
        _bash_block("METHOD=passive", 'python acm_switchover.py --method "${#METHOD}"'),
        [(3, _UNSUPPORTED)],
        id="length-of-a-tracked-name",
    ),
    pytest.param(
        _bash_block("METHOD=passive", 'python acm_switchover.py --method "${!METHOD}"'),
        [(3, _UNSUPPORTED)],
        id="indirect-tracked-name",
    ),
    pytest.param(_bash_block(f"METHOD=invalid; {_METHOD_CALL}"), [(2, _UNSUPPORTED)], id="assignment-on-the-call-line"),
    pytest.param(_bash_block(f"METHOD=passive && {_METHOD_CALL}"), [(2, _UNSUPPORTED)], id="assignment-and-call"),
    # A name no literal assignment line sets stays as text.
    pytest.param(
        _bash_block('python acm_switchover.py --primary-context "$PRIMARY"'),
        [(2, ["--primary-context", "$PRIMARY"])],
        id="untracked-name",
    ),
    pytest.param(
        _bash_block("METHOD=passive") + "\n" + _bash_block(_METHOD_CALL),
        [(5, _METHOD_AS_TEXT)],
        id="assignment-in-another-block",
    ),
    pytest.param(_bash_block("export METHOD=passive", _METHOD_CALL), [(3, _METHOD_AS_TEXT)], id="export"),
    pytest.param(
        _bash_block('METHOD="$DEFAULT_METHOD"', _METHOD_CALL), [(3, _METHOD_AS_TEXT)], id="double-quoted-dollar"
    ),
    pytest.param(_bash_block('METHOD="`pick`"', _METHOD_CALL), [(3, _METHOD_AS_TEXT)], id="double-quoted-backtick"),
    pytest.param(_bash_block('METHOD="pass\\ive"', _METHOD_CALL), [(3, _METHOD_AS_TEXT)], id="double-quoted-backslash"),
    pytest.param(
        _bash_block("METHOD=$(printf invalid)", _METHOD_CALL), [(3, _METHOD_AS_TEXT)], id="substituted-assignment"
    ),
    pytest.param(
        _bash_block("if true; then METHOD=invalid; fi", _METHOD_CALL),
        [(3, _METHOD_AS_TEXT)],
        id="assignment-after-then",
    ),
    pytest.param(
        _bash_block("echo ok; METHOD=invalid", _METHOD_CALL), [(3, _METHOD_AS_TEXT)], id="assignment-after-a-command"
    ),
    pytest.param(_bash_block("$ METHOD=invalid", _METHOD_CALL), [(3, _METHOD_AS_TEXT)], id="assignment-after-a-prompt"),
    pytest.param(
        _bash_block('python acm_switchover.py --method "${METHOD:-passive}"'),
        [(2, ["--method", "${METHOD:-passive}"])],
        id="default-expansion",
    ),
    # Limits, stated in the header: these are not seen.
    pytest.param(
        _bash_block("cat <<EOF", "METHOD=invalid", "EOF", _METHOD_CALL),
        [(5, ["--method", "invalid"])],
        id="assignment-in-a-here-document",
    ),
    pytest.param(
        _bash_block("METHOD=passive", "unset METHOD", _METHOD_CALL), [(4, ["--method", "passive"])], id="unset"
    ),
    # Every other way to run the CLI fails as unsupported.
    pytest.param(_bash_block("oc exec pod -- python acm_switchover.py --help"), [(2, _UNSUPPORTED)], id="oc-exec"),
    pytest.param(
        _bash_block('kubectl get pods -n "$(python acm_switchover.py --bogus)"'),
        [(2, _UNSUPPORTED)],
        id="quoted-command-substitution",
    ),
    pytest.param(
        _bash_block('kubectl get pods -n "`python acm_switchover.py --bogus`"'),
        [(2, _UNSUPPORTED)],
        id="quoted-backtick-substitution",
    ),
    pytest.param(
        _bash_block('podman build --build-arg V="$(date)" -t acm-switchover:latest .'),
        [(2, _UNSUPPORTED)],
        id="substitution-in-a-mention",
    ),
    pytest.param(
        _bash_block('python acm_switchover.py --primary-context "$(echo a)"'),
        [(2, _UNSUPPORTED)],
        id="quoted-substitution-argument",
    ),
    pytest.param(
        _bash_block("python acm_switchover.py --state-file $(mktemp)"),
        [(2, _UNSUPPORTED)],
        id="unquoted-command-substitution",
    ),
    pytest.param(
        _bash_block("python acm_switchover.py --state-file `mktemp`"), [(2, _UNSUPPORTED)], id="backtick-substitution"
    ),
    pytest.param(
        _bash_block(
            "podman run --entrypoint python3.12 quay.io/x/acm-switchover:latest /app/acm_switchover.py --bogus"
        ),
        [(2, _UNSUPPORTED)],
        id="entrypoint-runs-the-cli",
    ),
    pytest.param(_bash_block("python acm_switchover.py --help &"), [(2, _UNSUPPORTED)], id="background"),
    pytest.param(_bash_block("python acm_switchover.py --help <in.txt"), [(2, _UNSUPPORTED)], id="input-redirection"),
    pytest.param(_bash_block("python acm_switchover.py --help >run.log"), [(2, _UNSUPPORTED)], id="output-redirection"),
    pytest.param(
        _bash_block("python acm_switchover.py --primary-context (hub"), [(2, _UNSUPPORTED)], id="opening-parenthesis"
    ),
    pytest.param(
        _bash_block("python acm_switchover.py --primary-context hub)"), [(2, _UNSUPPORTED)], id="closing-parenthesis"
    ),
    pytest.param(
        _bash_block("podman --log-level warning run acm-switchover:latest --help"),
        [(2, _UNSUPPORTED)],
        id="podman-global-option",
    ),
    pytest.param(_bash_block("docker compose run acm-switchover --help"), [(2, _UNSUPPORTED)], id="docker-compose"),
    pytest.param(_bash_block("docker run --rm acm-switchover:latest --help"), [(2, _UNSUPPORTED)], id="docker-run"),
    pytest.param(_bash_block("nice ./acm-switchover --help"), [(2, _UNSUPPORTED)], id="nice-path-qualified"),
    pytest.param(_bash_block("nice -n 5 python acm_switchover.py --help"), [(2, _UNSUPPORTED)], id="nice"),
    pytest.param(_bash_block("nohup python acm_switchover.py --help"), [(2, _UNSUPPORTED)], id="nohup"),
    pytest.param(_bash_block("(acm-switchover --help)"), [(2, _UNSUPPORTED)], id="subshell"),
    pytest.param(_bash_block("OUT=$(acm-switchover --help)"), [(2, _UNSUPPORTED)], id="command-substitution"),
    pytest.param(
        _bash_block("KUBECONFIG=~/.kube/config python acm_switchover.py --help"),
        [(2, _UNSUPPORTED)],
        id="environment-prefix",
    ),
    pytest.param(_bash_block("sudo python acm_switchover.py --help"), [(2, _UNSUPPORTED)], id="sudo-python"),
    pytest.param(_bash_block("env FOO=1 time python acm_switchover.py --help"), [(2, _UNSUPPORTED)], id="env-and-time"),
    pytest.param(_bash_block("uv run python acm_switchover.py --help"), [(2, _UNSUPPORTED)], id="uv-run"),
    pytest.param(
        _bash_block("uv run --quiet --no-project python acm_switchover.py --help"),
        [(2, _UNSUPPORTED)],
        id="uv-run-with-options",
    ),
    pytest.param(_bash_block("python -u acm_switchover.py --help"), [(2, _UNSUPPORTED)], id="python-option"),
    pytest.param(_bash_block("python3.12 acm_switchover.py --help"), [(2, _UNSUPPORTED)], id="versioned-python"),
    pytest.param(_bash_block("python -m acm_switchover --help"), [(2, _UNSUPPORTED)], id="python-module"),
    pytest.param(_bash_block("./acm_switchover.py --help"), [(2, _UNSUPPORTED)], id="relative-script"),
    pytest.param(_bash_block("/opt/x/acm_switchover.py --help"), [(2, _UNSUPPORTED)], id="absolute-script"),
    pytest.param(_bash_block("/usr/local/bin/acm-switchover --help"), [(2, _UNSUPPORTED)], id="absolute-command"),
    pytest.param(_bash_block("cd /opt/x && python acm_switchover.py --help"), [(2, _UNSUPPORTED)], id="cd-and-call"),
    pytest.param(_bash_block("python acm_switchover.py --help | tee run.log"), [(2, _UNSUPPORTED)], id="pipe-to-tee"),
    pytest.param(
        _bash_block("python acm_switchover.py --help >run.log 2>&1"), [(2, _UNSUPPORTED)], id="redirect-output"
    ),
    pytest.param(_bash_block("python acm_switchover.py --help|tee run.log"), [(2, _UNSUPPORTED)], id="tight-pipe"),
    pytest.param(_bash_block("python acm_switchover.py --help;echo done"), [(2, _UNSUPPORTED)], id="tight-semicolon"),
    pytest.param(
        _bash_block("python acm_switchover.py --help <in.txt >out.txt"),
        [(2, _UNSUPPORTED)],
        id="redirection-not-placeholder",
    ),
    pytest.param(
        _bash_block("IMAGE=quay.io/x/acm-switchover:latest", 'podman run --rm "${IMAGE}" --validate-only'),
        [(2, _UNSUPPORTED)],
        id="image-in-a-variable",
    ),
    pytest.param(
        _bash_block('CMD="python acm_switchover.py"', "$CMD --help"), [(2, _UNSUPPORTED)], id="command-in-a-variable"
    ),
    # Lines that name the CLI without running it, other than _CLI_MENTION_LINES and _CLI_MENTION_COMMANDS, fail too.
    pytest.param(
        _bash_block("sudo cp acm_switchover.py /usr/local/bin/acm-switchover --bogus"),
        [(2, _UNSUPPORTED)],
        id="mention-line-with-more-words",
    ),
    pytest.param(_bash_block("chmod +x acm_switchover.py other"), [(2, _UNSUPPORTED)], id="mention-line-with-a-file"),
    pytest.param(
        _bash_block("-v ./state:/var/lib/acm-switchover \\", "  quay.io/x/acm-switchover:latest --bogus"),
        [(2, _UNSUPPORTED)],
        id="mention-line-continued",
    ),
    pytest.param(
        _bash_block('echo "Installed at /usr/local/bin/acm-switchover"'), [(2, _UNSUPPORTED)], id="echo-mention"
    ),
    pytest.param(_bash_block("if [ -x acm_switchover.py ]; then echo ok; fi"), [(2, _UNSUPPORTED)], id="if-statement"),
    pytest.param(
        _bash_block('for script in acm_switchover.py; do echo "$script"; done'), [(2, _UNSUPPORTED)], id="for-loop"
    ),
    pytest.param(_bash_block("which acm-switchover"), [(2, _UNSUPPORTED)], id="which"),
    pytest.param(_bash_block("ls -l acm_switchover.py"), [(2, _UNSUPPORTED)], id="ls"),
    pytest.param("```text\nIt's what acm-switchover prints\n```", [(2, _UNSUPPORTED)], id="prose-in-text-fence"),
    pytest.param(
        "```console\nserviceaccount/acm-switchover created\n```", [(2, _UNSUPPORTED)], id="output-in-console-fence"
    ),
    pytest.param("```output\nDone: acm-switchover exited 0\n```", [(2, _UNSUPPORTED)], id="output-fence"),
    pytest.param("```yaml\ncommand: [nice, python, acm_switchover.py, --help]\n```", [], id="wrapper-in-yaml"),
    # Line folding and quoting faults.
    pytest.param(
        _bash_block('nice python acm_switchover.py --reason "unbalanced'),
        [(2, _UNSUPPORTED)],
        id="unsplittable-wrapped-call",
    ),
    pytest.param(
        _bash_block('python acm_switchover.py --reason "unbalanced'), [(2, _UNSUPPORTED)], id="unbalanced-quote"
    ),
    pytest.param(
        _bash_block("# set up \\", "python acm_switchover.py --help"),
        [(3, ["--help"])],
        id="comment-ending-in-backslash",
    ),
    pytest.param(
        _bash_block("python acm_switchover.py --help  # note \\", "  --bogus"),
        [(2, _UNSUPPORTED)],
        id="trailing-comment-ending-in-backslash",
    ),
    pytest.param(
        _bash_block("python acm_switchover.py --validate-only \\  ", "  --method passive"),
        [(2, ["--validate-only", " "])],
        id="backslash-then-spaces",
    ),
    pytest.param(
        _bash_block("python acm_switchover.py --meth\\", "od passive"),
        [(2, ["--method", "passive"])],
        id="continuation-joins-a-word",
    ),
    pytest.param(
        _bash_block("python acm_switchover.py --method=passive\\", "#typo"),
        [(2, ["--method=passive#typo"])],
        id="continuation-into-a-hash",
    ),
    pytest.param(
        _bash_block("python acm_switchover.py --old-hub-action old-hub\\ #suffix --bogus"),
        [(2, ["--old-hub-action", "old-hub #suffix", "--bogus"])],
        id="escaped-space-before-a-hash",
    ),
    pytest.param(
        _bash_block("python acm_switchover.py --reason a\\\\", "python acm_switchover.py --bogus"),
        [(2, ["--reason", "a\\"]), (3, ["--bogus"])],
        id="escaped-backslash-does-not-continue",
    ),
    pytest.param(
        _bash_block("python acm_switchover.py --help \\"), [(2, ["--help"])], id="continuation-on-the-last-line"
    ),
    # Not read: a line outside a code block, and a line that names another image.
    pytest.param("python acm_switchover.py --bogus", [], id="outside-a-fence"),
    pytest.param(
        _bash_block("podman run --rm quay.io/x/acm-switchover-dev:latest --bogus"), [], id="similar-image-name"
    ),
]


@pytest.mark.parametrize(("markdown", "expected"), _CLI_PROBES)
def test_cli_example_reader_outcomes(markdown: str, expected: list[tuple[int, list[str] | str]]):
    """Each line that names the CLI is checked, exempt or unsupported, never skipped (#543)."""
    assert [(line, outcome) for line, _command, outcome in _extract_cli_examples(markdown)] == expected


def test_cli_example_failures_name_each_failing_example(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
):
    """`--help`, a complete command and a mention pass; each failing line is reported once, with the reason.

    A command that uses a tracked variable is reported as the document shows it; a folded one on one line.
    """
    valid = "python acm_switchover.py --validate-only --primary-context a --secondary-context b --method passive"
    markdown = _bash_block(
        "python acm_switchover.py --help",
        f"{valid} --old-hub-action secondary",
        valid,  # 4: --old-hub-action missing
        "nice python acm_switchover.py --help",  # 5
        "sudo cp acm_switchover.py /usr/local/bin/acm-switchover",
        'METHOD="invalid"  # Options: passive, full',
        f"{_METHOD_CALL} --old-hub-action secondary",  # 8: the tracked value is not a choice
        "python acm_switchover.py --validate-only \\",  # 9: folded, reported on one line
        "  --method passive",
    )

    checked, failures = _cli_example_failures("doc.md", markdown, monkeypatch, capsys)
    # argparse prints the choices bare on some Python releases (3.12.16 does) and quoted on others, so the
    # quotes inside the list of choices are dropped before the comparison.
    failures = [
        re.sub(r"\(choose from [^)]*\)", lambda choices: choices.group(0).replace("'", ""), failure)
        for failure in failures
    ]

    assert checked == 5
    assert failures == [
        f"doc.md:4: {valid}\n    acm_switchover.py: error: the following arguments are required: --old-hub-action",
        f"doc.md:5: nice python acm_switchover.py --help\n    {_UNSUPPORTED}",
        f"doc.md:8: {_METHOD_CALL} --old-hub-action secondary\n"
        "    acm_switchover.py: error: argument --method: invalid choice: 'invalid' (choose from passive, full)",
        "doc.md:9: python acm_switchover.py --validate-only --method passive\n"
        "    acm_switchover.py: error: the following arguments are required: --primary-context, --old-hub-action",
    ]


def test_operator_doc_cli_examples_parse(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]):
    """Every CLI example an operator copies from these documents gets past the argument parser (#543).

    Container examples are also parsed by the container test above, which keeps its own checks.
    """
    failures: list[str] = []
    checked = 0
    for pattern in CLI_EXAMPLE_DOCS:
        paths = sorted(REPO_ROOT.glob(pattern))
        assert paths, f"CLI_EXAMPLE_DOCS entry {pattern!r} matches no file"
        for path in paths:
            relative = path.relative_to(REPO_ROOT).as_posix()
            doc_checked, doc_failures = _cli_example_failures(
                relative, path.read_text(encoding="utf-8"), monkeypatch, capsys
            )
            checked += doc_checked
            failures += doc_failures

    assert not failures, f"{len(failures)} documented CLI example(s) fail to parse:\n" + "\n".join(failures)
    assert checked >= CLI_EXAMPLE_MIN_CHECKED, (
        f"only {checked} CLI examples were checked in {CLI_EXAMPLE_DOCS}; expected at least "
        f"{CLI_EXAMPLE_MIN_CHECKED}. The guard must not pass while it checks nothing."
    )
