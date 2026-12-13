"""Raw Backup evidence and creation-boundary decisions, with no storage writes."""

import copy
import importlib
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import pytest

from lib.run_record import RunRecord
from lib.utils import StateManager

VECTORS = Path(__file__).parent / "fixtures/backup_continuity_compatibility.json"


def domain():
    try:
        return importlib.import_module("modules.backup_continuity")
    except ModuleNotFoundError:
        pytest.fail("The approved read-only Backup boundary decision is not implemented")


@pytest.mark.parametrize("case", json.loads(VECTORS.read_text()), ids=lambda c: c["id"])
def test_boundary_and_creation_vectors(case):
    owner = domain()
    original = copy.deepcopy(case)
    try:
        boundary = owner.resolve_enable_boundary(
            case["inputs"], observed_at=datetime.fromisoformat(case["observed_at"].replace("Z", "+00:00"))
        )
        proof = owner.validate_backup(
            case["backup"],
            enabled_at=boundary,
            observed_at=datetime.fromisoformat(case["observed_at"].replace("Z", "+00:00")),
        )
    except owner.BackupContinuityError as exc:
        assert exc.reason == case["reason"]
    else:
        assert case["reason"] is None
        assert proof["name"] == "acm-managed-clusters-proof"
    assert case == original


def test_primary_boundary_absent_uses_single_valid_enable_marker_without_write(tmp_path):
    state = StateManager(str(tmp_path / "state.json"))
    state.mark_step_completed("enable_backup_schedule")
    before = state.capture_state_snapshot()
    raw = Path(state.state_file).read_bytes()
    with patch.object(state, "save_state", side_effect=AssertionError("write")):
        evidence = RunRecord(state).backup_continuity_inputs()
        boundary = domain().resolve_enable_boundary(evidence, observed_at=datetime.now(timezone.utc))
    assert boundary.tzinfo is not None
    assert evidence["enabled_at_present"] is False
    assert state.capture_state_snapshot() == before and Path(state.state_file).read_bytes() == raw


@pytest.mark.parametrize("value", [None, "", False, 0, 42, {}, [], "invalid", "2026-10-17T10:00:00"])
def test_present_invalid_boundary_never_falls_back(tmp_path, value):
    state = StateManager(str(tmp_path / "state.json"))
    state._set_config("backup_schedule_enabled_at", value)
    state.mark_step_completed("enable_backup_schedule")
    inputs = RunRecord(state).backup_continuity_inputs()
    assert inputs["enabled_at_present"] is True and inputs["enabled_at"] == value
    with pytest.raises(domain().BackupContinuityError, match="invalid_enable_boundary"):
        domain().resolve_enable_boundary(inputs, observed_at=datetime.now(timezone.utc))


@pytest.mark.parametrize("steps", [[{"timestamp": "bad"}], [{"timestamp": "2026-10-17T10:00:00Z"}] * 2])
def test_duplicate_or_invalid_enable_markers_refuse(steps):
    with pytest.raises(domain().BackupContinuityError):
        domain().resolve_enable_boundary(
            {"enabled_at_present": False, "legacy_enable_steps": steps}, observed_at=datetime.now(timezone.utc)
        )


def test_current_flags_cannot_supply_boundary():
    with pytest.raises(domain().BackupContinuityError, match="missing_enable_boundary"):
        domain().resolve_enable_boundary(
            {"enabled_at_present": False, "restore_only": True, "now": "2026-10-17T10:00:00Z"},
            observed_at=datetime.now(timezone.utc),
        )


def test_creation_time_not_completion_time_controls_freshness():
    case = next(c for c in json.loads(VECTORS.read_text()) if c["id"] == "old-creation-new-completion")
    owner = domain()
    with pytest.raises(owner.BackupContinuityError, match="backup_predates_enable"):
        owner.validate_backup(
            case["backup"],
            enabled_at=datetime(2026, 10, 17, 10, tzinfo=timezone.utc),
            observed_at=datetime(2026, 10, 17, 11, tzinfo=timezone.utc),
        )


@pytest.mark.parametrize(
    "config,steps",
    [(None, []), ({}, None), ({}, [None]), ({}, [{"name": "enable_backup_schedule", "timestamp": None}])],
)
def test_malformed_raw_evidence_never_becomes_absence(tmp_path, config, steps):
    state = StateManager(str(tmp_path / "state.json"))
    state.state["config"] = config
    state.state["completed_steps"] = steps
    inputs = RunRecord(state).backup_continuity_inputs()
    with pytest.raises(domain().BackupContinuityError):
        domain().resolve_enable_boundary(inputs, observed_at=datetime.now(timezone.utc))


# The fixture retains real KubeClient discovery/strict producers, Finalization,
# RunRecord and StateManager; doubles exist only at transport and clock boundaries.
from tests.test_finalization_backup_strict import make_finalization, page


@pytest.mark.parametrize("recorded", [True, False])
def test_old_creation_cannot_be_reused_or_selected_from_later_completion(make_finalization, recorded):
    old = copy.deepcopy(make_finalization.old)
    old["status"]["completionTimestamp"] = make_finalization.new["metadata"]["creationTimestamp"]
    fin, transport = make_finalization([page([old])], [old])
    if recorded:
        fin.run_record.record_new_backup(old["metadata"]["name"])
    before = fin.state.capture_state_snapshot()
    with pytest.raises(Exception, match="backup_predates_enable|No qualifying"):
        fin._verify_new_backups(timeout=2)
    assert fin.state.capture_state_snapshot() == before
    assert any(r[0] == "LIST" for r in transport.requests)


@pytest.mark.parametrize("fault", [404, 403, "transport"])
def test_recorded_proof_named_transport_fault_never_substitutes_another_backup(make_finalization, fault):
    from kubernetes.client.rest import ApiException

    new = make_finalization.new
    error = RuntimeError("transport") if fault == "transport" else ApiException(status=fault)
    fin, transport = make_finalization([page([new])], [error])
    fin.run_record.record_new_backup(new["metadata"]["name"])
    before = fin.state.capture_state_snapshot()
    with pytest.raises(Exception, match="recorded_backup_unavailable"):
        fin._verify_new_backups(timeout=2)
    assert fin.state.capture_state_snapshot() == before
    assert any(r[0] == "GET" for r in transport.requests)


@pytest.mark.parametrize(
    "changed_field,changed_value",
    [
        ("uid", "replacement-uid"),
        ("creationTimestamp", "2020-01-01T00:00:00Z"),
        ("labels", {}),
    ],
)
def test_terminal_named_object_rechecks_uid_creation_and_ownership(make_finalization, changed_field, changed_value):
    new = copy.deepcopy(make_finalization.new)
    # A neutral name makes removal of the ownership label actually remove ownership.
    new["metadata"]["name"] = "proof-backup"
    terminal = copy.deepcopy(new)
    terminal["metadata"][changed_field] = changed_value
    fin, transport = make_finalization([page([new])], [terminal])
    with pytest.raises(Exception, match="backup_identity_changed|backup_predates_enable|backup_not_acm_owned"):
        fin._verify_new_backups(timeout=2)
    assert fin.run_record.new_backup() is None
    assert any(r[0] == "GET" for r in transport.requests)


def test_pending_backup_must_reach_clean_completion_with_same_uid(make_finalization):
    new = make_finalization.new
    pending = copy.deepcopy(new)
    pending["status"]["phase"] = "InProgress"
    fin, transport = make_finalization([page([pending])], [pending, new])
    fin._verify_new_backups(timeout=5)
    assert fin.run_record.new_backup() == new["metadata"]["name"]
    assert sum(r[0] == "GET" for r in transport.requests) == 2


def _phase_sequence(backup, phases):
    observed = []
    for phase in phases:
        item = copy.deepcopy(backup)
        item["status"]["phase"] = phase
        observed.append(item)
    return observed


def test_plugin_operations_wait_reaches_clean_completion_with_same_uid(make_finalization):
    new = make_finalization.new
    observed = _phase_sequence(new, ["New", "InProgress", "WaitingForPluginOperations", "Finalizing", "Completed"])
    fin, transport = make_finalization([page([observed[0]])], observed)
    fin._verify_new_backups(timeout=20)
    assert fin.run_record.new_backup() == new["metadata"]["name"]
    assert [r[1] for r in transport.requests if r[0] == "GET"] == [new["metadata"]["name"]] * 5


@pytest.mark.parametrize("failed", ["WaitingForPluginOperationsPartiallyFailed", "FinalizingPartiallyFailed"])
def test_partially_failed_intermediate_phase_refuses_without_waiting(make_finalization, failed):
    observed = _phase_sequence(make_finalization.new, ["New", "InProgress", failed, "PartiallyFailed"])
    fin, transport = make_finalization([page([observed[0]])], observed)
    with pytest.raises(Exception, match="backup_not_completed"):
        fin._verify_new_backups(timeout=20)
    assert fin.run_record.new_backup() is None
    assert sum(r[0] == "GET" for r in transport.requests) == 3


def _named_gets(transport, name):
    return [r[1] for r in transport.requests if r[0] == "GET" and r[1] == name]


def test_queued_backup_is_followed_to_clean_completion_with_same_uid(make_finalization):
    new = make_finalization.new
    observed = _phase_sequence(new, ["New", "Queued", "ReadyToStart", "InProgress", "Completed"])
    fin, transport = make_finalization([page([observed[0]])], observed)
    fin._verify_new_backups(timeout=20)
    assert fin.run_record.new_backup() == new["metadata"]["name"]
    assert [r[1] for r in transport.requests if r[0] == "GET"] == [new["metadata"]["name"]] * 5


@pytest.mark.parametrize(
    "phase", ["New", "Queued", "ReadyToStart", "InProgress", "WaitingForPluginOperations", "Finalizing"]
)
def test_earliest_candidate_first_seen_in_flight_is_selected(make_finalization, phase):
    new = make_finalization.new
    observed = _phase_sequence(new, [phase, "Completed"])
    fin, transport = make_finalization([page([observed[0]])], observed)
    fin._verify_new_backups(timeout=20)
    assert fin.run_record.new_backup() == new["metadata"]["name"]
    assert _named_gets(transport, new["metadata"]["name"]) == [new["metadata"]["name"]] * 2


def test_earlier_failed_validation_backup_is_skipped_for_a_later_completed_one(make_finalization):
    failed = copy.deepcopy(make_finalization.new)
    failed["status"]["phase"] = "FailedValidation"
    later = copy.deepcopy(make_finalization.new)
    later["metadata"].update(
        name="acm-resources-later", uid="later-uid", creationTimestamp=datetime.now(timezone.utc).isoformat()
    )
    fin, transport = make_finalization([page([failed, later])], [later])
    fin._verify_new_backups(timeout=2)
    assert fin.run_record.new_backup() == later["metadata"]["name"]
    assert [r[1] for r in transport.requests if r[0] == "GET"] == [later["metadata"]["name"]]


def test_recorded_name_queued_on_entry_is_followed(make_finalization):
    new = make_finalization.new
    observed = _phase_sequence(new, ["Queued", "Completed"])
    fin, transport = make_finalization([page([observed[0]])], observed)
    fin.run_record.record_new_backup(new["metadata"]["name"])
    fin._verify_new_backups(timeout=20)
    assert fin.run_record.new_backup() == new["metadata"]["name"]
    assert _named_gets(transport, new["metadata"]["name"]) == [new["metadata"]["name"]] * 2


def test_failed_validation_after_queue_refuses_without_waiting(make_finalization):
    # Velero 1.18 validates at ReadyToStart, so a queued Backup can still fail validation.
    observed = _phase_sequence(make_finalization.new, ["New", "Queued", "ReadyToStart", "FailedValidation"])
    fin, transport = make_finalization([page([observed[0]])], observed)
    with pytest.raises(Exception, match="backup_not_completed"):
        fin._verify_new_backups(timeout=20)
    assert fin.run_record.new_backup() is None
    assert sum(r[0] == "GET" for r in transport.requests) == 4


def test_unknown_phase_after_queued_refuses_without_waiting(make_finalization):
    observed = _phase_sequence(make_finalization.new, ["Queued", "Paused"])
    fin, transport = make_finalization([page([observed[0]])], observed)
    with pytest.raises(Exception, match="backup_not_completed"):
        fin._verify_new_backups(timeout=20)
    assert fin.run_record.new_backup() is None
    assert sum(r[0] == "GET" for r in transport.requests) == 2


def test_backup_stuck_in_queued_ends_in_timeout_refusal(make_finalization):
    queued = _phase_sequence(make_finalization.new, ["Queued"])
    fin, transport = make_finalization([page(queued)], queued)
    with pytest.raises(Exception, match="verification timeout"):
        fin._verify_new_backups(timeout=5)
    assert fin.run_record.new_backup() is None
    assert sum(r[0] == "GET" for r in transport.requests) > 1


def test_terminal_disappearance_never_falls_back_to_cached_pending_object(make_finalization):
    from kubernetes.client.rest import ApiException

    new = copy.deepcopy(make_finalization.new)
    new["status"]["phase"] = "InProgress"
    fin, _ = make_finalization([page([new])], [new, ApiException(status=404)])
    with pytest.raises(Exception, match="recorded_backup_unavailable"):
        fin._verify_new_backups(timeout=5)
    assert fin.run_record.new_backup() is None


@pytest.mark.parametrize("name", [None, "", False, 0, [], {}])
def test_present_malformed_recorded_name_never_selects_replacement(make_finalization, name):
    fin, _ = make_finalization([page([make_finalization.new])])
    fin.state._set_config("post_switchover_backup_name", name)
    before = fin.state.capture_state_snapshot()
    with pytest.raises(Exception, match="invalid_backup_identity"):
        fin._verify_new_backups(timeout=5)
    assert fin.state.capture_state_snapshot() == before


@pytest.mark.parametrize("phase,errors", [("Failed", 0), ("PartiallyFailed", 1), ("Completed", 1)])
@pytest.mark.parametrize("sibling_first", [False, True])
def test_unnamed_selection_proves_earliest_detectable_without_unrelated_health_veto(
    make_finalization, phase, errors, sibling_first
):
    selected = copy.deepcopy(make_finalization.new)
    sibling = copy.deepcopy(selected)
    sibling["metadata"].update(
        name="acm-resources-unrelated", uid="unrelated-uid", creationTimestamp=datetime.now(timezone.utc).isoformat()
    )
    sibling["status"].update(phase=phase, errors=errors)
    inventory = [sibling, selected] if sibling_first else [selected, sibling]
    fin, transport = make_finalization([page(inventory)], [selected])
    fin._verify_new_backups(timeout=2)
    assert fin.run_record.new_backup() == selected["metadata"]["name"]
    assert [r[1] for r in transport.requests if r[0] == "GET"] == [selected["metadata"]["name"]]


@pytest.mark.parametrize("recorded", [False, True])
def test_selected_unhealthy_candidate_never_falls_back_to_healthy_sibling(make_finalization, recorded):
    selected = copy.deepcopy(make_finalization.new)
    selected["status"]["errors"] = 1
    later = copy.deepcopy(selected)
    later["metadata"].update(
        name="acm-resources-later", uid="later-uid", creationTimestamp=datetime.now(timezone.utc).isoformat()
    )
    later["status"]["errors"] = 0
    fin, _ = make_finalization([page([later, selected])], [selected])
    if recorded:
        fin.run_record.record_new_backup(selected["metadata"]["name"])
    before = fin.state.capture_state_snapshot()
    with pytest.raises(Exception, match="backup_errors"):
        fin._verify_new_backups(timeout=2)
    assert fin.state.capture_state_snapshot() == before


def test_lone_failed_backup_cannot_be_selected_as_continuity(make_finalization):
    failed = copy.deepcopy(make_finalization.new)
    failed["status"]["phase"] = "Failed"
    fin, _ = make_finalization([page([failed])], [failed])
    with pytest.raises(Exception, match="No qualifying|backup_not_completed"):
        fin._verify_new_backups(timeout=2)
    assert fin.run_record.new_backup() is None


# #682: Velero's BackupStorageLocation sync recreates a Backup taken elsewhere with a new
# creationTimestamp but copies its status, including startTimestamp, from object storage.


def _synced_old_backup(make_finalization, created):
    synced = copy.deepcopy(make_finalization.old)
    synced["metadata"].update(name="acm-managed-clusters-synced", uid="synced-uid", creationTimestamp=created)
    return synced


def _serve_by_name(transport, *backups):
    by_name = {b["metadata"]["name"]: b for b in backups}

    def get(**kwargs):
        transport.requests.append(("GET", kwargs["name"]))
        return copy.deepcopy(by_name[kwargs["name"]])

    transport.get_namespaced_custom_object = get


@pytest.mark.parametrize("synced_first", [True, False])
def test_synced_old_backup_is_skipped_for_the_genuine_new_one(make_finalization, synced_first):
    new = make_finalization.new
    # Created after the enable and before the genuine Backup, so creation time alone selects it.
    created = datetime.fromisoformat(new["metadata"]["creationTimestamp"]) - timedelta(milliseconds=500)
    synced = _synced_old_backup(make_finalization, created.isoformat())
    inventory = [synced, new] if synced_first else [new, synced]
    fin, transport = make_finalization([page(inventory)])
    _serve_by_name(transport, synced, new)
    fin._verify_new_backups(timeout=2)
    assert fin.run_record.new_backup() == new["metadata"]["name"]
    assert [r[1] for r in transport.requests if r[0] == "GET"] == [new["metadata"]["name"]]


def test_lone_synced_old_backup_never_certifies_continuity(make_finalization):
    synced = _synced_old_backup(make_finalization, make_finalization.new["metadata"]["creationTimestamp"])
    fin, transport = make_finalization([page([synced])])
    _serve_by_name(transport, synced)
    with pytest.raises(Exception, match="No qualifying new backup"):
        fin._verify_new_backups(timeout=2)
    assert fin.run_record.new_backup() is None
    assert not [r for r in transport.requests if r[0] == "GET"]


def test_recorded_synced_old_backup_refuses_as_predating_enable(make_finalization):
    synced = _synced_old_backup(make_finalization, make_finalization.new["metadata"]["creationTimestamp"])
    fin, _ = make_finalization([page([synced])], [synced])
    fin.run_record.record_new_backup(synced["metadata"]["name"])
    before = fin.state.capture_state_snapshot()
    with pytest.raises(Exception, match="backup_predates_enable"):
        fin._verify_new_backups(timeout=2)
    assert fin.state.capture_state_snapshot() == before


def test_completed_backup_without_start_time_refuses(make_finalization):
    new = copy.deepcopy(make_finalization.new)
    del new["status"]["startTimestamp"]
    fin, _ = make_finalization([page([new])], [new])
    with pytest.raises(Exception, match="invalid_backup_start"):
        fin._verify_new_backups(timeout=2)
    assert fin.run_record.new_backup() is None


def test_age_limit_applies_even_when_completion_precedes_the_enable(make_finalization):
    # Inconsistent but representable timestamps: only the age limit can refuse this Backup.
    new = copy.deepcopy(make_finalization.new)
    new["status"]["completionTimestamp"] = make_finalization.old["status"]["completionTimestamp"]
    fin, _ = make_finalization([page([new])], [new])
    with pytest.raises(Exception, match="backup_too_old"):
        fin._prove_backup_continuity(timeout=2, max_age_seconds=600)
