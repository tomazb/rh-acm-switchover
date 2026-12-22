"""#630: a supplied settings dictionary must carry every key the collection documents.

Ansible replaces a dictionary wholesale, so a partly supplied ``acm_switchover_features``,
``acm_switchover_execution``, ``acm_switchover_operation`` or ``acm_switchover_rbac_bootstrap``
drops every role default it does not repeat. These tests hold the one key list
(``SETTINGS_DICTIONARY_KEYS``) equal to the variable reference, to every role default that
defines one of the dictionaries, and to the shipped example; and they hold that every entry
runs the settings check before it reads one of the dictionaries.
"""

from __future__ import annotations

import json
import re
import shlex
from pathlib import Path

import pytest
import yaml
from yaml_contract_helpers import _flatten_tasks

from ansible_collections.tomazb.acm_switchover.plugins.module_utils.constants import SETTINGS_DICTIONARY_KEYS
from ansible_collections.tomazb.acm_switchover.plugins.modules.acm_input_validate import (
    build_settings_validation_results,
    summarize_input_validation,
)

COLLECTION_ROOT = Path(__file__).resolve().parents[2]
REPO_ROOT = COLLECTION_ROOT.parents[2]
VARIABLE_REFERENCE = COLLECTION_ROOT / "docs/variable-reference.md"
EXAMPLE_GROUP_VARS = COLLECTION_ROOT / "examples/group_vars/all.yml"
SETTINGS_NAMES = tuple(SETTINGS_DICTIONARY_KEYS)
SETTINGS_CHECK_FILE = "require_complete_settings"
_SETTINGS_PARAM = {
    "acm_switchover_operation": "operation",
    "acm_switchover_features": "features",
    "acm_switchover_execution": "execution",
    "acm_switchover_rbac_bootstrap": "rbac_bootstrap",
}


def _leaf_paths(value: dict, prefix: str = "") -> set[str]:
    paths: set[str] = set()
    for key, item in value.items():
        path = f"{prefix}{key}"
        if isinstance(item, dict):
            paths |= _leaf_paths(item, f"{path}.")
        else:
            paths.add(path)
    return paths


def _documented_keys(name: str) -> list[str]:
    """Return the first-column keys of the table under the dictionary's own heading."""
    lines = VARIABLE_REFERENCE.read_text(encoding="utf-8").splitlines()
    start = lines.index(f"### `{name}`")
    keys: list[str] = []
    in_table = False
    for line in lines[start + 1 :]:
        if line.startswith("#"):
            break
        if line.startswith("|"):
            in_table = True
            first_cell = line.split("|")[1].strip()
            match = re.fullmatch(r"`([a-z_.]+)`", first_cell)
            if match:
                keys.append(match.group(1))
        elif in_table:
            break
    return keys


def _role_defaults() -> dict[str, dict]:
    return {
        path.parts[-3]: yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        for path in sorted(COLLECTION_ROOT.glob("roles/*/defaults/main.yml"))
    }


def _example() -> dict:
    return yaml.safe_load(EXAMPLE_GROUP_VARS.read_text(encoding="utf-8"))


@pytest.mark.parametrize("name", SETTINGS_NAMES)
def test_the_key_list_is_the_variable_reference(name):
    documented = _documented_keys(name)

    assert len(documented) == len(set(documented)), f"{name} documents a key twice"
    assert set(documented) == set(SETTINGS_DICTIONARY_KEYS[name])


def test_the_variable_reference_says_a_supplied_dictionary_carries_every_key():
    text = " ".join(VARIABLE_REFERENCE.read_text(encoding="utf-8").split())

    assert "A supplied settings dictionary must carry every key" in text
    assert "replaces the whole dictionary" in text


@pytest.mark.parametrize("name", SETTINGS_NAMES)
def test_every_role_default_for_a_dictionary_carries_every_key(name):
    defining = {role: defaults[name] for role, defaults in _role_defaults().items() if name in defaults}

    assert defining, f"no role defines {name}"
    for role, value in defining.items():
        assert _leaf_paths(value) == set(SETTINGS_DICTIONARY_KEYS[name]), f"roles/{role}/defaults/main.yml"


@pytest.mark.parametrize("name", SETTINGS_NAMES)
def test_role_defaults_for_a_dictionary_agree(name):
    values = [defaults[name] for defaults in _role_defaults().values() if name in defaults]

    assert all(value == values[0] for value in values)


@pytest.mark.parametrize("name", ("acm_switchover_operation", "acm_switchover_features", "acm_switchover_execution"))
def test_the_shipped_example_carries_every_key(name):
    assert _leaf_paths(_example()[name]) == set(SETTINGS_DICTIONARY_KEYS[name])


def test_the_shipped_example_passes_the_settings_check():
    example = _example()
    params = {_SETTINGS_PARAM[name]: example[name] for name in SETTINGS_NAMES if name in example}

    summary = summarize_input_validation(build_settings_validation_results(params))

    assert summary["passed"], summary


def _extra_vars(command: list[str]) -> dict:
    """Apply each -e JSON value over the previous ones, as Ansible does (top level replaces).

    Ansible reads ``-e name='{...}'`` as a string, never as a dictionary, so only a whole JSON
    object is accepted here.
    """
    merged: dict = {}
    for index, token in enumerate(command):
        if token == "-e":
            value = command[index + 1]
            assert value.startswith("{"), f"-e {value} gives Ansible a string, not a dictionary"
            merged.update(json.loads(value))
    return merged


def _documented_rbac_bootstrap_commands(path: Path) -> list[list[str]]:
    text = path.read_text(encoding="utf-8")
    commands = []
    for block in re.findall(r"```bash\n(.*?)```", text, flags=re.S):
        joined = block.replace("\\\n", " ")
        for line in joined.splitlines():
            if "playbooks/rbac_bootstrap.yml" in line:
                commands.append(shlex.split(line, comments=True))
    return commands


@pytest.mark.parametrize(
    "document",
    (
        "docs/deployment/rbac-deployment.md",
        "docs/deployment/rbac-live-certification.md",
        "docs/deployment/rbac-live-certification-summary.md",
    ),
)
def test_documented_rbac_bootstrap_commands_pass_the_settings_check(document):
    commands = _documented_rbac_bootstrap_commands(REPO_ROOT / document)
    assert commands, f"{document} shows no rbac_bootstrap command"

    for command in commands:
        # The shipped inventory loads the example group_vars before the extra vars.
        assert "ansible_collections/tomazb/acm_switchover/examples/inventory.yml" in command, command
        effective = {**_example(), **_extra_vars(command)}
        assert "acm_switchover_rbac_bootstrap" in effective, command
        assert effective["acm_switchover_execution"]["mode"] == "execute", command
        params = {_SETTINGS_PARAM[name]: effective[name] for name in SETTINGS_NAMES if name in effective}

        summary = summarize_input_validation(build_settings_validation_results(params))

        assert summary["passed"], (command, summary)


_YAML_BLOCK = re.compile(r"```ya?ml\n(.*?)```", re.S)


def _operator_documents() -> list[Path]:
    roots = (REPO_ROOT / "docs/deployment", REPO_ROOT / "docs/operations", COLLECTION_ROOT / "docs")
    documents = [path for root in roots for path in sorted(root.rglob("*.md"))]
    return documents + [REPO_ROOT / "README.md", COLLECTION_ROOT / "README.md"]


def test_no_operator_document_shows_a_settings_dictionary_in_part():
    shown = []
    for path in _operator_documents():
        for block in _YAML_BLOCK.findall(path.read_text(encoding="utf-8")):
            if not any(re.search(rf"^{name}:", block, flags=re.M) for name in SETTINGS_NAMES):
                continue
            payload = yaml.safe_load(block)
            params = {_SETTINGS_PARAM[name]: payload[name] for name in SETTINGS_NAMES if name in payload}
            summary = summarize_input_validation(build_settings_validation_results(params))
            assert summary["passed"], (path.name, summary)
            shown.append(path.name)

    assert "usage.md" in shown


@pytest.mark.parametrize("vars_file", sorted((REPO_ROOT / "e2e-vars").glob("*.yml")), ids=lambda path: path.stem)
def test_each_e2e_vars_file_supplies_only_complete_dictionaries(vars_file):
    payload = yaml.safe_load(vars_file.read_text(encoding="utf-8"))
    params = {_SETTINGS_PARAM[name]: payload[name] for name in SETTINGS_NAMES if name in payload}

    assert summarize_input_validation(build_settings_validation_results(params))["passed"], vars_file.name


def _is_settings_check(task: dict) -> bool:
    include_role = task.get("ansible.builtin.include_role") or {}
    if include_role.get("name") == "tomazb.acm_switchover.common" and include_role.get("tasks_from") == (
        SETTINGS_CHECK_FILE
    ):
        return True
    include_tasks = task.get("ansible.builtin.include_tasks") or ""
    if isinstance(include_tasks, dict):
        include_tasks = include_tasks.get("file") or ""
    return str(include_tasks).endswith(f"common/tasks/{SETTINGS_CHECK_FILE}.yml")


def _is_untagged(task: dict) -> bool:
    """Same tag profile as the untagged work behind the check: no tag selection parts the two.

    An `always` tag would let `--skip-tags always` drop the check and still run that work.
    """
    include = task.get("ansible.builtin.include_role") or task.get("ansible.builtin.include_tasks") or {}
    return "tags" not in task and "when" not in task and not (isinstance(include, dict) and "apply" in include)


def _names_a_settings_dictionary(task: dict) -> bool:
    dumped = yaml.safe_dump(task)
    return any(name in dumped for name in SETTINGS_NAMES) or "_acm_effective_operation" in dumped


def _reads_settings_or_enters_other_work(task: dict) -> bool:
    if _is_settings_check(task):
        return False
    return _names_a_settings_dictionary(task) or any(
        key in task for key in ("ansible.builtin.include_role", "ansible.builtin.include_tasks", "block")
    )


def _assert_check_precedes_reads(tasks: list[dict], where: str) -> None:
    flat = _flatten_tasks(tasks)
    checks = [index for index, task in enumerate(flat) if _is_settings_check(task)]
    first_read = next(index for index, task in enumerate(flat) if _reads_settings_or_enters_other_work(task))
    assert checks, f"{where} never runs the settings check"
    assert checks[0] < first_read, f"{where} reads a settings dictionary before the settings check"


def _every_task(tasks: list[dict]):
    for task in tasks:
        yield task
        for section in ("block", "rescue", "always"):
            yield from _every_task(task.get(section) or [])


def test_no_role_task_carries_tags_of_its_own():
    """A tagged task runs under selections that skip the untagged check, when a play lists the role."""
    tagged = [
        (str(path.relative_to(COLLECTION_ROOT)), task.get("name"))
        for path in sorted(COLLECTION_ROOT.glob("roles/*/tasks/**/*.y*ml"))
        for task in _every_task(yaml.safe_load(path.read_text(encoding="utf-8")) or [])
        if "tags" in task
    ]
    assert tagged == []


PLAYBOOKS = tuple(path.stem for path in sorted((COLLECTION_ROOT / "playbooks").glob("*.yml")))
K8S_AUTH_ENV_CHECK = "tomazb.acm_switchover.acm_k8s_auth_env_check"
ROLE_ENTRIES = tuple(path.parts[-3] for path in sorted(COLLECTION_ROOT.glob("roles/*/tasks/main.yml")))


def _load(relative: str):
    return yaml.safe_load((COLLECTION_ROOT / relative).read_text(encoding="utf-8"))


@pytest.mark.parametrize("playbook", PLAYBOOKS)
def test_each_playbook_checks_the_settings_before_its_first_read(playbook):
    """Every playbook: it runs the check itself, or enters a role, whose entry runs it, first."""
    play = _load(f"playbooks/{playbook}.yml")[0]
    pre_tasks = play.get("pre_tasks", [])

    if not any(_is_settings_check(task) for task in pre_tasks):
        assert not any(_names_a_settings_dictionary(task) for task in pre_tasks)
        entered = [entry["role"] for entry in play.get("roles", [])] or [
            play["tasks"][0]["ansible.builtin.include_role"]["name"]
        ]
        assert entered[0].removeprefix("tomazb.acm_switchover.") in ROLE_ENTRIES
        return

    # Play variables are templated lazily: restore_only.yml's _acm_effective_operation is read
    # by its first use, a task, so the order of the tasks decides.
    _assert_check_precedes_reads(pre_tasks + play.get("tasks", []), f"playbooks/{playbook}.yml")
    assert _is_untagged(next(task for task in pre_tasks if _is_settings_check(task)))


def test_the_playbooks_that_read_before_any_role_run_the_check_themselves():
    checking = {
        playbook
        for playbook in PLAYBOOKS
        if any(_is_settings_check(task) for task in _load(f"playbooks/{playbook}.yml")[0].get("pre_tasks", []))
    }
    assert checking == {"switchover", "restore_only", "decommission", "argocd_resume"}


@pytest.mark.parametrize("role", ROLE_ENTRIES)
def test_each_role_runs_the_settings_check_before_any_other_work(role):
    # preflight's check sits in its identity barrier, so entering at that barrier runs it as well.
    entry = "identity_barrier" if role == "preflight" else "main"
    tasks = _load(f"roles/{role}/tasks/{entry}.yml")
    first = tasks[0]
    # #669: only the K8S_AUTH_* check may come first. It takes no arguments, reads no settings
    # dictionary and decides on the controller, so it reads nothing this check protects.
    if K8S_AUTH_ENV_CHECK in first:
        assert set(first) == {"name", K8S_AUTH_ENV_CHECK, "ignore_errors"} and first[K8S_AUTH_ENV_CHECK] == {}
        first = tasks[1]

    assert _is_settings_check(first), f"roles/{role}/tasks/{entry}.yml must check the settings first"
    assert _is_untagged(first)
    if role == "preflight":
        assert _load("roles/preflight/tasks/main.yml")[0]["ansible.builtin.include_tasks"] == "identity_barrier.yml"


def test_the_settings_check_passes_every_dictionary_unmerged():
    tasks = yaml.safe_load(
        (COLLECTION_ROOT / f"roles/common/tasks/{SETTINGS_CHECK_FILE}.yml").read_text(encoding="utf-8")
    )
    module = next(task for task in tasks if "tomazb.acm_switchover.acm_input_validate" in task)
    # The module itself fails the play: no registered result an extra var could replace.
    assert not {"register", "when", "ignore_errors", "failed_when", "tags"} & set(module)
    args = module["tomazb.acm_switchover.acm_input_validate"]

    assert args["scope"] == "settings"
    for name, param in _SETTINGS_PARAM.items():
        # The raw variable, never the playbook's effective operation: an omitted dictionary
        # is not checked, and a supplied one is checked as the operator wrote it.
        assert args[param] == "{{ " + name + " | default(omit) }}"
