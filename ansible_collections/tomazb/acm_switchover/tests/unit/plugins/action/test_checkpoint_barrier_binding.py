# SPDX-License-Identifier: MIT
"""#646: what the preflight identity barrier accepts, and what an enter reports and reads."""

import json
from pathlib import Path

import pytest
from ansible.errors import AnsibleActionFail

from ansible_collections.tomazb.acm_switchover.plugins.action import checkpoint_phase
from ansible_collections.tomazb.acm_switchover.plugins.action.checkpoint_phase import (
    COLLECTION_ROOT,
    REWIND_FENCE_FACT,
    collection_version,
)
from ansible_collections.tomazb.acm_switchover.tests.unit.plugins.action.test_checkpoint_phase_runtime import (
    _BOUND_UIDS,
    _COLLECTION_VERSION,
    _MCO_KEY,
    _bound_checkpoint,
    _dir_snapshot,
    _enter_action,
    _first_journal,
    _identity_barrier_args,
    _make_checkpoint_action,
    _run_barrier_with_live_uids,
    _stored,
    _task_vars_for_mode,
    _task_vars_with_operation_identity,
    _write_phase_checkpoint,
)

MISMATCH = "Checkpoint operation identity does not match the current execution."
UNCOMPARED_SCHEMA = 'The checkpoint schema_version is not "2.0"'
FULL_RESET = "To start a new execution, run preflight with checkpoint.reset: true"
OTHER_SECONDARY = {**_BOUND_UIDS, "secondary": "OTHER-CLUSTER"}
OTHER_PRIMARY = {**_BOUND_UIDS, "primary": "OTHER-CLUSTER"}
RUN_MODES = pytest.mark.parametrize(
    "mode, check_mode",
    [("execute", False), ("dry_run", False), ("validate", False), ("execute", True)],
    ids=["execute", "dry_run", "validate", "check"],
)


@pytest.fixture(autouse=True)
def _module_environment_checked_elsewhere(monkeypatch):
    """#669: the K8S_AUTH_* module-environment check before each live identity read has its own
    tests (test_checkpoint_phase_k8s_auth_env.py); the tests here pin the read itself."""
    monkeypatch.setattr(
        checkpoint_phase.ActionModule,
        "_refuse_k8s_auth_in_module_environment",
        lambda self, role, module_task_vars, tmp: None,
    )


def _recorded(tmp_path, *, uids=None, completed=(), journal=False, **update):
    """Barrier arguments for the live hubs, over a checkpoint bound to ``uids``."""
    args = _identity_barrier_args(tmp_path)
    _bound_checkpoint(tmp_path, args, uids or _BOUND_UIDS)
    path = tmp_path / "checkpoint.json"
    record = {**_stored(path), "phase": "activation", "completed_phases": list(completed), **update}
    if journal:
        record["operational_data"]["migration_backups"] = _first_journal()
    path.write_text(json.dumps(record))
    return args, path


def _barrier(args, *, mode="execute", check_mode=False):
    args["execution"]["mode"] = mode
    action = _make_checkpoint_action(args)
    action._play_context.check_mode = check_mode
    return _run_barrier_with_live_uids(action, _task_vars_for_mode(mode))


# Items 1 and comment 2: a rewind at the barrier excuses only what it prunes.


@RUN_MODES
@pytest.mark.parametrize("uids", [OTHER_SECONDARY, OTHER_PRIMARY], ids=["secondary", "primary"])
@pytest.mark.parametrize(
    "completed, reset_from, journal",
    [
        pytest.param(("preflight", "primary_prep"), "activation", False, id="prunes-nothing"),
        pytest.param((), "preflight", False, id="preflight-not-completed"),
        pytest.param(("preflight", "primary_prep"), "primary_prep", False, id="keeps-preflight"),
        pytest.param(("preflight", "primary_prep", "activation"), "activation", True, id="journal-activation"),
        pytest.param(
            ("preflight", "primary_prep", "activation", "post_activation"),
            "post_activation",
            True,
            id="journal-post-activation",
        ),
        pytest.param(("preflight", "primary_prep", "activation"), "finalization", True, id="journal-prunes-nothing"),
        pytest.param(("preflight", "primary_prep", "activation"), "preflight", True, id="journal-preflight"),
    ],
)
def test_a_rewind_does_not_carry_the_checkpoint_to_other_hubs(
    tmp_path, completed, reset_from, journal, uids, mode, check_mode
):
    args, _path = _recorded(tmp_path, uids=uids, completed=completed, journal=journal)
    args["checkpoint"]["reset_from"] = reset_from
    before = _dir_snapshot(tmp_path)

    result = _barrier(args, mode=mode, check_mode=check_mode)

    assert result.get("failed") is True, result
    assert MISMATCH in result["msg"]
    assert f"{FULL_RESET}{', which discards the recorded migration journal' if journal else ''}." in result["msg"]
    assert _dir_snapshot(tmp_path) == before


@pytest.mark.parametrize("journal", [True, False], ids=["journal", "journal-free"])
def test_the_full_reset_is_the_way_to_other_hubs(tmp_path, journal):
    args, path = _recorded(
        tmp_path, uids=OTHER_SECONDARY, completed=("preflight", "primary_prep", "activation"), journal=journal
    )
    args["checkpoint"].update(reset=True, reset_from="activation")

    result = _barrier(args)

    assert result.get("failed") is not True, result
    assert _stored(path)["operation_identity"]["secondary_cluster_uid"] == "LIVE-SECONDARY"
    assert _stored(path)["completed_phases"] == []
    assert "migration_backups" not in _stored(path)["operational_data"]


@RUN_MODES
@pytest.mark.parametrize("uids", [OTHER_SECONDARY, OTHER_PRIMARY], ids=["secondary", "primary"])
@pytest.mark.parametrize(
    "owed",
    [
        {},
        {"auto_import_strategy_changed": True},
        {"argocd_repause_required": {"failed_phase": "activation", "recorded_at": "2026-12-01T00:00:00+00:00"}},
    ],
    ids=["nothing-owed", "auto-import-reset", "argocd-repause"],
)
def test_a_rewind_of_preflight_does_not_bind_other_hubs(tmp_path, owed, uids, mode, check_mode):
    """It prunes every phase, but keeps operational_data, which is owed to the recorded hubs."""
    args, _path = _recorded(tmp_path, uids=uids, completed=("preflight", "primary_prep"), operational_data=owed)
    args["checkpoint"]["reset_from"] = "preflight"
    before = _dir_snapshot(tmp_path)

    result = _barrier(args, mode=mode, check_mode=check_mode)

    assert result.get("failed") is True, result
    assert MISMATCH in result["msg"] and f"{FULL_RESET}." in result["msg"]
    assert _dir_snapshot(tmp_path) == before


@RUN_MODES
@pytest.mark.parametrize("change", ["none", "operation", "context"])
@pytest.mark.parametrize(
    "journal, reset_from", [(True, "activation"), (False, "activation"), (False, "primary_prep"), (False, "preflight")]
)
def test_a_rewind_on_the_recorded_hubs_stays_allowed(tmp_path, reset_from, journal, change, mode, check_mode):
    """The cluster UIDs say which hubs: a context renamed on the same clusters names the same hubs."""
    completed = ("preflight", "primary_prep", "activation", "post_activation")
    args, path = _recorded(tmp_path, completed=completed, journal=journal)
    args["checkpoint"]["reset_from"] = reset_from
    if change == "operation":
        args["operation"]["old_hub_action"] = "none"
    if change == "context":
        args["hubs"]["secondary"]["context"] = "renamed-hub"

    result = _barrier(args, mode=mode, check_mode=check_mode)

    assert result.get("failed") is not True, result
    if mode == "execute" and not check_mode:
        stored = _stored(path)
        assert stored["completed_phases"] == list(completed[: completed.index(reset_from)])
        assert stored["operation_identity"]["old_hub_action"] == args["operation"]["old_hub_action"]
        assert stored["operation_identity"]["secondary_context"] == args["hubs"]["secondary"]["context"]
        assert ("migration_backups" in stored["operational_data"]) is journal


@RUN_MODES
@pytest.mark.parametrize("journal", [True, False], ids=["journal", "journal-free"])
def test_a_rewind_that_prunes_nothing_does_not_excuse_another_operation(tmp_path, journal, mode, check_mode):
    """It passed the barrier, and the first journal write refused it without a way out."""
    args, _path = _recorded(
        tmp_path, completed=("preflight", "primary_prep", "activation", "post_activation"), journal=journal
    )
    args["checkpoint"]["reset_from"] = "finalization"
    args["operation"]["old_hub_action"] = "none"
    before = _dir_snapshot(tmp_path)

    result = _barrier(args, mode=mode, check_mode=check_mode)

    assert result.get("failed") is True, result
    assert MISMATCH in result["msg"]
    assert "Run again with the hubs and the operation the checkpoint records." in result["msg"]
    assert _dir_snapshot(tmp_path) == before


@RUN_MODES
@pytest.mark.parametrize("reset_from", ["preflight", "primary_prep", "activation"])
def test_a_rewind_does_not_bind_completed_phases_that_name_no_hub(tmp_path, reset_from, mode, check_mode):
    args, _path = _recorded(tmp_path, completed=("preflight", "primary_prep"), operation_identity=None)
    args["checkpoint"]["reset_from"] = reset_from
    before = _dir_snapshot(tmp_path)

    result = _barrier(args, mode=mode, check_mode=check_mode)

    assert result.get("failed") is True, result
    assert "Checkpoint has completed phases but no operation identity" in result["msg"]
    assert _dir_snapshot(tmp_path) == before


# Item 2 and comment 3: the barrier refuses a schema it cannot compare.

_ABSENT = object()


@RUN_MODES
@pytest.mark.parametrize("uids", [_BOUND_UIDS, OTHER_SECONDARY], ids=["recorded-hubs", "other-hub"])
@pytest.mark.parametrize("completed", [(), ("preflight", "primary_prep")], ids=["nothing-completed", "completed"])
@pytest.mark.parametrize("reset_from", [None, "preflight", "activation"])
@pytest.mark.parametrize(
    "schema", ["3.0", "1.0", 2.0, None, _ABSENT], ids=["unknown", "legacy", "number", "null", "absent"]
)
def test_the_preflight_barrier_refuses_another_schema(tmp_path, schema, reset_from, completed, uids, mode, check_mode):
    args, path = _recorded(tmp_path, uids=uids, completed=completed)
    record = {**_stored(path), "schema_version": schema}
    if schema is _ABSENT:
        del record["schema_version"]
    path.write_text(json.dumps(record))
    if reset_from:
        args["checkpoint"]["reset_from"] = reset_from
    before = _dir_snapshot(tmp_path)

    result = _barrier(args, mode=mode, check_mode=check_mode)

    assert result.get("failed") is True, result
    assert UNCOMPARED_SCHEMA in result["msg"] and FULL_RESET in result["msg"]
    assert _dir_snapshot(tmp_path) == before


@pytest.mark.parametrize("schema", ["3.0", "1.0", 2.0, None])
def test_the_full_reset_discards_another_schema(tmp_path, schema):
    args, path = _recorded(tmp_path, completed=("preflight",), journal=True, schema_version=schema)
    args["checkpoint"]["reset"] = True

    result = _barrier(args)

    assert result.get("failed") is not True, result
    assert _stored(path)["schema_version"] == "2.0"
    assert _stored(path)["completed_phases"] == []
    assert _stored(path)["operational_data"] == {}


# Comment 1: identity_barrier that is not a boolean.


@pytest.mark.parametrize("value", ["true", "True", "false", "yes", "", 1, 0, None, [], [True]])
@pytest.mark.parametrize(
    "extra",
    [{}, {"phase": "activation"}, {"clear_argocd_repause": True}, {"read_facts": True}, {"teardown_record": {}}],
    ids=["preflight", "activation", "clear-repause", "read-facts", "teardown-record"],
)
def test_an_identity_barrier_that_is_not_a_boolean_is_refused(tmp_path, extra, value):
    args, _path = _recorded(tmp_path, uids=OTHER_SECONDARY, completed=("preflight",))
    before = _dir_snapshot(tmp_path)
    action = _make_checkpoint_action({**args, **extra, "identity_barrier": value})

    result = _run_barrier_with_live_uids(action, _task_vars_for_mode("execute"))

    assert result == {"failed": True, "msg": f"identity_barrier must be true or false, not {value!r}."}
    action._execute_module.assert_not_called()
    assert _dir_snapshot(tmp_path) == before


def test_an_identity_barrier_of_false_is_the_ordinary_enter(tmp_path):
    path = _write_phase_checkpoint(tmp_path)
    action = _enter_action(path)
    action._task.args["identity_barrier"] = False
    assert action.run(task_vars=_task_vars_for_mode("execute")).get("failed") is not True


# Item 4: a preview cannot show a run that starts with a reset.


@pytest.mark.parametrize("existing", [True, False], ids=["checkpoint", "no-checkpoint"])
@pytest.mark.parametrize(
    "mode, check_mode", [("dry_run", False), ("dry_run", True), ("execute", True), ("validate", True)]
)
def test_a_preview_refuses_the_full_reset(tmp_path, mode, check_mode, existing):
    args, path = _recorded(tmp_path, completed=("preflight", "primary_prep", "activation"))
    if not existing:
        path.unlink()
    args["checkpoint"]["reset"] = True
    before = _dir_snapshot(tmp_path)

    result = _barrier(args, mode=mode, check_mode=check_mode)

    assert result.get("failed") is True, result
    assert "checkpoint.reset: true cannot be combined with dry_run or check mode" in result["msg"]
    assert _dir_snapshot(tmp_path) == before


@pytest.mark.parametrize("uids", [_BOUND_UIDS, OTHER_SECONDARY], ids=["recorded-hubs", "other-hub"])
@pytest.mark.parametrize("schema", ["2.0", "3.0"])
def test_validate_accepts_the_full_reset_and_reports_no_skipped_phase(tmp_path, schema, uids):
    args, _path = _recorded(tmp_path, uids=uids, completed=("preflight", "primary_prep"), schema_version=schema)
    args["checkpoint"]["reset"] = True
    before = _dir_snapshot(tmp_path)

    result = _barrier(args, mode="validate")

    assert result.get("failed") is not True, result
    assert result["skipped_phase"] is False and result["changed"] is False
    assert _dir_snapshot(tmp_path) == before


@pytest.mark.parametrize("mode, check_mode", [("dry_run", False), ("execute", True)])
def test_a_preview_accepts_a_reset_where_there_is_no_checkpoint_to_discard(tmp_path, mode, check_mode):
    args = _identity_barrier_args(tmp_path, enabled=False)
    args["checkpoint"]["reset"] = True
    assert _barrier(args, mode=mode, check_mode=check_mode).get("failed") is not True


# Item 3: the facts an enter publishes, read where fact injection is off.


def _invocation(path, steps, *, injected):
    """Enters and passes of one ansible-playbook process, with its facts where Ansible puts them."""
    task_vars = {**_task_vars_with_operation_identity(), "ansible_facts": {}}
    for phase, status in steps:
        result = _enter_action(path, phase=phase, status=status, reset_from="primary_prep").run(
            task_vars=dict(task_vars)
        )
        assert result.get("failed") is not True, result
        facts = result.get("ansible_facts") or {}
        task_vars["ansible_facts"] = {**task_vars["ansible_facts"], **facts}
        if injected:
            task_vars.update(facts)
    return task_vars


@pytest.mark.parametrize("injected", [True, False], ids=["injected", "not-injected"])
def test_the_rewind_and_the_resume_record_apply_once_without_fact_injection(tmp_path, injected):
    path = _write_phase_checkpoint(tmp_path, completed=("preflight", "primary_prep", "activation"), data={})

    task_vars = _invocation(
        path,
        [("preflight", "enter"), ("primary_prep", "enter"), ("primary_prep", "pass"), ("activation", "enter")],
        injected=injected,
    )

    assert (REWIND_FENCE_FACT in task_vars) is injected and REWIND_FENCE_FACT in task_vars["ansible_facts"]
    assert _stored(path)["completed_phases"] == ["preflight", "primary_prep"]
    # The run resumed at primary_prep; activation is a later phase of the same run.
    assert _stored(path)["operational_data"]["resume_summary"] == {"resume_start_phase": "primary_prep"}


def test_a_fact_of_another_process_fences_nothing_without_fact_injection(tmp_path):
    path = _write_phase_checkpoint(tmp_path, completed=("preflight", "primary_prep"), data={})
    stale = {REWIND_FENCE_FACT: f"1@long-gone:{path}:primary_prep"}
    _enter_action(path, phase="preflight", reset_from="primary_prep").run(
        task_vars={**_task_vars_with_operation_identity(), "ansible_facts": stale}
    )
    assert _stored(path)["completed_phases"] == ["preflight"]


# Item 5: an enter reports changed when, and only when, it changed the file.


@RUN_MODES
@pytest.mark.parametrize(
    "case, completed, reset, written",
    [
        ("missing file", None, {}, True),
        ("plain resume", ("preflight",), {}, False),
        ("pruning rewind", ("preflight", "primary_prep"), {"reset_from": "primary_prep"}, True),
        ("rewind that prunes nothing", ("preflight", "primary_prep"), {"reset_from": "activation"}, False),
    ],
)
def test_the_barrier_reports_changed_when_it_writes(tmp_path, case, completed, reset, written, mode, check_mode):
    if completed is None:
        args, path = _identity_barrier_args(tmp_path), tmp_path / "checkpoint.json"
    else:
        args, path = _recorded(tmp_path, completed=completed)
    args["checkpoint"].update(reset)

    def written_at():
        return (path.stat().st_ino, path.stat().st_mtime_ns) if path.exists() else None

    before = written_at()

    result = _barrier(args, mode=mode, check_mode=check_mode)

    expected = written and mode == "execute" and not check_mode
    assert result["changed"] is expected, (case, result)
    assert (before != written_at()) is expected, case


@pytest.mark.parametrize(
    "phase, recorded_phase, written",
    [("activation", "primary_prep", True), ("activation", "activation", False), ("primary_prep", "activation", False)],
    ids=["moves-the-phase", "entered-again", "completed"],
)
def test_a_later_enter_reports_changed_when_it_writes(tmp_path, phase, recorded_phase, written):
    path = _write_phase_checkpoint(tmp_path, phase=recorded_phase)
    task_vars = _task_vars_with_operation_identity()
    # Fence the resume record, which is a write of its own.
    first = _enter_action(path, phase="activation").run(task_vars=dict(task_vars))
    task_vars.update(first["ansible_facts"])
    path.write_text(json.dumps({**_stored(path), "phase": recorded_phase}))
    before = path.read_bytes()

    result = _enter_action(path, phase=phase).run(task_vars=task_vars)

    assert first["changed"] is True
    assert result["changed"] is written
    assert (path.read_bytes() != before) is written


def test_an_enter_that_drops_legacy_identity_fields_reports_changed(tmp_path):
    args, path = _recorded(tmp_path, completed=("preflight",))
    record = _stored(path)
    record["operation_identity"]["primary_kubeconfig"] = "/old/path"
    path.write_text(json.dumps(record))

    assert _barrier(args)["changed"] is True
    assert "primary_kubeconfig" not in _stored(path)["operation_identity"]


# Item 6: the version of the collection is part of the identity.


def _versioned(tmp_path, version, **kwargs):
    args, path = _recorded(tmp_path, **kwargs)
    record = _stored(path)
    record["operation_identity"]["collection_version"] = version
    path.write_text(json.dumps(record))
    return args, path


def test_a_new_checkpoint_records_the_version_of_the_collection(tmp_path):
    args = _identity_barrier_args(tmp_path)
    assert _barrier(args).get("failed") is not True
    recorded = _stored(tmp_path / "checkpoint.json")["operation_identity"]["collection_version"]
    assert recorded == _COLLECTION_VERSION and recorded


def test_no_task_argument_changes_the_recorded_version(tmp_path):
    args = {**_identity_barrier_args(tmp_path), "collection_version": "0.0.1"}
    action = _make_checkpoint_action(args)
    _run_barrier_with_live_uids(
        action, {**_task_vars_for_mode("execute"), "acm_switchover_collection_version": "0.0.1"}
    )
    identity = _stored(tmp_path / "checkpoint.json")["operation_identity"]
    assert identity["collection_version"] == _COLLECTION_VERSION


@RUN_MODES
@pytest.mark.parametrize("uids", [_BOUND_UIDS, OTHER_SECONDARY], ids=["recorded-hubs", "other-hub"])
@pytest.mark.parametrize("journal", [True, False], ids=["journal", "journal-free"])
def test_a_checkpoint_without_a_version_continues_and_records_it(tmp_path, journal, uids, mode, check_mode):
    """Every build before #646 recorded an empty version."""
    args, path = _versioned(
        tmp_path, "", uids=uids, completed=("preflight", "primary_prep", "activation"), journal=journal
    )
    before, files = _stored(path), _dir_snapshot(tmp_path)

    result = _barrier(args, mode=mode, check_mode=check_mode)

    if uids is OTHER_SECONDARY:
        assert result.get("failed") is True and MISMATCH in result["msg"], result
        assert _dir_snapshot(tmp_path) == files
        return
    assert result.get("failed") is not True, result
    if mode != "execute" or check_mode:
        assert _dir_snapshot(tmp_path) == files
        return
    assert result["changed"] is True
    after = _stored(path)
    assert after.pop("updated_at") != before.pop("updated_at", None)
    before["operation_identity"]["collection_version"] = _COLLECTION_VERSION
    assert after == before
    # Once recorded, it is not written again.
    assert _barrier(args)["changed"] is False


def test_completing_the_identity_keeps_the_phase_the_run_is_in(tmp_path):
    """Finalization's retry reads it: a skipped preflight must not become the current phase."""
    args, path = _versioned(tmp_path, "", completed=("preflight", "primary_prep", "activation", "post_activation"))
    record = _stored(path)
    record.update(phase="finalization", phase_status="fail")
    record["operation_identity"]["primary_kubeconfig"] = "/legacy/path"
    path.write_text(json.dumps(record))

    assert _barrier(args).get("failed") is not True

    after = _stored(path)
    assert (after["phase"], after["phase_status"]) == ("finalization", "fail")
    assert after["operation_identity"]["collection_version"] == _COLLECTION_VERSION
    assert "primary_kubeconfig" not in after["operation_identity"]


@RUN_MODES
@pytest.mark.parametrize("phase, proof", [("activation", False), ("finalization", False), ("activation", True)])
@pytest.mark.parametrize("version, refused", [("", False), ("0.0.1", True)], ids=["empty", "other"])
def test_a_proof_applies_the_version_rule_and_writes_nothing(
    tmp_path, version, refused, phase, proof, mode, check_mode
):
    args, _path = _versioned(tmp_path, version, completed=("activation",), journal=True)
    args["phase"] = phase
    if proof:
        args["proof_hubs"] = ["primary", "secondary"]
    before = _dir_snapshot(tmp_path)

    result = _barrier(args, mode=mode, check_mode=True)

    assert (result.get("failed") is True) is refused, result
    assert _dir_snapshot(tmp_path) == before


@RUN_MODES
@pytest.mark.parametrize("journal", [True, False], ids=["journal", "journal-free"])
@pytest.mark.parametrize("reset_from", [None, "preflight", "activation"])
def test_another_version_is_refused_with_both_ways_out(tmp_path, reset_from, journal, mode, check_mode):
    args, _path = _versioned(tmp_path, "0.0.1", completed=("preflight", "primary_prep", "activation"), journal=journal)
    if reset_from:
        args["checkpoint"]["reset_from"] = reset_from
    before = _dir_snapshot(tmp_path)

    result = _barrier(args, mode=mode, check_mode=check_mode)

    assert result == {
        "failed": True,
        "msg": (
            f"The checkpoint was recorded by version 0.0.1 of this collection, and this is version "
            f"{_COLLECTION_VERSION}. To continue it, install version 0.0.1. {FULL_RESET}"
            f"{', which discards the recorded migration journal' if journal else ''}."
        ),
    }
    assert _dir_snapshot(tmp_path) == before


def test_the_full_reset_replaces_a_checkpoint_of_another_version(tmp_path):
    args, path = _versioned(tmp_path, "0.0.1", completed=("preflight",))
    args["checkpoint"]["reset"] = True
    assert _barrier(args).get("failed") is not True
    assert _stored(path)["operation_identity"]["collection_version"] == _COLLECTION_VERSION


def _standalone(path, status="enter"):
    action = _make_checkpoint_action(
        {
            "phase": "decommission",
            "status": status,
            "standalone_decommission_identity": True,
            "checkpoint": {"enabled": True, "backend": "file", "path": str(path)},
        }
    )
    # A standalone transition is refused without the operator's confirmation (#517).
    task_vars = {**_task_vars_with_operation_identity(), "acm_switchover_decommission": {"confirmed": True}}
    return _run_barrier_with_live_uids(action, task_vars)


def test_a_standalone_decommission_applies_the_version_rule(tmp_path):
    path = tmp_path / "checkpoint.json"
    assert _standalone(path).get("failed") is not True
    record = _stored(path)
    assert record["operation_identity"]["collection_version"] == _COLLECTION_VERSION

    record["operation_identity"]["collection_version"] = ""
    path.write_text(json.dumps(record))
    assert _standalone(path).get("failed") is not True
    assert _stored(path)["operation_identity"]["collection_version"] == _COLLECTION_VERSION

    record["operation_identity"]["collection_version"] = "0.0.1"
    path.write_text(json.dumps(record))
    before = _dir_snapshot(tmp_path)
    result = _standalone(path)
    assert result.get("failed") is True
    assert "To continue it, install version 0.0.1." in result["msg"]
    # Both reset options are refused on this path, so the message must not name one.
    assert "checkpoint.reset" not in result["msg"] and "remove, rename or repoint the checkpoint" in result["msg"]
    assert _dir_snapshot(tmp_path) == before


@pytest.mark.parametrize("schema", ["1.0", "3.0", 2.0, None])
@pytest.mark.parametrize("status", ["enter", "pass", "fail", "reset"])
@pytest.mark.parametrize("phase", ["decommission", "activation"], ids=["standalone-record", "switchover-record"])
@pytest.mark.parametrize("completed", [[], ["preflight"]], ids=["nothing-completed", "completed"])
@pytest.mark.parametrize("uid", [None, "OTHER-CLUSTER"], ids=["recorded-hub", "other-hub"])
def test_a_standalone_decommission_refuses_another_schema(tmp_path, uid, completed, phase, status, schema):
    path = tmp_path / "checkpoint.json"
    assert _standalone(path).get("failed") is not True
    record = _stored(path)
    record.update(schema_version=schema, phase=phase, completed_phases=completed)
    if uid:
        record["operation_identity"]["primary_cluster_uid"] = uid
    path.write_text(json.dumps(record))
    before = _dir_snapshot(tmp_path)

    result = _standalone(path, status)

    assert result == {
        "failed": True,
        "msg": (
            'The checkpoint schema_version is not "2.0", so the hub identity it records cannot be compared with the '
            "live hubs. Refused. To start a new standalone decommission, remove, rename or repoint the checkpoint "
            "file, which discards its teardown records."
        ),
    }
    assert _dir_snapshot(tmp_path) == before


@RUN_MODES
@pytest.mark.parametrize("schema, refused", [("1.0", True), ("3.0", True), (None, True), ("2.0", False)])
def test_a_teardown_record_is_not_written_over_another_schema(tmp_path, schema, refused, mode, check_mode):
    path = tmp_path / "checkpoint.json"
    assert _standalone(path).get("failed") is not True
    path.write_text(json.dumps({**_stored(path), "schema_version": schema}))
    before = _dir_snapshot(tmp_path)
    checkpoint = {"enabled": True, "backend": "file", "path": str(path)}
    record = {"key": _MCO_KEY, "expected_uid": "mco-uid-1", "phase": "delete_started"}

    write = _make_checkpoint_action({"checkpoint": checkpoint, "teardown_record": record})
    write._play_context.check_mode = check_mode
    result = write.run(task_vars=_task_vars_for_mode(mode))

    assert (result.get("failed") is True) is refused, result
    if refused:
        assert UNCOMPARED_SCHEMA in result["msg"] and "remove, rename or repoint the checkpoint file" in result["msg"]
        assert _dir_snapshot(tmp_path) == before
    # Reading the facts stays possible: the playbooks do it before any identity proof.
    read = _make_checkpoint_action({"checkpoint": checkpoint, "read_facts": True})
    assert read.run(task_vars=_task_vars_for_mode(mode)).get("failed") is not True


def _metadata(root: Path, manifest=None, galaxy=None) -> Path:
    if manifest is not None:
        (root / "MANIFEST.json").write_text(manifest, encoding="utf-8")
    if galaxy is not None:
        (root / "galaxy.yml").write_text(galaxy, encoding="utf-8")
    return root


def test_the_version_comes_from_the_checkout_or_the_installed_collection(tmp_path):
    assert (COLLECTION_ROOT / "galaxy.yml").is_file()
    assert collection_version() == _COLLECTION_VERSION
    installed = json.dumps({"collection_info": {"version": "3.4.5"}, "version": "not this one"})
    assert collection_version(_metadata(tmp_path, manifest=installed)) == "3.4.5"
    assert collection_version(_metadata(tmp_path, galaxy="version: 9.9.9\n")) == "3.4.5"
    (tmp_path / "MANIFEST.json").unlink()
    assert collection_version(tmp_path) == "9.9.9"


@pytest.mark.parametrize(
    "manifest, galaxy",
    [
        (None, None),
        ("{not json", None),
        ("[]", None),
        ("{}", None),
        (json.dumps({"collection_info": None}), None),
        (json.dumps({"collection_info": {"version": ""}}), None),
        (json.dumps({"version": "1.2.3"}), None),
        (None, "version:\n"),
        (None, "version: 2.0\n"),
        (None, "version: ' '\n"),
        (None, "- list\n"),
        (None, "a: [\n"),
    ],
)
def test_an_unknown_version_fails_instead_of_recording_an_empty_one(tmp_path, manifest, galaxy):
    with pytest.raises(AnsibleActionFail, match="Cannot read the version of this collection"):
        collection_version(_metadata(tmp_path, manifest, galaxy))


def test_metadata_that_is_not_text_fails_the_same_way(tmp_path):
    (tmp_path / "MANIFEST.json").write_bytes(b"\xff\xfe\x00")
    with pytest.raises(AnsibleActionFail, match="Cannot read the version of this collection"):
        collection_version(tmp_path)


def test_the_barrier_saves_nothing_without_a_version(tmp_path, monkeypatch):
    unversioned = tmp_path / "unversioned"
    unversioned.mkdir()
    checkpoint_dir = tmp_path / "state"
    checkpoint_dir.mkdir()
    monkeypatch.setattr(collection_version, "__defaults__", (unversioned,))
    with pytest.raises(AnsibleActionFail, match="Cannot read the version of this collection"):
        _barrier(_identity_barrier_args(checkpoint_dir))
    assert list(checkpoint_dir.iterdir()) == []
