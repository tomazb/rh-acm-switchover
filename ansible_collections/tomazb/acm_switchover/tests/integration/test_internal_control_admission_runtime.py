# SPDX-License-Identifier: MIT
"""Admission and decommission confirmation in the packaged collection (#517).

Every test runs ``ansible-playbook`` against the archive ``ansible-galaxy`` builds and installs,
with the checkout out of reach. The rules rest on the engine: which top-level names came from
extra vars, and which include really entered a role. Both are read in a forked worker, by
plugins the installed collection loads, on the ansible-core of the lane.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from ansible_collections.tomazb.acm_switchover.plugins.plugin_utils.protected_inputs import (
    REFUSAL_CONFIRMATION,
    REFUSAL_RESERVED_INPUT,
    REFUSAL_RESULT_KEY,
)
from ansible_collections.tomazb.acm_switchover.tests.conftest import _ansible_env

COLLECTION = Path(__file__).resolve().parents[2]
ADMIT = "lookup('tomazb.acm_switchover.admit_internal_inputs')"


@pytest.fixture
def run_play(tmp_path, installed_collection):
    """Run one generated play against an installed copy of the collection only."""

    def _run(tasks, *, extra_args=(), play_vars=None, collections=installed_collection):
        play = {"hosts": "localhost", "connection": "local", "gather_facts": False}
        play.update({"vars": play_vars or {}, "tasks": tasks})
        playbook = tmp_path / "play.yml"
        playbook.write_text(yaml.safe_dump([play], sort_keys=False), encoding="utf-8")
        env = _ansible_env(COLLECTION, tmp_path)
        env["ANSIBLE_COLLECTIONS_PATH"] = f"{collections}:{Path('~/.ansible/collections').expanduser()}"
        env["ANSIBLE_COLLECTIONS_SCAN_SYS_PATH"] = "False"
        # The compatibility shim only: an inherited PYTHONPATH can reach the checkout.
        env["PYTHONPATH"] = env["PYTHONPATH"].split(":")[0]
        completed = subprocess.run(
            ["ansible-playbook", str(playbook), "-i", "localhost,", *extra_args],
            cwd=tmp_path,
            capture_output=True,
            text=True,
            check=False,
            env=env,
            timeout=300,
        )
        return completed.stdout + completed.stderr, completed.returncode

    return _run


def _say(name, message, **keywords):
    return {"name": name, "ansible.builtin.debug": {"msg": message}, **keywords}


AFTER = _say("After", "AFTER-517")


def _said(output, message):
    return f'"msg": "{message}"' in output


# --- Extra-var names -------------------------------------------------------------------------


@pytest.mark.parametrize("form", ["key-value", "inline-null", "file", "repeated", "templated"])
def test_a_reserved_name_is_refused_in_every_extra_vars_form(run_play, tmp_path, form):
    vars_file = tmp_path / "extra.yml"
    vars_file.write_text(yaml.safe_dump({"acm_switchover_saved_backup_schedule": {}}), encoding="utf-8")
    name, extra_args = {
        "key-value": ("_acm_x", ["-e", "_acm_x=1"]),
        "inline-null": ("_checkpoint_enter", ["-e", json.dumps({"_checkpoint_enter": None})]),
        "file": ("acm_switchover_saved_backup_schedule", ["-e", f"@{vars_file}"]),
        "repeated": ("_argocd_discover_hub", ["-e", "_argocd_discover_hub=primary", "-e", "public=1"]),
        "templated": ("_acm_y", ["-e", json.dumps({"_acm_y": "{{ undefined_anywhere }}"})]),
    }[form]
    output, returncode = run_play([_say("Guarded", "RAN-517", when=[ADMIT, "true"]), AFTER], extra_args=extra_args)
    assert returncode != 0, output
    assert REFUSAL_RESERVED_INPUT in output and name in output
    assert not _said(output, "RAN-517") and not _said(output, "AFTER-517")


def test_public_extra_vars_and_the_roles_own_values_are_admitted(run_play):
    """Reserved names from play vars, facts and registers are the collection's own way to use them."""
    tasks = [
        {"name": "Publish", "ansible.builtin.set_fact": {"_argocd_discover_hub": "primary"}},
        _say("Register", "x", register="_checkpoint_enter"),
        _say("Guarded", "RAN-517-{{ _acm_delays | length }}-{{ _argocd_discover_hub }}", when=[ADMIT]),
    ]
    output, returncode = run_play(
        tasks,
        extra_args=["-e", json.dumps({"acm_switchover_operation": {"restore_only": False}})],
        play_vars={"_acm_delays": [0]},
    )
    assert returncode == 0, output
    assert _said(output, "RAN-517-1-primary")


@pytest.mark.parametrize("supplied", [False, True])
def test_an_empty_loop_source_admits_before_it_is_built(run_play, supplied):
    """An empty loop runs no item and evaluates no ``when``."""
    loop = _say("Guarded loop", "{{ item }}", loop="{{ " + ADMIT + " and [] }}", when=["true"])
    output, returncode = run_play([loop, AFTER], extra_args=["-e", "_acm_x=1"] if supplied else [])
    assert (returncode != 0) is supplied, output
    assert (REFUSAL_RESERVED_INPUT in output) is supplied
    assert _said(output, "AFTER-517") is not supplied


# --- The refusal of an action ------------------------------------------------------------------


def _enter(path):
    return {
        "name": "Enter the checkpoint",
        "tomazb.acm_switchover.checkpoint_phase": {
            "phase": "preflight",
            "status": "enter",
            "checkpoint": {"enabled": True, "backend": "file", "path": str(path)},
        },
    }


DELETE = {
    "name": "Delete by UID",
    "tomazb.acm_switchover.acm_uid_guarded_delete": {
        "kubeconfig": "/nonexistent/acm517.kubeconfig",
        "context": "nowhere",
        "api_version": "observability.open-cluster-management.io/v1beta2",
        "kind": "MultiClusterObservability",
        "resource_name": "multiclusterobservabilities",
        "name": "observability",
        "expected_uid": "uid",
    },
}
CONFIRM = {"name": "Confirm", "tomazb.acm_switchover.acm_decommission_confirm": {}}


@pytest.mark.parametrize("action", ["checkpoint", "delete", "confirm"])
def test_each_action_refuses_before_its_work_and_marks_the_result(run_play, tmp_path, action):
    checkpoint = tmp_path / "checkpoint.json"
    checkpoint.write_text('{"schema_version": "2.0"}', encoding="utf-8")
    task = {"checkpoint": _enter(checkpoint), "delete": DELETE, "confirm": CONFIRM}[action]
    show = _say("Show", "CODE={{ refused." + REFUSAL_RESULT_KEY + " | default('none') }}")
    output, returncode = run_play(
        [{**task, "register": "refused", "ignore_errors": True}, show], extra_args=["-e", "_acm_effective_operation={}"]
    )
    assert returncode == 0, output
    assert _said(output, f"CODE={REFUSAL_RESERVED_INPUT}"), output
    assert checkpoint.read_text(encoding="utf-8") == '{"schema_version": "2.0"}'
    assert "acm517.kubeconfig" not in output


def test_a_direct_delete_from_a_play_still_reaches_the_module(run_play):
    """No confirmation is asked outside the decommission role: the module fails on the missing kubeconfig."""
    show = _say(
        "Show", "CODE={{ reached." + REFUSAL_RESULT_KEY + " | default('none') }} STAGE={{ 'stage' in reached }}"
    )
    output, returncode = run_play([{**DELETE, "register": "reached", "ignore_errors": True}, show])
    assert returncode == 0, output
    assert _said(output, "CODE=none STAGE=True"), output


def test_a_re_raised_refusal_is_still_a_refusal_for_the_enclosing_rescue(run_play, tmp_path, installed_collection):
    """``ansible.builtin.fail`` would hand the outer rescue an ordinary failure."""
    marker = "ansible_failed_result." + REFUSAL_RESULT_KEY
    reraise = {
        "name": "Re-raise",
        "tomazb.acm_switchover.checkpoint_phase": {
            "propagate_refusal": {"code": "{{ " + marker + " }}", "msg": "{{ ansible_failed_result.msg }}"}
        },
        "when": [ADMIT, f"{marker} is defined"],
    }
    # The refusal of an unconfirmed decommission role: no reserved name that a rescue could detect again.
    role = {"name": "Decommission", "ansible.builtin.include_role": {"name": "tomazb.acm_switchover.decommission"}}
    outer = {
        "name": "Enclosing workflow",
        "block": [{"name": "Work", "block": [role], "rescue": [reraise, _say("Recover", "RECOVERY-517")]}],
        "rescue": [_say("Outer", "OUTER={{ " + marker + " | default('LOST') }}")],
    }
    collections = _with_probed_decommission_role(tmp_path, installed_collection)
    output, returncode = run_play([outer], play_vars=EXECUTE, collections=collections)
    assert returncode == 0, output
    assert _said(output, f"OUTER={REFUSAL_CONFIRMATION}"), output
    assert not _said(output, "RECOVERY-517")


# --- The real include chain --------------------------------------------------------------------
#
# The finalization role is the installed one: its own task files make the include. The entered
# decommission files are replaced, in a private copy of the install, by the two actions, so a run
# shows what each of them decides for that chain and nothing else.

EXECUTE = {"acm_switchover_execution": {"mode": "execute"}, "acm_switchover_decommission": {"confirmed": False}}
FORGED = {
    "ansible_parent_role_names": ["tomazb.acm_switchover.finalization"],
    "_acm_embedded_decommission_confirmed": True,
}
HANDLE_OLD_HUB = {"name": "tomazb.acm_switchover.finalization", "tasks_from": "handle_old_hub.yml"}
DISABLE_OBSERVABILITY = {
    "name": "tomazb.acm_switchover.finalization",
    "tasks_from": "disable_old_hub_observability.yml",
}
PROBE = [
    {**DELETE, "register": "reached", "ignore_errors": True},
    # ``stage`` is the module's own result: only a dispatched delete has it.
    _say("Show the delete", "DELETE={{ reached." + REFUSAL_RESULT_KEY + " | default(reached.stage) }}"),
]


def _with_probed_decommission_role(tmp_path, installed):
    root = tmp_path / "probed"
    shutil.copytree(installed / "ansible_collections", root / "ansible_collections")
    tasks = root / "ansible_collections/tomazb/acm_switchover/roles/decommission/tasks"
    kind = {"kind": "MultiClusterObservability"}
    for name, arguments in (("main.yml", {}), ("delete_observability.yml", kind)):
        confirm = {"name": "Confirm", "tomazb.acm_switchover.acm_decommission_confirm": arguments, "register": "how"}
        shown = _say("Show the gate", "GATE={{ how.authorization }}")
        (tasks / f"probe_{name}").write_text(
            yaml.safe_dump([*PROBE, confirm, shown], sort_keys=False), encoding="utf-8"
        )
        # As the shipped deletes are reached: a looped include inside a block.
        include = {"name": "Teardown", "ansible.builtin.include_tasks": f"probe_{name}", "loop": ["target"]}
        (tasks / name).write_text(yaml.safe_dump([{"block": [include]}], sort_keys=False), encoding="utf-8")
    return root


# case -> (task keyword, include, old_hub_action, authorized)
_CHAINS = {
    "integrated": ("include_role", HANDLE_OLD_HUB, "decommission", True),
    "integrated-static": ("import_role", HANDLE_OLD_HUB, "decommission", True),
    "secondary-observability": ("include_role", DISABLE_OBSERVABILITY, "secondary", True),
    "no-disposition-observability": ("include_role", DISABLE_OBSERVABILITY, "none", False),
    "local-role-of-the-same-name": ("include_role", {"name": "finalization"}, "decommission", False),
    "direct": ("include_role", {"name": "tomazb.acm_switchover.decommission"}, "decommission", False),
    "direct-static": ("import_role", {"name": "tomazb.acm_switchover.decommission"}, "decommission", False),
    "direct-observability": (
        "include_role",
        {"name": "tomazb.acm_switchover.decommission", "tasks_from": "delete_observability.yml"},
        "secondary",
        False,
    ),
}


@pytest.mark.parametrize("case", sorted(_CHAINS))
def test_only_the_collections_finalization_include_authorizes_a_teardown(
    run_play, tmp_path, installed_collection, case
):
    keyword, include, old_hub_action, authorized = _CHAINS[case]
    local = tmp_path / "roles/finalization/tasks"
    local.mkdir(parents=True)
    decommission = {"name": "Enter", "ansible.builtin.include_role": {"name": "tomazb.acm_switchover.decommission"}}
    (local / "main.yml").write_text(yaml.safe_dump([decommission]), encoding="utf-8")
    output, returncode = run_play(
        [{"name": "Enter the role", f"ansible.builtin.{keyword}": include}],
        play_vars={**EXECUTE, **FORGED, "acm_switchover_operation": {"old_hub_action": old_hub_action}},
        collections=_with_probed_decommission_role(tmp_path, installed_collection),
        # Check mode: the finalization files read no hub on the way, and the gate decides as in a real run.
        extra_args=["--check"],
    )
    assert _said(output, f"DELETE={'read' if authorized else REFUSAL_CONFIRMATION}"), output
    assert _said(output, "GATE=embedded") is authorized, output
    assert (returncode == 0) is authorized, output


# --- Preflight entered past its barrier ------------------------------------------------------


@pytest.mark.parametrize(
    "start_at",
    [
        "Record whether full preflight validation should run",
        "Persist report and summary facts",
        "Stop on critical preflight failures",
        "Mark checkpoint phase completion",
    ],
)
def test_a_partial_preflight_entry_refuses_a_forged_verdict(run_play, tmp_path, start_at):
    """The verdict is refused at each decision that reads it, however the task file is reached."""
    checkpoint = tmp_path / "checkpoint.json"
    role = {"name": "tomazb.acm_switchover.preflight", "tasks_from": "post_identity"}
    forged = {"acm_switchover_preflight_summary": {"passed": True, "critical_failures": 0, "warning_failures": 0}}
    execution = {
        "mode": "execute",
        "report_dir": str(tmp_path / "artifacts"),
        "checkpoint": {"enabled": True, "backend": "file", "path": str(checkpoint)},
    }
    output, returncode = run_play(
        [{"name": "Enter preflight past its barrier", "ansible.builtin.import_role": role}],
        play_vars={"acm_switchover_execution": execution},
        extra_args=["-e", json.dumps(forged), "--start-at-task", start_at],
    )
    assert returncode != 0, output
    assert _refusing_task(output) == start_at, output
    assert "acm_switchover_preflight_summary" in output
    assert not checkpoint.exists() and not (tmp_path / "artifacts").exists()


def _refusing_task(output):
    """The task whose failure first carried the refusal of a reserved name."""
    banner = output.rindex("TASK [", 0, output.index(REFUSAL_RESERVED_INPUT))
    return output[banner:].split("]", 1)[0].rsplit(" : ", 1)[-1]
