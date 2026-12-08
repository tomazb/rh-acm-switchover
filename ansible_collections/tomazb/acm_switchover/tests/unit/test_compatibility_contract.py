"""Guardrail tests for the collection compatibility contract (issue #244).

The supported combination of ``ansible-core``, ``kubernetes.core``, and Python is
declared in ``docs/compatibility.md``. This module is the executable form of that
document: it holds the policy once, in the constants below, and asserts that the
collection metadata, the execution-environment build input, the CI matrix, and
the document itself all agree with it.

Every constant here must change together with ``docs/compatibility.md``. A change
to one surface alone is the failure mode these tests exist to catch.
"""

import os
import re
from pathlib import Path

import pytest
import yaml
from packaging.specifiers import SpecifierSet
from packaging.version import Version

REPO_ROOT = Path(__file__).resolve().parents[5]
COLLECTION_ROOT = REPO_ROOT / "ansible_collections" / "tomazb" / "acm_switchover"
WORKFLOW_PATH = REPO_ROOT / ".github" / "workflows" / "ansible-collection-foundation.yml"
COMPATIBILITY_DOC = COLLECTION_ROOT / "docs" / "compatibility.md"

# --- Policy: the single in-code statement of the supported matrix. -----------

REQUIRES_ANSIBLE = ">=2.16.0,<2.22"
KUBERNETES_CORE_CONSTRAINT = ">=6.0.0,<7.0.0"

# Lane name -> (pip specifier used by CI, representative version, control-node Python).
LANES = {
    "min": ("2.16.*", "2.16.0", "3.11"),
    "current": ("2.21.*", "2.21.0", "3.12"),
    "newest-python": ("2.21.*", "2.21.0", "3.14"),
}

# Versions that must be outside the supported range, one on each side of it.
UNSUPPORTED_CORE_VERSIONS = ("2.15.13", "2.22.0")

# The collection workflow must run pre-merge and on the integration branch.
REQUIRED_PUSH_BRANCHES = {"main", "ansible", "release-2.0"}

# Unmaintained since 2022; its stable-2.15-latest tag never existed.
ABANDONED_EE_BASE_IMAGE = "ansible/ansible-runner"

# The EE base (UBI 9) defaults to Python 3.9, which is below every supported
# core's floor, so the definition must select an interpreter explicitly. 3.12 is
# the only version supported by every core in REQUIRES_ANSIBLE.
EE_PYTHON_VERSION = "3.12"


def _load_yaml(path: Path) -> dict:
    return yaml.safe_load(path.read_text())


def _workflow_triggers(workflow: dict) -> dict:
    """Return the workflow's trigger mapping.

    PyYAML resolves the bare ``on:`` key to the boolean ``True`` under YAML 1.1,
    so both spellings have to be accepted.
    """
    triggers = workflow.get("on", workflow.get(True))
    assert isinstance(triggers, dict), "workflow triggers should parse as a mapping"
    return triggers


def _workflow_lanes(workflow: dict) -> dict:
    entries = workflow["jobs"]["foundation"]["strategy"]["matrix"]["include"]
    return {entry["lane"]: entry for entry in entries}


def test_runtime_yml_declares_the_policy_range():
    data = _load_yaml(COLLECTION_ROOT / "meta" / "runtime.yml")

    assert data["requires_ansible"] == REQUIRES_ANSIBLE


def test_requires_ansible_admits_every_lane_and_excludes_unsupported_cores():
    specifier = SpecifierSet(REQUIRES_ANSIBLE)

    mismatches = []
    for lane, (_pip_specifier, representative, _python) in LANES.items():
        if Version(representative) not in specifier:
            mismatches.append(f"lane {lane}: {representative} is not admitted by {REQUIRES_ANSIBLE}")
    for version in UNSUPPORTED_CORE_VERSIONS:
        if Version(version) in specifier:
            mismatches.append(f"{version} should be outside {REQUIRES_ANSIBLE}")

    assert not mismatches, "; ".join(mismatches)


def test_kubernetes_core_constraint_is_declared_identically_in_both_files():
    galaxy_data = _load_yaml(COLLECTION_ROOT / "galaxy.yml")
    requirements_data = _load_yaml(COLLECTION_ROOT / "requirements.yml")

    declared = {entry["name"]: entry["version"] for entry in requirements_data["collections"]}

    assert galaxy_data["dependencies"]["kubernetes.core"] == KUBERNETES_CORE_CONSTRAINT
    assert declared["kubernetes.core"] == KUBERNETES_CORE_CONSTRAINT


def test_execution_environment_is_buildable_and_matches_the_core_policy():
    data = _load_yaml(COLLECTION_ROOT / "execution-environment.yml")
    base_image = data["images"]["base_image"]["name"]
    dependencies = data["dependencies"]

    assert ABANDONED_EE_BASE_IMAGE not in base_image, (
        f"{base_image} is unmaintained and publishes no current tags; "
        "the execution environment cannot be built from it"
    )

    ee_specifier = SpecifierSet(dependencies["ansible_core"]["package_pip"].removeprefix("ansible-core"))
    mismatches = []
    for lane, (_pip_specifier, representative, _python) in LANES.items():
        if Version(representative) not in ee_specifier:
            mismatches.append(f"lane {lane}: EE pin excludes {representative}")
    for version in UNSUPPORTED_CORE_VERSIONS:
        if Version(version) in ee_specifier:
            mismatches.append(f"EE pin admits unsupported {version}")
    assert not mismatches, "; ".join(mismatches)

    for key in ("galaxy", "python", "system"):
        referenced = COLLECTION_ROOT / dependencies[key]
        assert referenced.is_file(), f"execution-environment.yml references missing {key} input {dependencies[key]}"


def test_execution_environment_selects_an_interpreter_the_core_range_can_run():
    """The base image's default Python is too old for every supported core.

    UBI 9 ships Python 3.9 as `python3`, while the supported ansible-core range
    starts at 2.16, which requires 3.10 or newer. Without an explicit
    python_interpreter the pip stage cannot resolve ansible-core and the build
    fails, so the absence of this key is a broken EE rather than a style issue.
    """
    dependencies = _load_yaml(COLLECTION_ROOT / "execution-environment.yml")["dependencies"]

    interpreter = dependencies.get("python_interpreter")
    assert interpreter, "execution-environment.yml must select a Python new enough for the supported cores"

    interpreter_packages = set(interpreter["package_system"].split())
    expected_packages = {f"python{EE_PYTHON_VERSION}", f"python{EE_PYTHON_VERSION}-pip"}
    assert expected_packages.issubset(interpreter_packages), (
        "EE base interpreter setup must install "
        f"{', '.join(sorted(expected_packages))}; found {sorted(interpreter_packages)}"
    )
    assert interpreter["python_path"].endswith(
        EE_PYTHON_VERSION
    ), f"EE runs {interpreter['python_path']}, which is not the interpreter it installs"

    # Bindep packages are installed in the final stage, after the base and builder
    # stages have already used pip. Declaring the matching pip package here would
    # restore the build-order defect while satisfying a package-presence check.
    bindep = (COLLECTION_ROOT / "bindep.txt").read_text()
    bindep_packages = {line.split()[0] for line in bindep.splitlines() if line.strip() and not line.startswith("#")}
    assert f"python{EE_PYTHON_VERSION}-pip" not in bindep_packages, (
        f"python{EE_PYTHON_VERSION}-pip must be installed with the base interpreter; "
        "bindep packages are installed too late"
    )


def test_ci_matrix_lanes_match_the_policy():
    lanes = _workflow_lanes(_load_yaml(WORKFLOW_PATH))

    assert set(lanes) == set(LANES), "workflow lanes and the documented lanes must be the same set"

    mismatches = []
    for lane, (pip_specifier, _representative, python) in LANES.items():
        if lanes[lane]["ansible_core"] != pip_specifier:
            mismatches.append(
                f"lane {lane}: workflow installs {lanes[lane]['ansible_core']}, policy says {pip_specifier}"
            )
        if str(lanes[lane]["python"]) != python:
            mismatches.append(f"lane {lane}: workflow uses Python {lanes[lane]['python']}, policy says {python}")

    assert not mismatches, "; ".join(mismatches)


def test_ci_runs_on_pull_requests_and_on_the_integration_branch():
    triggers = _workflow_triggers(_load_yaml(WORKFLOW_PATH))

    assert "pull_request" in triggers, "collection CI must gate pull requests"
    assert REQUIRED_PUSH_BRANCHES.issubset(set(triggers["push"]["branches"])), (
        "collection CI must also run post-merge on the integration branch; " f"found {triggers['push']['branches']}"
    )


def _markdown_table_rows(text: str) -> list:
    """Return each markdown table row as a list of normalized cell values.

    Cells are stripped of emphasis, code ticks, and a leading ``Python`` label so
    that ``**Python 3.11**`` and ``3.11`` compare equal.
    """
    rows = []
    for line in text.splitlines():
        stripped = line.strip()
        if not (stripped.startswith("|") and stripped.endswith("|")):
            continue
        cells = [cell.strip() for cell in stripped.strip("|").split("|")]
        rows.append([cell.replace("**", "").replace("`", "").removeprefix("Python ").strip() for cell in cells])
    return rows


def test_compatibility_document_states_the_policy_constraints():
    """The document is the authority, so it must carry the constraints verbatim."""
    text = COMPATIBILITY_DOC.read_text()

    missing = [value for value in (REQUIRES_ANSIBLE, KUBERNETES_CORE_CONSTRAINT) if value not in text]

    assert not missing, f"{COMPATIBILITY_DOC.name} does not state: {', '.join(missing)}"


def test_compatibility_document_states_every_push_trigger_branch():
    """A push-trigger sentence naming only some branches misstates the contract.

    Contributors read these sentences to know what runs post-merge, so a sentence
    that omits a branch the workflow actually triggers on gives a different answer
    from the workflow itself.
    """
    text = COMPATIBILITY_DOC.read_text()

    incomplete = []
    for fragment in re.split(r"\.(?=\s|$)|\|", text):
        if "push to" not in fragment and "pushes to" not in fragment:
            continue
        missing = sorted(branch for branch in REQUIRED_PUSH_BRANCHES if f"`{branch}`" not in fragment)
        if missing:
            incomplete.append(f"{' '.join(fragment.split())[:80]!r} omits {', '.join(missing)}")

    assert not incomplete, "; ".join(incomplete)


def test_compatibility_document_binds_each_lane_to_its_whole_version_tuple():
    """Each documented lane row must carry that lane's own core and Python.

    Checking the lane names, specifiers, and Python versions independently would
    pass even if the `min` and `current` rows were swapped, because every value
    would still appear somewhere in the file. The binding between a lane and its
    versions is the thing worth protecting, so assert it row by row.
    """
    rows = _markdown_table_rows(COMPATIBILITY_DOC.read_text())

    problems = []
    for lane, (pip_specifier, _representative, python) in LANES.items():
        lane_rows = [row for row in rows if row and row[0] == lane]
        if not lane_rows:
            problems.append(f"{lane}: no table row describes this lane")
            continue
        for row in lane_rows:
            values = set(row[1:])
            if pip_specifier not in values:
                problems.append(f"{lane}: row {row} does not bind ansible-core {pip_specifier}")
            if python not in values:
                problems.append(f"{lane}: row {row} does not bind Python {python}")

    assert not problems, "; ".join(problems)


def _installed_kubernetes_core_runtime() -> Path | None:
    search_roots = [Path(entry) for entry in os.environ.get("ANSIBLE_COLLECTIONS_PATH", "").split(os.pathsep) if entry]
    search_roots.append(Path.home() / ".ansible" / "collections")

    for root in search_roots:
        candidate = root / "ansible_collections" / "kubernetes" / "core" / "meta" / "runtime.yml"
        if candidate.is_file():
            return candidate
    return None


def _installed_ansible_core_version() -> str | None:
    try:
        from ansible.release import __version__  # type: ignore[import-not-found]
    except ImportError:
        return None
    return __version__


def test_resolved_kubernetes_core_supports_the_running_ansible_core():
    """Fail the lane that Ansible would only warn about.

    ``ansible-playbook`` prints ``Collection kubernetes.core does not support
    Ansible version X`` and carries on, so an incompatible resolution can pass CI
    unnoticed. This evaluates the same condition as an assertion, which also
    catches an upstream floor bump the moment it is resolved.
    """
    runtime_path = _installed_kubernetes_core_runtime()
    if runtime_path is None:
        pytest.skip("kubernetes.core is not installed; this check runs in the CI lanes")

    core_version = _installed_ansible_core_version()
    if core_version is None:
        pytest.skip("ansible-core is not installed; this check runs in the CI lanes")

    required = _load_yaml(runtime_path).get("requires_ansible")
    assert required, f"{runtime_path} declares no requires_ansible"

    assert Version(core_version) in SpecifierSet(required), (
        f"resolved kubernetes.core requires ansible-core {required}, "
        f"but this lane runs {core_version}; the declared range is {REQUIRES_ANSIBLE}"
    )
