# SPDX-License-Identifier: MIT
"""#517 case 3: the Argo CD evidence argocd_manage carries, and the re-pause marker it may clear.

The operations run through the checkpoint action, with the role entry, include chain and play of
the task as the engine presents them. The runtime counterparts are in
``tests/integration/test_journal_rescue_runtime.py``.
"""

import json

import pytest
from ansible.errors import AnsibleActionFail

from ansible_collections.tomazb.acm_switchover.plugins.plugin_utils.protected_inputs import (
    REFUSAL_PROOF,
    REFUSAL_RESULT_KEY,
)
from ansible_collections.tomazb.acm_switchover.tests.unit.plugins.action.argocd_replay_helpers import (
    ArgoCDRole,
    begun_replay,
    complete_replay,
    in_hub_include,
    in_recovery_file,
    recovery_role,
)
from ansible_collections.tomazb.acm_switchover.tests.unit.plugins.action.test_checkpoint_phase_runtime import (
    _first_journal,
    _make_checkpoint_action,
    _stored,
    _task_vars_with_operation_identity,
    _write_phase_checkpoint,
)

RESTORE_ONLY = {"restore_only": True}
APP = {
    "metadata": {"namespace": "argocd", "name": "acm-app"},
    "spec": {"syncPolicy": {"automated": {"prune": True}}},
}
PAUSED_APP = {**APP, "spec": {"syncPolicy": {}}}


def _marker(phase="activation"):
    return {"failed_phase": phase, "recorded_at": "2026-10-01T00:00:00+00:00"}


def _marked(tmp_path, *, run_id="r"):
    data = {"migration_backups": _first_journal(), "argocd_repause_required": _marker()}
    if run_id is not None:
        data["argocd_run_id"] = run_id
    return _write_phase_checkpoint(tmp_path, data=data)


def _checkpoint(path, **changes):
    return {"enabled": True, "backend": "file", "path": str(path), **changes}


def _vars(mode="execute", **operation):
    task_vars = _task_vars_with_operation_identity(mode=mode)
    task_vars["acm_switchover_operation"] = {**task_vars["acm_switchover_operation"], **operation}
    return task_vars


def _refused(action, task_vars=None):
    with pytest.raises(AnsibleActionFail) as excinfo:
        action.run(task_vars=task_vars or _vars())
    assert excinfo.value.result[REFUSAL_RESULT_KEY] == REFUSAL_PROOF, str(excinfo.value)
    assert excinfo.value.__cause__ is None
    return str(excinfo.value)


# --- begin -------------------------------------------------------------------------------------


def _begin(path, phase="activation", **where):
    args = {"argocd_proof": "begin", "phase": phase, "checkpoint": _checkpoint(path)}
    return in_recovery_file(_make_checkpoint_action(args), **where)


@pytest.mark.parametrize("operation, hubs", [({}, ["primary", "secondary"]), (RESTORE_ONLY, ["secondary"])])
def test_a_replay_is_bound_to_the_recorded_obligation_and_the_hubs_of_the_operation(tmp_path, operation, hubs):
    path = _marked(tmp_path)
    before = path.read_bytes()
    result = _begin(path).run(task_vars=_vars(**operation))
    assert result["changed"] is False
    assert result["proof"]["hubs"] == hubs
    assert result["proof"]["outcomes"] == {}
    assert result["proof"]["obligation"] == {
        "path": str(path),
        "marker": _marker(),
        "operation_identity": _stored(path)["operation_identity"],
        "run_id": "r",
    }
    # Every attempt is a fresh one.
    assert _begin(path).run(task_vars=_vars(**operation))["proof"]["id"] != result["proof"]["id"]
    assert path.read_bytes() == before


def test_a_replay_begins_only_for_the_phase_the_checkpoint_records(tmp_path):
    path = _marked(tmp_path)
    assert "does not record" in _refused(_begin(path, "finalization"))
    unmarked = _write_phase_checkpoint(tmp_path, data={"migration_backups": _first_journal()})
    assert "does not record" in _refused(_begin(unmarked))


@pytest.mark.parametrize("tasks_from", [None, "main", "pause", "discover"])
def test_a_replay_begins_only_in_the_recovery_file(tmp_path, tasks_from):
    _refused(_begin(_marked(tmp_path), role=recovery_role(tasks_from=tasks_from)))


@pytest.mark.parametrize("changes", [{"enabled": False}, {"backend": "database"}, {"path": "../outside.json"}])
def test_a_replay_needs_the_file_checkpoint_that_holds_the_marker(tmp_path, changes):
    action = _begin(_marked(tmp_path))
    action._task.args["checkpoint"].update(changes)
    result = action.run(task_vars=_vars())
    assert result["failed"] is True and "proof" not in result


@pytest.mark.parametrize(
    "args", [{"argocd_proof": "seal"}, {"argocd_proof": ["begin"]}, {"argocd_proof": "require", "phase": "activation"}]
)
def test_an_unknown_operation_or_argument_is_an_ordinary_failure(args):
    result = in_recovery_file(_make_checkpoint_action(args)).run(task_vars=_vars())
    assert result["failed"] is True and "argocd_proof takes" in result["msg"]


# --- each hub's include seals its discovery and attests its own outcome ------------------------


def _discovered(hub="primary", *, status="ok", applications=(APP,), **where):
    args = {"argocd_proof": "discovered", "hub": hub, "status": status, "applications": list(applications)}
    return in_hub_include(_make_checkpoint_action(args), **where)


def _sealed(hub="primary", **kwargs):
    return _discovered(hub, **kwargs).run(task_vars=_vars())["proof"]


def _attest(replay, discovery, hub="primary", *, where=None, **overrides):
    args = {
        "argocd_proof": "attest",
        "replay": replay,
        "hub": hub,
        "discovery": discovery,
        "run_id": "r",
        "target": _vars()["acm_switchover_hubs"].get(hub),
        "pause_results": {"results": [{"item": APP, "changed": True}]},
        "post_pause": {"results": [{"item": APP, "resources": [PAUSED_APP]}]},
        **overrides,
    }
    return in_hub_include(_make_checkpoint_action(args), **(where or {}))


def test_a_hub_that_paused_and_reread_its_applications_attests_the_run_id_it_used(tmp_path):
    replay = begun_replay(_marked(tmp_path))
    result = _attest(replay, _sealed()).run(task_vars=_vars())
    assert result == {
        "changed": False,
        "proof": {**replay, "outcomes": {"primary": {"outcome": "paused", "run_id": "r"}}},
    }


_SKIPPED = {"skipped": True}


@pytest.mark.parametrize(
    "overrides",
    [
        {"pause_results": _SKIPPED},
        {"pause_results": {"results": [{"item": APP, **_SKIPPED}]}},
        {"pause_results": {"results": [{"item": APP, "failed": True}]}},
        {"pause_results": {"results": [{"item": {"metadata": {"namespace": "argocd", "name": "other"}}}]}},
        {"post_pause": {"results": [{"item": APP, "resources": [APP]}]}},
        {"post_pause": {"results": [{"item": APP, "resources": []}]}},
        {"post_pause": {"results": []}},
        {"run_id": ""},
        {"run_id": None},
        {"target": {"kubeconfig": "./kubeconfigs/rogue", "context": "primary-hub"}},
        {"target": {"kubeconfig": "", "context": ""}},
        {"target": None},
    ],
    ids=[
        "loop-skipped",
        "not-patched",
        "patch-failed",
        "other-application",
        "still-automated",
        "gone",
        "not-reread",
        "no-run-id",
        "null-run-id",
        "other-target",
        "empty-target",
        "no-target",
    ],
)
def test_an_unproved_hub_pause_does_not_attest(tmp_path, overrides):
    _refused(_attest(begun_replay(_marked(tmp_path)), _sealed(), **overrides))


def test_live_absence_and_an_already_paused_hub_attest_without_a_run_id(tmp_path):
    nothing = {"run_id": "", "pause_results": {}, "post_pause": {}}
    replay = begun_replay(_marked(tmp_path))
    absent = _attest(replay, _sealed(status="absent", applications=()), **nothing).run(task_vars=_vars())["proof"]
    discovery = _sealed("secondary", applications=(PAUSED_APP,))
    both = _attest(absent, discovery, "secondary", **nothing).run(task_vars=_vars())["proof"]
    assert both["outcomes"] == {
        "primary": {"outcome": "absent", "run_id": ""},
        "secondary": {"outcome": "already_paused", "run_id": ""},
    }


def test_a_failed_advisory_discovery_reaches_the_resume_gate_but_never_proves_a_re_pause(tmp_path):
    failed = _sealed(status="error", applications=())
    assert _require(failed).run(task_vars=_vars()) == {"changed": False}
    _refused(_attest(begun_replay(_marked(tmp_path)), failed, run_id="", pause_results={}, post_pause={}))


def test_a_hub_attests_once_and_only_from_its_own_entrys_discovery(tmp_path):
    replay, discovery = begun_replay(_marked(tmp_path)), _sealed()
    attested = _attest(replay, discovery).run(task_vars=_vars())["proof"]
    _refused(_attest(attested, discovery))
    _refused(_attest(replay, discovery, "secondary"))
    _refused(_attest(replay, _sealed(hub_role=ArgoCDRole("another-entry"))))
    _refused(_attest(replay, {}))


def test_a_hub_outside_the_operation_does_not_attest(tmp_path):
    replay = begun_replay(_marked(tmp_path), operation=RESTORE_ONLY)
    assert replay["hubs"] == ["secondary"]
    _refused(_attest(replay, _sealed()))


def test_a_missing_or_foreign_replay_does_not_attest(tmp_path):
    path = _marked(tmp_path)
    _refused(_attest({}, _sealed()))
    _refused(_attest(begun_replay(path, play_uuid="play-2"), _sealed()))
    _refused(_attest(begun_replay(path, role=recovery_role("another-recovery")), _sealed()))


@pytest.mark.parametrize("parent", [ArgoCDRole("caller"), ArgoCDRole("caller", "resume")])
def test_outside_a_recovery_include_a_pause_attests_nothing(tmp_path, parent):
    action = _attest(begun_replay(_marked(tmp_path)), _sealed(), where={"parent": parent})
    assert action.run(task_vars=_vars()) == {"changed": False}


def test_the_recovery_files_own_early_discovery_attests_nothing(tmp_path):
    where = {"hub_role": ArgoCDRole("hub-entry", "discover")}
    action = _attest(begun_replay(_marked(tmp_path)), _sealed(**where), where=where)
    assert action.run(task_vars=_vars()) == {"changed": False}


# --- a pause or resume acts only on its own entry's discovery ------------------------------------


def _require(discovery, hub="primary", **where):
    args = {"argocd_proof": "require", "hub": hub, "discovery": discovery}
    return in_hub_include(_make_checkpoint_action(args), **where)


def test_an_action_on_a_hub_needs_this_role_entrys_discovery_of_that_hub():
    discovery = _sealed()
    assert _require(discovery).run(task_vars=_vars()) == {"changed": False}
    for action in (
        _require({}),
        _require(discovery, "secondary"),
        _require(discovery, play_uuid="play-2"),
        _require(discovery, hub_role=ArgoCDRole("another-entry")),
        _require({**discovery, "kind": "argocd_repause_attempt"}),
    ):
        assert "Run the role from its entry point" in _refused(action)


@pytest.mark.parametrize("mode, check_mode", [("execute", True), ("dry_run", False), ("validate", False)])
def test_only_a_preview_mode_goes_without_evidence(mode, check_mode):
    action = _require({})
    action._play_context.check_mode = check_mode
    if mode == "execute":
        _refused(action)
    else:
        assert action.run(task_vars=_vars(mode)) == {"changed": False}


@pytest.mark.parametrize("status, applications", [("failed", []), (None, []), ("ok", None), ("ok", {})])
def test_a_failed_or_malformed_discovery_is_not_sealed(status, applications):
    action = _discovered()
    action._task.args.update(status=status, applications=applications)
    _refused(action)


@pytest.mark.parametrize("operation", ["discovered", "require", "attest"])
def test_argocd_evidence_belongs_to_the_argocd_role(operation):
    class Local(ArgoCDRole):
        _role_collection = None

    action = in_hub_include(_make_checkpoint_action({"argocd_proof": operation}), hub_role=Local())
    assert "outside this collection's argocd_manage role" in _refused(action)


# --- the clear needs the complete replay ---------------------------------------------------------


def _clear(path, replay, **where):
    args = {"clear_argocd_repause": True, "checkpoint": _checkpoint(path)}
    if replay is not None:
        args["replay"] = replay
    return in_recovery_file(_make_checkpoint_action(args), **where)


def _kept(path, action, task_vars=None):
    before = path.read_bytes()
    message = _refused(action, task_vars)
    assert path.read_bytes() == before
    return message


@pytest.mark.parametrize("replay", [None, {}, "", {"kind": "argocd_repause_attempt"}])
def test_a_clear_without_a_replay_keeps_the_marker(tmp_path, replay):
    path = _marked(tmp_path)
    _kept(path, _clear(path, replay))


@pytest.mark.parametrize("tasks_from", [None, "main", "journal_rescue"])
def test_a_clear_outside_the_recovery_file_keeps_the_marker(tmp_path, tasks_from):
    path = _marked(tmp_path)
    replay = complete_replay(path)
    _kept(path, _clear(path, replay, role=recovery_role(tasks_from=tasks_from)))


@pytest.mark.parametrize("where", [{"play_uuid": "play-2"}, {"role": recovery_role("another-recovery")}])
def test_a_replay_of_another_play_or_role_entry_keeps_the_marker(tmp_path, where):
    path = _marked(tmp_path)
    _kept(path, _clear(path, complete_replay(path, **where)))


def test_a_partial_or_padded_replay_keeps_the_marker(tmp_path):
    path = _marked(tmp_path)
    replay = complete_replay(path)
    outcomes = replay["outcomes"]
    for changed in ({"secondary": outcomes["secondary"]}, {**outcomes, "rogue": outcomes["primary"]}):
        assert "not every hub proved its re-pause" in _kept(path, _clear(path, {**replay, "outcomes": changed}))


@pytest.mark.parametrize(
    "change",
    [
        lambda stored: stored["operational_data"]["argocd_repause_required"].update(recorded_at="2026-10-02T00:00:00Z"),
        lambda stored: stored["operational_data"].update(argocd_run_id="other"),
        lambda stored: stored["operation_identity"].update(primary_cluster_uid="OTHER"),
    ],
    ids=["marker", "run-id", "identity"],
)
def test_a_checkpoint_that_changed_since_the_replay_began_keeps_the_marker(tmp_path, change):
    path = _marked(tmp_path)
    replay = complete_replay(path)
    stored = _stored(path)
    change(stored)
    path.write_text(json.dumps(stored), encoding="utf-8")
    assert "the checkpoint changed" in _kept(path, _clear(path, replay))


def test_hubs_paused_under_another_or_under_two_run_ids_keep_the_marker(tmp_path):
    path = _marked(tmp_path, run_id="recorded")
    assert "different run IDs" in _kept(path, _clear(path, complete_replay(path, run_id="other")))
    path = _marked(tmp_path, run_id=None)
    replay = complete_replay(path, run_id="one")
    replay["outcomes"]["secondary"]["run_id"] = "two"
    assert "different run IDs" in _kept(path, _clear(path, replay))


def test_a_restore_only_replay_does_not_clear_a_switchovers_obligation(tmp_path):
    path = _marked(tmp_path)
    replay = complete_replay(path, operation=RESTORE_ONLY)
    _kept(path, _clear(path, replay))
    assert _clear(path, replay).run(task_vars=_vars(**RESTORE_ONLY))["changed"] is True
    assert "argocd_repause_required" not in _stored(path)["operational_data"]


# --- the phase write keeps the run ID of the obligation ------------------------------------------


def _pass(path, run_id, *, phase="activation"):
    return _make_checkpoint_action(
        {
            "phase": phase,
            "status": "pass",
            "checkpoint": _checkpoint(path),
            "operational_data": {"argocd_run_id": run_id},
        }
    )


def _fail(path, run_id, *, phase="activation"):
    return _make_checkpoint_action(
        {
            "phase": phase,
            "status": "fail",
            "checkpoint": _checkpoint(path),
            "error": "transient error",
            "operational_data": {"argocd_run_id": run_id},
        }
    )


def test_a_phase_write_cannot_replace_the_run_id_a_recorded_marker_binds(tmp_path):
    path = _marked(tmp_path, run_id="recorded")
    assert "checkpoint is unchanged" in _kept(path, in_recovery_file(_fail(path, "other")))


@pytest.mark.parametrize("written", ["recorded", ""])
def test_a_phase_fail_write_of_the_bound_or_no_run_id_proceeds(tmp_path, written):
    path = _marked(tmp_path, run_id="recorded")
    result = in_recovery_file(_fail(path, written)).run(task_vars=_vars())
    assert result.get("failed") is not True, result
    assert _stored(path)["operational_data"]["argocd_run_id"] == "recorded"


@pytest.mark.parametrize("phase", ["activation", "post_activation", "finalization"])
def test_a_pending_repause_marker_refuses_pass_and_update_until_cleared(tmp_path, phase):
    path = _marked(tmp_path, run_id="recorded")
    msg = _kept(path, in_recovery_file(_pass(path, "recorded", phase=phase)))
    assert "pending Argo CD re-pause marker" in msg

    update_action = _make_checkpoint_action(
        {
            "phase": phase,
            "status": "update",
            "checkpoint": _checkpoint(path),
            "operational_data": {"migration_backups": {"run_id": "r1"}},
        }
    )
    msg_update = _kept(path, in_recovery_file(update_action))
    assert "pending Argo CD re-pause marker" in msg_update

    # Non-mutating modes and status: enter remain allowed over a pending marker.
    dry_result = in_recovery_file(_pass(path, "recorded", phase=phase)).run(task_vars=_vars(mode="dry_run"))
    assert dry_result.get("failed") is not True, dry_result
    enter_action = _make_checkpoint_action({"phase": phase, "status": "enter", "checkpoint": _checkpoint(path)})
    enter_result = in_recovery_file(enter_action).run(task_vars=_vars())
    assert enter_result.get("failed") is not True, enter_result


def test_attest_outside_repause_recovery_still_requires_discovery_proof(tmp_path):
    action = _attest(begun_replay(_marked(tmp_path)), {}, where={"parent": ArgoCDRole("caller")})
    _refused(action)


@pytest.mark.parametrize("recorded, bound", [(None, "minted"), ("recorded", "recorded")])
def test_after_the_clear_this_play_writes_only_the_run_id_the_replay_used(tmp_path, recorded, bound):
    path = _marked(tmp_path, run_id=recorded)
    cleared = _clear(path, complete_replay(path, run_id=bound)).run(task_vars=_vars())
    assert cleared["argocd_run_id_binding"]["run_id"] == bound
    task_vars = {**_vars(), "_argocd_repause_cleared": cleared}
    _kept(path, in_recovery_file(_pass(path, "other")), task_vars)
    result = in_recovery_file(_pass(path, bound)).run(task_vars=task_vars)
    assert result.get("failed") is not True, result
    # The binding of one play says nothing about a later play's own run.
    later = in_recovery_file(_pass(path, "next-run"), play_uuid="play-2").run(task_vars=task_vars)
    assert later.get("failed") is not True, later


@pytest.mark.parametrize(
    ("mode", "check_mode"),
    [("dry_run", False), ("validate", False), ("execute", True)],
    ids=["dry-run", "validate", "check-mode"],
)
def test_argocd_proof_begin_does_not_preserve_corrupt_checkpoint_in_non_mutating_modes(tmp_path, mode, check_mode):
    path = tmp_path / "corrupt-checkpoint.json"
    path.write_text("{not-json", encoding="utf-8")
    action = in_recovery_file(
        _make_checkpoint_action({"argocd_proof": "begin", "phase": "activation", "checkpoint": _checkpoint(path)})
    )
    action._play_context.check_mode = check_mode
    result = action.run(task_vars=_vars(mode=mode))
    assert result.get("failed") is True
    assert list(tmp_path.glob("corrupt-checkpoint.json.corrupt-*")) == []


def test_argocd_proof_begin_and_clear_render_templated_restore_only(tmp_path):
    from ansible_collections.tomazb.acm_switchover.tests.unit.plugins.plugin_utils.test_protected_inputs import (
        trust_as_template,
    )

    path = _marked(tmp_path)
    task_vars = {
        **_vars(),
        "restore_flag": True,
        "acm_switchover_operation": {"restore_only": trust_as_template("{{ restore_flag }}")},
    }
    action = in_recovery_file(
        _make_checkpoint_action({"argocd_proof": "begin", "phase": "activation", "checkpoint": _checkpoint(path)})
    )
    action._templar.available_variables = task_vars
    begun = action.run(task_vars=task_vars)
    assert begun["proof"]["hubs"] == ["secondary"]

    secondary = _attest(
        begun["proof"],
        _sealed("secondary"),
        hub="secondary",
        where={"parent": recovery_role()},
    ).run(
        task_vars=task_vars
    )["proof"]
    clear_action = _clear(path, secondary)
    clear_action._templar.available_variables = task_vars
    cleared = clear_action.run(task_vars=task_vars)
    assert cleared.get("failed") is not True and cleared["changed"] is True
