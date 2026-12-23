"""#630 at runtime: a partly supplied settings dictionary is refused before the first read.

Ansible replaces a dictionary wholesale, so a supplied ``acm_switchover_features``,
``acm_switchover_execution``, ``acm_switchover_operation`` or ``acm_switchover_rbac_bootstrap``
that lacks a documented key used to fail mid-run (the shipped example at preflight, the RBAC
quick start at its manifest plan) or to split one run between execute and dry_run. Each entry
now refuses it first, naming the dictionary and the key. No test here reaches a cluster: every
kubeconfig is a path that does not exist. The refusal is the last task each refused run starts.
"""

from __future__ import annotations

import json
import re
import shlex
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from ansible_collections.tomazb.acm_switchover.tests.conftest import _ansible_env

REPO_ROOT = Path(__file__).resolve().parents[5]
COLLECTION = REPO_ROOT / "ansible_collections/tomazb/acm_switchover"
INVENTORY = COLLECTION / "examples/inventory.yml"
REFUSAL_TASK = "Refuse a partly supplied settings dictionary"
NOT_A_MAPPING_TASK = "Refuse a settings dictionary that is not a mapping"
NO_PATH_TASK = "Refuse an enabled checkpoint without a path"
PLAYBOOKS = sorted(path.stem for path in (COLLECTION / "playbooks").glob("*.yml"))
ROLES = sorted(path.parts[-3] for path in COLLECTION.glob("roles/*/tasks/main.yml"))
# One nested or late key of each dictionary; the unit tests remove every key in turn.
ONE_KEY = {
    "acm_switchover_operation": "managed_cluster_expectation_waiver.request_id",
    "acm_switchover_features": "token_expiry_warning_hours",
    "acm_switchover_execution": "mode",
    "acm_switchover_rbac_bootstrap": "include_decommission",
}
_STATUS = re.compile(r"^(ok|changed|skipping|fatal|failed|included):")


def _example() -> dict:
    return yaml.safe_load((COLLECTION / "examples/group_vars/all.yml").read_text(encoding="utf-8"))


def _run(
    tmp_path: Path,
    playbook: Path,
    variables: dict | None,
    *,
    inventory: bool,
    inventory_vars: dict | None = None,
    extra_args: tuple[str, ...] = (),
) -> str:
    command = ["ansible-playbook", str(playbook), *extra_args]
    if inventory:
        command += ["-i", str(INVENTORY)]
    if inventory_vars is not None:
        inv_file = tmp_path / "inventory-vars.yml"
        inv_file.write_text(
            yaml.safe_dump({"all": {"hosts": {"localhost": {"ansible_connection": "local", **inventory_vars}}}}),
            encoding="utf-8",
        )
        command += ["-i", str(inv_file)]
    if variables is not None:
        vars_file = tmp_path / "vars.yml"
        vars_file.write_text(yaml.safe_dump(variables, sort_keys=False), encoding="utf-8")
        command += ["-e", f"@{vars_file}"]
    workdir = tmp_path / "work"
    workdir.mkdir(exist_ok=True)
    try:
        completed = subprocess.run(
            command,
            cwd=workdir,
            env=_ansible_env(REPO_ROOT, tmp_path),
            capture_output=True,
            text=True,
            check=False,
            timeout=300,
        )
    except subprocess.TimeoutExpired as exc:  # pragma: no cover - diagnostic only
        pytest.fail(f"ansible-playbook timed out: {exc}")
    return completed.stdout + completed.stderr


def _statuses(output: str, task: str) -> list[str]:
    """Return the status word of every run of ``task`` (``ok``, ``skipping``, ``fatal``, ...)."""
    statuses = []
    lines = output.splitlines()
    for index, line in enumerate(lines):
        if line.startswith("TASK [") and line.split("]", 1)[0].endswith(task):
            # ansible-core 2.19+ prints an `[ERROR]: Task failed` block, with the task's source,
            # before the `fatal:` line, so read the first status line before the next task.
            for item in lines[index + 1 :]:
                if item.startswith(("TASK [", "PLAY RECAP")):
                    break
                match = _STATUS.match(item)
                if match:
                    statuses.append(match.group(1))
                    break
    return statuses


def _last_task(output: str) -> str:
    return re.findall(r"^TASK \[(.*?)\] \*", output, flags=re.M)[-1].split(" : ")[-1]


def _complete(name: str) -> dict:
    if name in _example():
        return _example()[name]
    defaults = (COLLECTION / "roles/rbac_bootstrap/defaults/main.yml").read_text(encoding="utf-8")
    return yaml.safe_load(defaults)[name]


def _without(name: str, dotted: str) -> dict:
    value = _complete(name)
    *parents, leaf = dotted.split(".")
    section = value
    for part in parents:
        section = section[part]
    del section[leaf]
    return value


def _role_playbook(tmp_path: Path, role: str, **include) -> Path:
    playbook = tmp_path / f"{role}.yml"
    task = {"ansible.builtin.include_role": {"name": f"tomazb.acm_switchover.{role}", **include}}
    play = {"hosts": "localhost", "connection": "local", "gather_facts": False, "tasks": [task]}
    playbook.write_text(yaml.safe_dump([play]), encoding="utf-8")
    return playbook


def _hubs(tmp_path: Path) -> dict:
    kubeconfig = str(tmp_path / "absent" / "hub.kubeconfig")
    return {name: {"context": f"{name}-hub", "kubeconfig": kubeconfig} for name in ("primary", "secondary")}


def _assert_refused(output: str, message: str) -> None:
    assert _statuses(output, REFUSAL_TASK) == ["fatal"], output
    assert message in output, output
    assert _last_task(output) == REFUSAL_TASK, output


@pytest.mark.parametrize("name", ONE_KEY)
@pytest.mark.parametrize("playbook", PLAYBOOKS)
def test_every_playbook_refuses_each_dictionary_with_a_key_missing(tmp_path, playbook, name):
    key = ONE_KEY[name]
    variables = {"acm_switchover_hubs": _hubs(tmp_path), name: _without(name, key)}

    output = _run(tmp_path, COLLECTION / f"playbooks/{playbook}.yml", variables, inventory=False)

    _assert_refused(output, f"{name} is missing {key}.")


@pytest.mark.parametrize("role", ROLES)
def test_every_direct_role_entry_refuses_an_execution_dictionary_without_mode(tmp_path, role):
    variables = {"acm_switchover_execution": _without("acm_switchover_execution", "mode")}

    output = _run(tmp_path, _role_playbook(tmp_path, role), variables, inventory=False)

    _assert_refused(output, "acm_switchover_execution is missing mode.")


def test_a_direct_entry_at_the_preflight_barrier_refuses_a_partial_dictionary(tmp_path):
    variables = {"acm_switchover_execution": _without("acm_switchover_execution", "checkpoint.enabled")}

    output = _run(
        tmp_path,
        _role_playbook(tmp_path, "preflight", tasks_from="identity_barrier"),
        variables,
        inventory=False,
    )

    _assert_refused(output, "acm_switchover_execution is missing checkpoint.enabled.")


@pytest.mark.parametrize(
    ("playbook", "selection"),
    [
        *((playbook, ("--skip-tags", "always")) for playbook in PLAYBOOKS),
        ("preflight", ("--tags", "preflight")),
        ("preflight", ("--tags", "validate")),
        ("preflight", ("--tags", "validate", "--skip-tags", "always")),
    ],
)
def test_no_tag_selection_runs_the_work_without_the_check(tmp_path, playbook, selection):
    variables = {
        "acm_switchover_hubs": _hubs(tmp_path),
        "acm_switchover_execution": _without("acm_switchover_execution", "mode"),
    }

    output = _run(tmp_path, COLLECTION / f"playbooks/{playbook}.yml", variables, inventory=False, extra_args=selection)

    _assert_refused(output, "acm_switchover_execution is missing mode.")


STATIC_SELECTIONS = {
    "tags-role": lambda role: ("--tags", role),
    "tags-verify": lambda role: ("--tags", "verify"),
    "tags-untagged": lambda role: ("--tags", "untagged"),
    "skip-untagged": lambda role: ("--skip-tags", "untagged"),
    "skip-always": lambda role: ("--skip-tags", "always"),
}


@pytest.mark.parametrize("role_tagged", [False, True], ids=["plain-role", "tagged-role"])
@pytest.mark.parametrize("selection", STATIC_SELECTIONS)
@pytest.mark.parametrize("role", ROLES)
def test_no_tag_selection_of_a_role_listed_in_a_play_runs_work_without_the_check(
    tmp_path, role, selection, role_tagged
):
    """`roles:` exposes each task's own tags to the selection, which an include_role hides."""
    entry = {"role": f"tomazb.acm_switchover.{role}", **({"tags": [role]} if role_tagged else {})}
    playbook = tmp_path / "static.yml"
    playbook.write_text(
        yaml.safe_dump([{"hosts": "localhost", "connection": "local", "gather_facts": False, "roles": [entry]}]),
        encoding="utf-8",
    )
    variables = {
        "acm_switchover_execution": _without("acm_switchover_execution", "report_dir"),
        # Facts an earlier play may have left, with which a result could be published.
        "acm_switchover_backup_completed_assessed": False,
        "acm_switchover_cluster_verify_result": {"passed": True},
    }

    output = _run(tmp_path, playbook, variables, inventory=False, extra_args=STATIC_SELECTIONS[selection](role))

    tasks = re.findall(r"^TASK \[(.*?)\] \*", output, flags=re.M)
    selected = {
        "tags-role": role_tagged,
        "tags-verify": False,
        "tags-untagged": not role_tagged,
        "skip-untagged": role_tagged,
        "skip-always": True,
    }[selection]
    if selected:
        _assert_refused(output, "acm_switchover_execution is missing report_dir.")
    else:
        assert tasks == [], output


@pytest.mark.parametrize("playbook", ["switchover", "restore_only", "decommission", "rbac_bootstrap", "argocd_resume"])
def test_a_tag_no_task_carries_runs_neither_the_check_nor_the_work(tmp_path, playbook):
    variables = {
        "acm_switchover_hubs": _hubs(tmp_path),
        "acm_switchover_execution": _without("acm_switchover_execution", "mode"),
    }

    output = _run(
        tmp_path,
        COLLECTION / f"playbooks/{playbook}.yml",
        variables,
        inventory=False,
        extra_args=("--tags", "verify"),
    )

    tasks = re.findall(r"^TASK \[(.*?)\] \*", output, flags=re.M)
    assert all(task.startswith("Reject externally supplied internal") for task in tasks), output


@pytest.mark.parametrize("name", ONE_KEY)
@pytest.mark.parametrize("value", ["mode=execute", None, ["patch"]], ids=["string", "null", "list"])
def test_a_dictionary_that_is_not_a_mapping_is_refused_by_name(tmp_path, name, value):
    output = _run(tmp_path, COLLECTION / "playbooks/restore_only.yml", {name: value}, inventory=False)

    assert f"{name} must be a mapping when provided." in output
    assert _last_task(output) == NOT_A_MAPPING_TASK, output


@pytest.mark.parametrize("playbook", ["switchover", "restore_only", "decommission", "argocd_resume"])
def test_a_dictionary_that_does_not_render_is_not_taken_for_an_omitted_one(tmp_path, playbook):
    """ansible-core 2.16 reads `acm_switchover_execution | default(omit)` as omitted here.

    Supplied through inventory because #515 refuses a templated acm_switchover_execution in -e.
    """
    variables = {"acm_switchover_hubs": _hubs(tmp_path)}
    inventory_vars = {
        "supplied": _complete("acm_switchover_execution"),
        "acm_switchover_execution": "{{ supplied | combine({'mode': nowhere_defined}) }}",
    }

    output = _run(
        tmp_path,
        COLLECTION / f"playbooks/{playbook}.yml",
        variables,
        inventory=False,
        inventory_vars=inventory_vars,
    )

    assert "'nowhere_defined' is undefined" in output, output
    assert _last_task(output) == NOT_A_MAPPING_TASK, output


def test_preflight_runs_the_shipped_example_as_shipped_through_input_validation(tmp_path):
    # The example's kubeconfig path is relative, and Ansible resolves it beside the playbook. Run a
    # copy from tmp_path, so an operator's own playbooks/kubeconfigs is never read.
    playbook = tmp_path / "preflight.yml"
    shutil.copy(COLLECTION / "playbooks/preflight.yml", playbook)

    output = _run(tmp_path, playbook, None, inventory=True)

    assert _statuses(output, REFUSAL_TASK) == ["ok"], output
    assert _statuses(output, "Run collection-native input validation") == ["ok"], output
    assert _statuses(output, "Stop on invalid controller-side input") == ["skipping"], output
    assert "has no attribute" not in output


# "{{ flag }}" renders to a boolean or to the text "True", depending on the ansible-core release;
# the playbook's bool filter reads both as enabled. The templated case uses inventory because #515
# refuses templated checkpoint.enabled in -e.
@pytest.mark.parametrize("enabled", [True, "yes", "{{ flag }}"], ids=["boolean", "text", "template"])
@pytest.mark.parametrize(
    "path",
    ["", None, True, 7, ["x"], {"file": "x"}],
    ids=["empty", "null", "true", "integer", "list", "mapping"],
)
@pytest.mark.parametrize("entry", ["playbook", "role"])
def test_decommission_refuses_an_enabled_checkpoint_without_a_path(tmp_path, entry, path, enabled):
    execution = _complete("acm_switchover_execution")
    execution["checkpoint"].update(enabled=enabled, path=path)
    variables: dict[str, object]
    inventory_vars: dict[str, object] | None
    if enabled == "{{ flag }}":
        variables = {"acm_switchover_hubs": _hubs(tmp_path)}
        inventory_vars = {"acm_switchover_execution": execution, "flag": True}
    else:
        variables = {"acm_switchover_hubs": _hubs(tmp_path), "acm_switchover_execution": execution, "flag": True}
        inventory_vars = None
    playbook = COLLECTION / "playbooks/decommission.yml"

    output = _run(
        tmp_path,
        playbook if entry == "playbook" else _role_playbook(tmp_path, "decommission"),
        variables,
        inventory=False,
        inventory_vars=inventory_vars,
    )

    assert _statuses(output, NO_PATH_TASK) == ["fatal"], output
    assert "checkpoint.path is required when checkpoint.enabled=true" in output
    assert _last_task(output) == NO_PATH_TASK, output
    assert not (tmp_path / "work/.state").exists()


@pytest.mark.parametrize("path", ["   ", ".state/run.json"], ids=["whitespace", "relative"])
@pytest.mark.parametrize("entry", ["playbook", "role"])
def test_decommission_accepts_an_enabled_checkpoint_with_any_non_empty_string_path(tmp_path, entry, path):
    execution = _complete("acm_switchover_execution")
    execution["mode"] = "not-a-mode"  # refused right after the path check, before any hub or checkpoint
    execution["checkpoint"].update(enabled=True, path=path)

    output = _run(
        tmp_path,
        COLLECTION / "playbooks/decommission.yml" if entry == "playbook" else _role_playbook(tmp_path, "decommission"),
        {"acm_switchover_hubs": _hubs(tmp_path), "acm_switchover_execution": execution},
        inventory=False,
    )

    assert _statuses(output, NO_PATH_TASK) == ["ok"], output
    assert "xecution mode" in _last_task(output), output


@pytest.mark.parametrize("enabled", [False, None], ids=["false", "null"])
def test_decommission_accepts_a_disabled_checkpoint_without_a_path(tmp_path, enabled):
    execution = _complete("acm_switchover_execution")
    execution["mode"] = "dry_run"
    execution["checkpoint"].update(enabled=enabled, path="")

    output = _run(
        tmp_path,
        _role_playbook(tmp_path, "decommission"),
        {"acm_switchover_hubs": _hubs(tmp_path), "acm_switchover_execution": execution},
        inventory=False,
    )

    assert _statuses(output, NO_PATH_TASK) == ["skipping"], output
    assert _statuses(output, "Refuse an unknown execution mode before any API request") == ["ok"], output


def test_decommission_without_any_settings_dictionary_reaches_the_role(tmp_path):
    output = _run(
        tmp_path,
        COLLECTION / "playbooks/decommission.yml",
        {"acm_switchover_hubs": _hubs(tmp_path)},
        inventory=False,
    )

    # Once in the playbook and once at the role entry; an omitted dictionary is not checked,
    # and the standalone discriminator does not fabricate a partial operation.
    assert _statuses(output, REFUSAL_TASK) == ["ok", "ok"], output
    assert _statuses(output, "Refuse an unknown execution mode before any API request") == ["ok"], output


def _documented_bootstrap_arguments(document: str) -> list[str]:
    """The options of the documented command, exactly as the shell hands them to ansible-playbook."""
    text = (REPO_ROOT / document).read_text(encoding="utf-8").replace("\\\n", " ")
    (line,) = [
        item for item in text.splitlines() if item.lstrip().startswith("ansible-playbook") and "rbac_boots" in item
    ]
    command = shlex.split(line)
    assert command[1].endswith("playbooks/rbac_bootstrap.yml")
    return command[2:]


@pytest.mark.parametrize(
    "document",
    [
        "docs/deployment/rbac-deployment.md",
        "docs/deployment/rbac-live-certification.md",
        "docs/deployment/rbac-live-certification-summary.md",
    ],
)
def test_the_documented_bootstrap_arguments_give_ansible_complete_dictionaries(tmp_path, document):
    """The exact arguments, over a play that only runs the settings check and contacts nothing."""
    playbook = tmp_path / "check.yml"
    tasks = [
        {
            "name": "Check the settings",
            "ansible.builtin.include_role": {
                "name": "tomazb.acm_switchover.common",
                "tasks_from": "require_complete_settings",
            },
        },
        {
            "name": "Check the hub entry",
            "ansible.builtin.assert": {
                "that": ["acm_switchover_hubs is mapping", "acm_switchover_hubs.primary.context is string"]
            },
        },
    ]
    playbook.write_text(
        yaml.safe_dump([{"hosts": "localhost", "connection": "local", "gather_facts": False, "tasks": tasks}]),
        encoding="utf-8",
    )

    completed = subprocess.run(
        ["ansible-playbook", str(playbook), *_documented_bootstrap_arguments(document)],
        cwd=REPO_ROOT,  # the documented inventory path is relative to the repository
        env=_ansible_env(REPO_ROOT, tmp_path),
        capture_output=True,
        text=True,
        check=False,
        timeout=300,
    )

    output = completed.stdout + completed.stderr
    assert completed.returncode == 0, output
    assert _statuses(output, REFUSAL_TASK) == ["ok"], output


def _quick_start_command() -> list[str]:
    text = (REPO_ROOT / "docs/deployment/rbac-deployment.md").read_text(encoding="utf-8")
    block = re.search(r"### Ansible Collection Bootstrap \(Recommended\).*?```bash\n(.*?)```", text, flags=re.S)
    assert block, "rbac-deployment.md lost its collection quick start"
    line = next(item for item in block.group(1).replace("\\\n", " ").splitlines() if "rbac_bootstrap.yml" in item)
    return shlex.split(line)


def test_the_rbac_quick_start_variables_reach_the_manifest_plan(tmp_path):
    command = _quick_start_command()
    variables: dict = {}
    for index, token in enumerate(command):
        if token == "-e":
            variables.update(json.loads(command[index + 1]))
    # Keep every documented value except where the hub lives: no cluster is reachable here.
    variables["acm_switchover_hubs"]["primary"]["kubeconfig"] = _hubs(tmp_path)["primary"]["kubeconfig"]

    output = _run(tmp_path, COLLECTION / "playbooks/rbac_bootstrap.yml", variables, inventory=True)

    assert _statuses(output, REFUSAL_TASK) == ["ok"], output
    assert _statuses(output, "Plan RBAC manifest selection") == ["ok"], output
    assert "has no attribute" not in output
