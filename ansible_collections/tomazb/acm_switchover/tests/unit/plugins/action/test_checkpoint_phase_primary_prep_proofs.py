# SPDX-License-Identifier: MIT
"""#517 case 1: the evidence primary_prep carries between its tasks belongs to one role entry.

The operations run through the checkpoint action, with the role and play of the task as the
engine presents them. The runtime counterparts are in
``tests/integration/test_role_entry_guard_runtime.py``.
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock

import pytest
from ansible.errors import AnsibleActionFail

from ansible_collections.tomazb.acm_switchover.plugins.plugin_utils.protected_inputs import (
    REFUSAL_PROOF,
    REFUSAL_RESULT_KEY,
)
from ansible_collections.tomazb.acm_switchover.tests.unit.plugins.action.test_checkpoint_phase_runtime import (
    _make_checkpoint_action,
    _task_vars_for_mode,
    _task_vars_with_operation_identity,
    _write_checkpoint_with_lifecycle,
)

ACTION_MODULE = "ansible_collections.tomazb.acm_switchover.plugins.action.checkpoint_phase"
PP_SCHEDULE = {
    "metadata": {"name": "acm-schedule", "namespace": "open-cluster-management-backup", "labels": {"a": "b"}},
    "spec": {"veleroSchedule": "0 */1 * * *", "paused": False},
}
PP_MCH = {"resources": [{"status": {"currentVersion": "2.14.3"}}]}


class _PrimaryPrepRole:
    _role_collection = "tomazb.acm_switchover"

    def __init__(self, uuid, name, tasks_from):
        self._uuid = uuid
        self._name = name
        self._from_files = {"tasks": tasks_from} if tasks_from else {}

    def get_name(self, include_role_fqcn=True):
        return self._name


def _pp_checkpoint(path, enabled=True):
    return {"enabled": enabled, "backend": "file", "path": str(path)}


def _pp_action(
    args,
    *,
    role_uuid="role-entry-1",
    play_uuid="play-1",
    role_name="primary_prep",
    tasks_from=None,
    check_mode=False,
):
    action = _make_checkpoint_action(args)
    action._task._role = _PrimaryPrepRole(role_uuid, role_name, tasks_from) if role_name else None
    action._task.get_play.return_value = MagicMock(_uuid=play_uuid)
    action._play_context.check_mode = check_mode
    action._execute_module = MagicMock(side_effect=AssertionError("no module may run for a proof branch"))
    return action


def _pp_run(args, mode="execute", **kwargs):
    return _pp_action(args, **kwargs).run(task_vars=_task_vars_for_mode(mode))


def _pp_refused(args, mode="execute", **kwargs):
    with pytest.raises(AnsibleActionFail) as excinfo:
        _pp_run(args, mode, **kwargs)
    assert excinfo.value.result[REFUSAL_RESULT_KEY] == REFUSAL_PROOF, str(excinfo.value)
    return str(excinfo.value)


def _pp_attempt(mode="execute", **kwargs):
    return _pp_run({"primary_prep_proof": "begin"}, mode, **kwargs)["proof"]


def _pp_live(resources):
    return {"changed": False, "resources": resources}


def _pp_discovery(attempt, mode="execute", schedules=(PP_SCHEDULE,), **kwargs):
    result = _pp_run(
        {
            "primary_prep_proof": "discovered",
            "attempt": attempt,
            "mch_live": PP_MCH,
            "backup_schedules_live": _pp_live(list(schedules)),
        },
        mode,
        **kwargs,
    )
    assert result["attested"] is True
    return result["proof"]


def _pp_patch_args(attempt, discovery, *, results=None, action="patch"):
    operation = {"action": action, "patch": {"spec": {"paused": True}}}
    if results is None:
        results = [{"changed": True, "item": PP_SCHEDULE}]
    return {
        "primary_prep_proof": "paused",
        "attempt": attempt,
        "discovery": discovery,
        "operation": {"changed": False, "operation": operation},
        "patch_results": {"changed": True, "results": results},
        "result": {"changed": True, "operation": operation},
    }


def _pp_pause(attempt, discovery, mode="execute", **kwargs):
    return _pp_run(_pp_patch_args(attempt, discovery), mode, **kwargs)["proof"]


def test_primary_prep_begin_issues_a_fresh_attempt_for_this_role_entry():
    first, second = _pp_attempt(), _pp_attempt()
    assert first["kind"] == "primary_prep_attempt" and first["mode"] == "execute"
    assert len(first["id"]) == 32 and first["id"] != second["id"]
    assert first["scope"] == second["scope"]
    assert _pp_attempt(play_uuid="play-2")["scope"] != first["scope"]
    assert _pp_attempt(role_uuid="role-entry-2")["scope"] != first["scope"]


@pytest.mark.parametrize("role_name", [None, "post_activation"])
def test_primary_prep_proofs_outside_the_primary_prep_role_refuse(role_name):
    message = _pp_refused({"primary_prep_proof": "begin"}, role_name=role_name)
    assert "primary_prep role" in message


def _pp_discovered_args(attempt):
    return {
        "primary_prep_proof": "discovered",
        "attempt": attempt,
        "mch_live": PP_MCH,
        "backup_schedules_live": _pp_live([PP_SCHEDULE]),
    }


@pytest.mark.parametrize("tasks_from", ["discover_resources", "discover_resources.yml"])
def test_the_discovery_file_entered_alone_attests_nothing(tasks_from):
    """The read-only file stays usable; neither no attempt nor another play's attempt counts."""
    attempts: list[dict] = [{}, _pp_attempt()]
    for stale in attempts:
        result = _pp_run(_pp_discovered_args(stale), play_uuid="play-2", tasks_from=tasks_from)
        assert result == {"changed": False, "attested": False, "proof": {}}


@pytest.mark.parametrize("tasks_from", [None, "main", "pause_backups"])
def test_discovery_inside_the_workflow_needs_a_current_attempt(tasks_from):
    """Discovery reached past the role entry is refused there, before the Argo CD pause that follows it."""
    attempts: list[dict] = [{}, _pp_attempt()]
    for stale in attempts:
        assert "discovered" in _pp_refused(_pp_discovered_args(stale), play_uuid="play-2", tasks_from=tasks_from)


@pytest.mark.parametrize("check_mode", [False, True])
@pytest.mark.parametrize(
    "live",
    [{}, {"skipped": True}, {"failed": True, "resources": []}, {"resources": "x"}, {"resources": ["x"]}],
    ids=["missing", "skipped", "failed", "not-a-list", "not-mappings"],
)
def test_execute_discovery_takes_only_this_entrys_live_reads(live, check_mode):
    """Execute (native check mode included) never takes a preseeded fixture or a malformed read."""
    attempt = _pp_attempt(check_mode=check_mode)
    message = _pp_refused(
        {
            "primary_prep_proof": "discovered",
            "attempt": attempt,
            "mch_live": PP_MCH,
            "backup_schedules_live": live,
            "backup_schedules_fixture": {"resources": [PP_SCHEDULE]},
        },
        check_mode=check_mode,
    )
    assert "BackupSchedule read" in message


def test_preview_discovery_may_use_the_documented_fixture():
    attempt = _pp_attempt("dry_run")
    result = _pp_run(
        {
            "primary_prep_proof": "discovered",
            "attempt": attempt,
            "mch_live": {"skipped": True},
            "mch_fixture": PP_MCH,
            "backup_schedules_live": {"skipped": True},
            "backup_schedules_fixture": {"resources": [PP_SCHEDULE]},
        },
        "dry_run",
    )
    assert result["attested"] is True
    assert result["proof"]["backup_schedules"] == {"resources": [PP_SCHEDULE]}
    assert result["proof"]["saved_backup_schedule"]["metadata"]["name"] == "acm-schedule"


def test_an_attempt_of_another_mode_is_not_current():
    _pp_refused(_pp_discovered_args(_pp_attempt("dry_run")))


def test_an_attempt_of_another_process_is_not_current(monkeypatch):
    """A record that outlived its ansible-playbook process, in a fact cache for example."""
    attempt = _pp_attempt()
    monkeypatch.setattr(f"{ACTION_MODULE}.invocation_id", lambda: "1@another-process")
    _pp_refused(_pp_discovered_args(attempt))


def test_inputs_hand_over_only_this_attempts_discovery():
    attempt = _pp_attempt()
    discovery = _pp_discovery(attempt)
    inputs = _pp_run({"primary_prep_proof": "inputs", "attempt": attempt, "discovery": discovery})
    assert inputs["backup_schedules"] == {"resources": [PP_SCHEDULE]}
    assert inputs["mch"] == PP_MCH
    assert inputs["saved_backup_schedule"]["spec"] == PP_SCHEDULE["spec"]

    other = _pp_discovery(_pp_attempt())
    _pp_refused({"primary_prep_proof": "inputs", "attempt": attempt, "discovery": other})
    _pp_refused({"primary_prep_proof": "inputs", "attempt": attempt, "discovery": {**discovery, "kind": "x"}})
    _pp_refused({"primary_prep_proof": "inputs", "attempt": {}, "discovery": discovery})


@pytest.mark.parametrize(
    "results",
    [
        [],
        [{"changed": True, "item": PP_SCHEDULE}, {"changed": True, "item": PP_SCHEDULE}],
        [{"failed": True, "item": PP_SCHEDULE}],
        [{"skipped": True, "item": PP_SCHEDULE}],
        [{"changed": True, "item": {"metadata": {"name": "another"}}}],
    ],
    ids=["none", "extra", "failed", "skipped", "other-schedule"],
)
def test_an_execute_patch_pause_requires_every_attested_schedule_patched(results):
    attempt = _pp_attempt()
    discovery = _pp_discovery(attempt)
    message = _pp_refused(_pp_patch_args(attempt, discovery, results=results))
    assert "PATCH" in message


@pytest.mark.parametrize(
    "operation",
    [{}, {"skipped": True}, {"failed": True, "operation": {"action": "patch"}}, {"operation": {"action": "x"}}],
    ids=["missing", "skipped", "failed", "unknown-action"],
)
def test_a_pause_without_its_planner_refuses(operation):
    attempt = _pp_attempt()
    discovery = _pp_discovery(attempt)
    args = {**_pp_patch_args(attempt, discovery), "operation": operation}
    assert "pause plan" in _pp_refused(args)


def test_a_pause_result_must_carry_the_planned_operation():
    attempt = _pp_attempt()
    discovery = _pp_discovery(attempt)
    args = _pp_patch_args(attempt, discovery)
    args["result"] = {"changed": True, "operation": {"action": "none"}}
    assert "pause result" in _pp_refused(args)


def test_a_preview_or_no_op_pause_attests_without_a_patch():
    attempt = _pp_attempt("dry_run")
    discovery = _pp_discovery(attempt, "dry_run")
    proof = _pp_run(_pp_patch_args(attempt, discovery, results=[]), "dry_run")["proof"]
    assert proof["kind"] == "primary_prep_pause"
    attempt = _pp_attempt()
    discovery = _pp_discovery(attempt)
    proof = _pp_run(_pp_patch_args(attempt, discovery, results=[], action="none"))["proof"]
    assert proof["saved_backup_schedule"]["metadata"]["name"] == "acm-schedule"


def test_publish_returns_the_result_only_for_this_attempts_pause():
    attempt = _pp_attempt()
    pause = _pp_pause(attempt, _pp_discovery(attempt))
    publish = {"primary_prep_proof": "publish", "attempt": attempt, "pause": pause, "changed": False}
    assert _pp_run(publish)["primary_prep_result"] == {"phase": "primary_prep", "status": "pass", "changed": True}
    _pp_refused({**publish, "pause": {}})
    _pp_refused({**publish, "attempt": _pp_attempt()})


@pytest.mark.parametrize("changed, expected", [(True, True), ("True", True), (False, False), ("False", False)])
def test_the_result_reports_a_change_of_the_other_steps(changed, expected):
    """ansible-core 2.16 hands a templated boolean over as text."""
    attempt = _pp_attempt()
    args = _pp_patch_args(attempt, _pp_discovery(attempt), results=[], action="none")
    args["result"]["changed"] = False
    pause = _pp_run(args)["proof"]
    result = _pp_run({"primary_prep_proof": "publish", "attempt": attempt, "pause": pause, "changed": changed})
    assert result["primary_prep_result"]["changed"] is expected


@pytest.mark.parametrize(
    "args",
    [
        {"primary_prep_proof": "seal"},
        {"primary_prep_proof": ["begin"]},
        {"primary_prep_proof": "begin", "checkpoint": {}},
        {"primary_prep_proof": "begin", "phase": "primary_prep", "status": "pass"},
    ],
)
def test_a_proof_operation_takes_only_its_own_arguments(args):
    result = _pp_run(args)
    assert result["failed"] is True and "primary_prep_proof takes" in result["msg"]


def _pp_pass_args(path, attempt, entry, pause):
    return {
        "phase": "primary_prep",
        "status": "pass",
        "checkpoint": _pp_checkpoint(path),
        "primary_prep_attempt": attempt,
        "primary_prep_entry": entry,
        "primary_prep_pause": pause,
        "operational_data": {"saved_backup_schedule": pause.get("saved_backup_schedule", "")},
    }


def _pp_bound_pass(tmp_path):
    path, _record = _write_checkpoint_with_lifecycle(tmp_path)
    attempt = _pp_attempt()
    pause = _pp_pause(attempt, _pp_discovery(attempt))
    entry = {"skipped_phase": False, "primary_prep_attempt": attempt["id"]}
    return path, attempt, entry, pause


def test_the_role_pass_with_this_attempts_entry_and_pause_records_the_saved_body(tmp_path):
    path, attempt, entry, pause = _pp_bound_pass(tmp_path)
    action = _pp_action(_pp_pass_args(path, attempt, entry, pause))
    result = action.run(task_vars=_task_vars_with_operation_identity())
    assert result.get("failed") is not True, result
    data = json.loads(path.read_text(encoding="utf-8"))
    assert "primary_prep" in data["completed_phases"]
    assert data["operational_data"]["saved_backup_schedule"]["metadata"]["name"] == "acm-schedule"


@pytest.mark.parametrize(
    "case", ["stale-attempt", "no-attempt", "no-entry", "skipped-entry", "other-entry", "stale-pause", "no-pause"]
)
def test_the_role_pass_refuses_evidence_of_another_or_no_attempt(tmp_path, case):
    path, attempt, entry, pause = _pp_bound_pass(tmp_path)
    play = "play-1"
    if case == "stale-attempt":
        play = "play-2"
    elif case == "no-attempt":
        attempt = {}
    elif case == "no-entry":
        entry = {}
    elif case == "skipped-entry":
        entry = {**entry, "skipped_phase": True}
    elif case == "other-entry":
        entry = {**entry, "primary_prep_attempt": "0" * 32}
    elif case == "stale-pause":
        other = _pp_attempt()
        pause = _pp_pause(other, _pp_discovery(other))
    elif case == "no-pause":
        pause = {}
    before = path.read_bytes()
    _pp_refused(_pp_pass_args(path, attempt, entry, pause), play_uuid=play)
    assert path.read_bytes() == before


@pytest.mark.parametrize(
    "phase, status, role_name",
    [
        ("primary_prep", "pass", None),
        ("primary_prep", "pass", "activation"),
        ("activation", "pass", "primary_prep"),
        ("primary_prep", "fail", "primary_prep"),
    ],
    ids=["direct-task", "other-role", "other-phase", "fail"],
)
def test_the_binding_arguments_belong_to_the_roles_own_enter_and_pass(tmp_path, phase, status, role_name):
    path, attempt, entry, pause = _pp_bound_pass(tmp_path)
    args = {**_pp_pass_args(path, attempt, entry, pause), "phase": phase, "status": status}
    before = path.read_bytes()
    with pytest.raises(AnsibleActionFail, match="only the primary_prep role's own enter and pass"):
        _pp_run(args, role_name=role_name)
    assert path.read_bytes() == before


def test_a_primary_prep_checkpoint_task_outside_the_role_needs_no_attempt(tmp_path):
    path, _record = _write_checkpoint_with_lifecycle(tmp_path)
    args = {"phase": "primary_prep", "status": "enter", "checkpoint": _pp_checkpoint(path)}
    result = _pp_action(args, role_name=None).run(task_vars=_task_vars_with_operation_identity())
    assert result.get("failed") is not True, result
    assert "primary_prep_attempt" not in result


def test_the_role_enter_belongs_to_the_current_attempt_with_checkpointing_disabled_too(tmp_path):
    path, _record = _write_checkpoint_with_lifecycle(tmp_path)
    before = path.read_bytes()
    enter = {"phase": "primary_prep", "status": "enter", "checkpoint": _pp_checkpoint(path, enabled=False)}
    _pp_refused(enter)
    _pp_refused({**enter, "primary_prep_attempt": _pp_attempt("dry_run")})
    attempt = _pp_attempt()
    result = _pp_run({**enter, "primary_prep_attempt": attempt})
    assert result["primary_prep_attempt"] == attempt["id"] and result["skipped_phase"] is False
    assert path.read_bytes() == before


def test_the_entry_decision_must_be_this_attempts_own():
    attempt = _pp_attempt()
    own = {"skipped_phase": False, "primary_prep_attempt": attempt["id"]}
    assert _pp_run({"primary_prep_proof": "entry", "attempt": attempt, "entry": own}) == {"changed": False}
    for entry in ({}, {**own, "primary_prep_attempt": "0" * 32}, {"skipped_phase": True}):
        assert "entry decision" in _pp_refused({"primary_prep_proof": "entry", "attempt": attempt, "entry": entry})
    _pp_refused({"primary_prep_proof": "entry", "attempt": attempt, "entry": own}, play_uuid="play-2")
