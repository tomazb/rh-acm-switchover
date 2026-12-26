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


# #238: Stale post-enable Backups (with or without recorded_name) and hourly cron cadence.


def _make_backup(name, *, created, started=None, completed=None, phase="Completed", errors=0, labeled=True, uid=None):
    started = created if started is None else started
    status = {"phase": phase, "errors": errors, "warnings": 0}
    if started is not None:
        status["startTimestamp"] = started
    if completed is not None:
        status["completionTimestamp"] = completed
    metadata = {
        "name": name,
        "namespace": "open-cluster-management-backup",
        "uid": uid or f"{name}-uid",
        "resourceVersion": "12",
        "creationTimestamp": created,
    }
    if labeled:
        metadata["labels"] = {"cluster.open-cluster-management.io/backup-schedule-type": "managedClusters"}
    return {"apiVersion": "velero.io/v1", "kind": "Backup", "metadata": metadata, "status": status}


def _serve_by_name_strict(transport, *backups):
    from kubernetes.client.rest import ApiException

    by_name = {b["metadata"]["name"]: b for b in backups}

    def get(**kwargs):
        transport.requests.append(("GET", kwargs["name"]))
        if kwargs["name"] not in by_name:
            raise ApiException(status=404, reason="Not Found")
        return copy.deepcopy(by_name[kwargs["name"]])

    transport.get_namespaced_custom_object = get


@pytest.mark.parametrize(
    ("schedule_expr", "first_age_minutes"),
    [
        ("*/15 * * * *", 30),
        ("0 */2 * * *", 135),
        ("0 * * * *", 75),
        ("0 * * * *", 15),
    ],
)
def test_unnamed_delayed_retry_rolls_past_healthy_stale_earliest_backup(
    make_finalization, schedule_expr, first_age_minutes
):
    """#238: Delayed retry with no recorded_name succeeds when a fresh healthy Backup exists."""
    now = datetime.now(timezone.utc)
    enabled = (now - timedelta(minutes=first_age_minutes + 5)).isoformat()
    first_ts = (now - timedelta(minutes=first_age_minutes)).isoformat()
    fresh_ts = (now - timedelta(minutes=1)).isoformat()

    earliest = _make_backup("acm-managed-clusters-earliest", created=first_ts, completed=first_ts)
    fresh = _make_backup("acm-managed-clusters-fresh", created=fresh_ts, completed=fresh_ts)

    fin, transport = make_finalization([page([earliest, fresh])])
    fin.run_record.record_backup_watch_started(enabled)
    fin._cached_schedules = [{"metadata": {"name": "schedule-rhacm"}, "spec": {"veleroSchedule": schedule_expr}}]
    _serve_by_name_strict(transport, earliest, fresh)

    fin._verify_new_backups(timeout=5)

    # For 0 * * * * at 15 min, 15m < 4200s (70m), so earliest is itself still fresh!
    expected = (
        earliest["metadata"]["name"]
        if (schedule_expr == "0 * * * *" and first_age_minutes == 15)
        else fresh["metadata"]["name"]
    )
    assert fin.run_record.new_backup() == expected


def test_unnamed_delayed_retry_follows_in_flight_backup_after_stale_earliest(make_finalization):
    """When earliest post-enable Backup is healthy-but-stale and a newer Backup is InProgress, track it."""
    now = datetime.now(timezone.utc)
    enabled = (now - timedelta(minutes=45)).isoformat()
    stale_ts = (now - timedelta(minutes=40)).isoformat()
    fresh_ts = (now - timedelta(seconds=30)).isoformat()

    stale = _make_backup("acm-managed-clusters-stale", created=stale_ts, completed=stale_ts)
    in_progress = _make_backup("acm-managed-clusters-running", created=fresh_ts, phase="InProgress")
    completed = _make_backup("acm-managed-clusters-running", created=fresh_ts, completed=fresh_ts, phase="Completed")

    fin, transport = make_finalization([page([stale, in_progress])], [in_progress, completed])
    fin.run_record.record_backup_watch_started(enabled)
    fin._cached_schedules = [{"metadata": {"name": "schedule-rhacm"}, "spec": {"veleroSchedule": "*/15 * * * *"}}]

    fin._verify_new_backups(timeout=10)

    assert fin.run_record.new_backup() == "acm-managed-clusters-running"
    assert [r[1] for r in transport.requests if r[0] == "GET"] == ["acm-managed-clusters-running"] * 2


def test_unnamed_delayed_retry_lone_stale_backup_still_refuses_backup_too_old(make_finalization):
    now = datetime.now(timezone.utc)
    enabled = (now - timedelta(minutes=45)).isoformat()
    stale_ts = (now - timedelta(minutes=40)).isoformat()
    stale = _make_backup("acm-managed-clusters-stale", created=stale_ts, completed=stale_ts)

    fin, transport = make_finalization([page([stale])])
    fin.run_record.record_backup_watch_started(enabled)
    fin._cached_schedules = [{"metadata": {"name": "schedule-rhacm"}, "spec": {"veleroSchedule": "*/15 * * * *"}}]
    _serve_by_name_strict(transport, stale)

    with pytest.raises(Exception, match="backup_too_old"):
        fin._verify_new_backups(timeout=5)
    assert fin.run_record.new_backup() is None


@pytest.mark.parametrize("fault", ["errors", "malformed_completion"])
def test_unnamed_unhealthy_or_malformed_stale_earliest_is_never_skipped_for_fresh_sibling(make_finalization, fault):
    """Fail-closed: an unhealthy or chronology-malformed earliest Backup cannot be bypassed as stale."""
    now = datetime.now(timezone.utc)
    enabled = (now - timedelta(minutes=45)).isoformat()
    stale_ts = (now - timedelta(minutes=40)).isoformat()
    fresh_ts = (now - timedelta(minutes=1)).isoformat()

    earliest = _make_backup(
        "acm-managed-clusters-earliest",
        created=stale_ts,
        completed="not-a-timestamp" if fault == "malformed_completion" else stale_ts,
        errors=1 if fault == "errors" else 0,
    )
    fresh = _make_backup("acm-managed-clusters-fresh", created=fresh_ts, completed=fresh_ts)

    fin, transport = make_finalization([page([earliest, fresh])])
    fin.run_record.record_backup_watch_started(enabled)
    fin._cached_schedules = [{"metadata": {"name": "schedule-rhacm"}, "spec": {"veleroSchedule": "*/15 * * * *"}}]
    _serve_by_name_strict(transport, earliest, fresh)

    expected_reason = "backup_errors" if fault == "errors" else "invalid_backup_status"
    with pytest.raises(Exception, match=expected_reason):
        fin._verify_new_backups(timeout=5)
    assert fin.run_record.new_backup() is None


def test_recorded_stale_backup_rolls_forward_by_effective_timestamp_not_name_order(make_finalization):
    """#238: Stale recorded Backup rolls forward to newest qualifying Backup by effective timestamp."""
    now = datetime.now(timezone.utc)
    enabled = (now - timedelta(minutes=90)).isoformat()
    stale_ts = (now - timedelta(minutes=80)).isoformat()
    # Alphabetically larger name completed earlier; alphabetically smaller name completed later.
    mid_created = (now - timedelta(minutes=4)).isoformat()
    mid_completed = (now - timedelta(minutes=3)).isoformat()
    newest_created = (now - timedelta(minutes=5)).isoformat()
    newest_completed = (now - timedelta(minutes=1)).isoformat()

    recorded = _make_backup("acm-managed-clusters-recorded", created=stale_ts, completed=stale_ts)
    older_replacement = _make_backup(
        "acm-resources-z-older", created=mid_created, started=mid_created, completed=mid_completed
    )
    newest_replacement = _make_backup(
        "acm-credentials-a-newest", created=newest_created, started=newest_created, completed=newest_completed
    )

    fin, transport = make_finalization([page([recorded, older_replacement, newest_replacement])])
    fin.run_record.record_backup_watch_started(enabled)
    fin.run_record.record_new_backup(recorded["metadata"]["name"])
    fin._cached_schedules = [{"metadata": {"name": "schedule-rhacm"}, "spec": {"veleroSchedule": "0 * * * *"}}]
    _serve_by_name_strict(transport, recorded, older_replacement, newest_replacement)

    logged_backups = []
    with patch.object(fin, "_check_velero_logs_for_backup", side_effect=logged_backups.append):
        fin._verify_backup_integrity()

    assert fin.run_record.new_backup() == "acm-credentials-a-newest"
    assert logged_backups == ["acm-credentials-a-newest"]
    assert [r[1] for r in transport.requests if r[0] == "GET"] == [
        "acm-managed-clusters-recorded",
        "acm-credentials-a-newest",
    ]


@pytest.mark.parametrize(
    ("recorded_fault", "expected_reason"),
    [
        ("failed", "backup_not_completed"),
        ("partially_failed", "backup_not_completed"),
        ("failed_validation", "backup_not_completed"),
        ("errors", "backup_errors"),
        ("unowned", "backup_not_acm_owned"),
        ("malformed_completion", "invalid_backup_status"),
        ("naive_completion", "invalid_backup_status"),
        ("empty_completion", "invalid_backup_status"),
        ("int_completion", "invalid_backup_status"),
        ("completion_before_enable", "backup_too_old"),
        ("completion_before_start", "backup_too_old"),
        ("predates_enable", "backup_predates_enable"),
        ("synced_predates_enable", "backup_predates_enable"),
        ("pruned", "recorded_backup_unavailable"),
    ],
)
def test_recorded_backup_non_freshness_failure_is_never_masked_by_newer_healthy_backup(
    make_finalization, recorded_fault, expected_reason
):
    """#238 fail-closed: newer healthy Backup never masks unhealthy, unowned, malformed, or pruned recorded Backup."""
    now = datetime.now(timezone.utc)
    enabled = (now - timedelta(minutes=50)).isoformat()
    stale_ts = (now - timedelta(minutes=40)).isoformat()
    fresh_ts = (now - timedelta(minutes=1)).isoformat()

    recorded = _make_backup("acm-managed-clusters-recorded", created=stale_ts, completed=stale_ts)
    if recorded_fault == "failed":
        recorded["status"]["phase"] = "Failed"
    elif recorded_fault == "partially_failed":
        recorded["status"]["phase"] = "PartiallyFailed"
    elif recorded_fault == "failed_validation":
        recorded["status"]["phase"] = "FailedValidation"
    elif recorded_fault == "errors":
        recorded["status"]["errors"] = 1
    elif recorded_fault == "unowned":
        recorded = _make_backup("manual-backup", created=stale_ts, completed=stale_ts, labeled=False)
    elif recorded_fault == "malformed_completion":
        recorded["status"]["completionTimestamp"] = "not-a-timestamp"
    elif recorded_fault == "naive_completion":
        recorded["status"]["completionTimestamp"] = "2026-10-17T10:02:00"
    elif recorded_fault == "empty_completion":
        recorded["status"]["completionTimestamp"] = ""
    elif recorded_fault == "int_completion":
        recorded["status"]["completionTimestamp"] = 12345
    elif recorded_fault == "completion_before_enable":
        recorded["status"]["completionTimestamp"] = (now - timedelta(minutes=60)).isoformat()
    elif recorded_fault == "completion_before_start":
        recorded["status"]["startTimestamp"] = (now - timedelta(minutes=35)).isoformat()
        recorded["status"]["completionTimestamp"] = (now - timedelta(minutes=40)).isoformat()
    elif recorded_fault == "predates_enable":
        pre = (now - timedelta(minutes=60)).isoformat()
        recorded["metadata"]["creationTimestamp"] = pre
        recorded["status"]["startTimestamp"] = pre
        recorded["status"]["completionTimestamp"] = pre
    elif recorded_fault == "synced_predates_enable":
        recorded["status"]["startTimestamp"] = (now - timedelta(minutes=60)).isoformat()

    fresh = _make_backup("acm-managed-clusters-fresh", created=fresh_ts, completed=fresh_ts)
    inventory = [fresh] if recorded_fault == "pruned" else [recorded, fresh]
    served = (fresh,) if recorded_fault == "pruned" else (recorded, fresh)

    fin, transport = make_finalization([page(inventory)])
    fin.run_record.record_backup_watch_started(enabled)
    fin.run_record.record_new_backup(recorded["metadata"]["name"])
    fin._cached_schedules = [{"metadata": {"name": "schedule-rhacm"}, "spec": {"veleroSchedule": "*/15 * * * *"}}]
    _serve_by_name_strict(transport, *served)
    before = fin.state.capture_state_snapshot()

    with pytest.raises(Exception, match=expected_reason):
        fin._verify_backup_integrity()

    assert fin.state.capture_state_snapshot() == before
    assert fin.run_record.new_backup() == recorded["metadata"]["name"]


@pytest.mark.parametrize(
    "bad_replacement_kind",
    [
        "unowned",
        "pre_enable_creation",
        "pre_enable_start",
        "pre_enable_completion",
        "completion_before_start",
        "stale",
        "equal_effective_timestamp",
        "older_effective_timestamp",
        "failed",
        "partially_failed",
        "in_progress",
        "errors",
        "malformed_completion",
        "missing_uid",
    ],
)
def test_invalid_replacement_candidates_cannot_satisfy_roll_forward(make_finalization, bad_replacement_kind):
    """#238 fail-closed: invalid replacement candidates are rejected and original recorded name stays intact."""
    now = datetime.now(timezone.utc)
    enabled = (now - timedelta(minutes=50)).isoformat()
    stale_ts = (now - timedelta(minutes=40)).isoformat()
    fresh_ts = (now - timedelta(minutes=1)).isoformat()

    recorded = _make_backup("acm-managed-clusters-recorded", created=stale_ts, completed=stale_ts)
    candidate = _make_backup("acm-managed-clusters-candidate", created=fresh_ts, completed=fresh_ts)
    if bad_replacement_kind == "unowned":
        candidate = _make_backup("manual-backup", created=fresh_ts, completed=fresh_ts, labeled=False)
    elif bad_replacement_kind == "pre_enable_creation":
        candidate["metadata"]["creationTimestamp"] = (now - timedelta(minutes=60)).isoformat()
    elif bad_replacement_kind == "pre_enable_start":
        candidate["status"]["startTimestamp"] = (now - timedelta(minutes=60)).isoformat()
    elif bad_replacement_kind == "pre_enable_completion":
        candidate["status"]["completionTimestamp"] = (now - timedelta(minutes=60)).isoformat()
    elif bad_replacement_kind == "completion_before_start":
        candidate["status"]["startTimestamp"] = (now - timedelta(seconds=30)).isoformat()
        candidate["status"]["completionTimestamp"] = (now - timedelta(minutes=1)).isoformat()
    elif bad_replacement_kind == "stale":
        also_stale = (now - timedelta(minutes=30)).isoformat()
        candidate["metadata"]["creationTimestamp"] = also_stale
        candidate["status"]["startTimestamp"] = also_stale
        candidate["status"]["completionTimestamp"] = also_stale
    elif bad_replacement_kind == "equal_effective_timestamp":
        # Freshness limit is 1500s (25m) -> both stale anyway, so also test a boundary where
        # candidate has identical effective timestamp to recorded (cannot be strictly newer).
        candidate["status"]["completionTimestamp"] = stale_ts
    elif bad_replacement_kind == "older_effective_timestamp":
        candidate["status"]["completionTimestamp"] = (now - timedelta(minutes=45)).isoformat()
    elif bad_replacement_kind == "failed":
        candidate["status"]["phase"] = "Failed"
    elif bad_replacement_kind == "partially_failed":
        candidate["status"]["phase"] = "PartiallyFailed"
    elif bad_replacement_kind == "in_progress":
        candidate["status"]["phase"] = "InProgress"
        candidate["status"].pop("completionTimestamp", None)
    elif bad_replacement_kind == "errors":
        candidate["status"]["errors"] = 1
    elif bad_replacement_kind == "malformed_completion":
        candidate["status"]["completionTimestamp"] = "bad-timestamp"
    elif bad_replacement_kind == "missing_uid":
        candidate["metadata"]["uid"] = ""

    fin, transport = make_finalization([page([recorded, candidate])])
    fin.run_record.record_backup_watch_started(enabled)
    fin.run_record.record_new_backup(recorded["metadata"]["name"])
    fin._cached_schedules = [{"metadata": {"name": "schedule-rhacm"}, "spec": {"veleroSchedule": "*/15 * * * *"}}]
    _serve_by_name_strict(transport, recorded, candidate)
    before = fin.state.capture_state_snapshot()

    with pytest.raises(Exception, match="backup_too_old"):
        fin._verify_backup_integrity()

    assert fin.state.capture_state_snapshot() == before
    assert fin.run_record.new_backup() == recorded["metadata"]["name"]


@pytest.mark.parametrize(
    ("live_mutation", "expected_reason"),
    [
        ("uid_changed", "backup_identity_changed"),
        ("disappeared", "recorded_backup_unavailable"),
        ("failed", "backup_not_completed"),
        ("errors", "backup_errors"),
        ("malformed_completion", "invalid_backup_status"),
        ("completion_before_start", "invalid_backup_status"),
        ("became_stale", "backup_too_old"),
    ],
)
def test_replacement_live_get_revalidation_failure_does_not_persist_replacement_name(
    make_finalization, live_mutation, expected_reason
):
    """#238: Replacement name is persisted only after full strict GET revalidation passes."""
    from kubernetes.client.rest import ApiException

    now = datetime.now(timezone.utc)
    enabled = (now - timedelta(minutes=50)).isoformat()
    stale_ts = (now - timedelta(minutes=40)).isoformat()
    fresh_ts = (now - timedelta(minutes=1)).isoformat()

    recorded = _make_backup("acm-managed-clusters-recorded", created=stale_ts, completed=stale_ts)
    listed_replacement = _make_backup("acm-managed-clusters-replacement", created=fresh_ts, completed=fresh_ts)
    live_replacement = copy.deepcopy(listed_replacement)
    if live_mutation == "uid_changed":
        live_replacement["metadata"]["uid"] = "mutated-uid"
    elif live_mutation == "failed":
        live_replacement["status"]["phase"] = "Failed"
    elif live_mutation == "errors":
        live_replacement["status"]["errors"] = 2
    elif live_mutation == "malformed_completion":
        live_replacement["status"]["completionTimestamp"] = "not-valid"
    elif live_mutation == "completion_before_start":
        live_replacement["status"]["completionTimestamp"] = (now - timedelta(minutes=30)).isoformat()
    elif live_mutation == "became_stale":
        stale_again = (now - timedelta(minutes=30)).isoformat()
        live_replacement["metadata"]["creationTimestamp"] = stale_again
        live_replacement["status"]["startTimestamp"] = stale_again
        live_replacement["status"]["completionTimestamp"] = stale_again

    fin, transport = make_finalization([page([recorded, listed_replacement])])
    fin.run_record.record_backup_watch_started(enabled)
    fin.run_record.record_new_backup(recorded["metadata"]["name"])
    fin._cached_schedules = [{"metadata": {"name": "schedule-rhacm"}, "spec": {"veleroSchedule": "*/15 * * * *"}}]

    def get(**kwargs):
        transport.requests.append(("GET", kwargs["name"]))
        if kwargs["name"] == recorded["metadata"]["name"]:
            return copy.deepcopy(recorded)
        if live_mutation == "disappeared":
            raise ApiException(status=404, reason="Not Found")
        return copy.deepcopy(live_replacement)

    transport.get_namespaced_custom_object = get
    before = fin.state.capture_state_snapshot()

    with pytest.raises(Exception, match=expected_reason):
        fin._verify_backup_integrity()

    assert fin.state.capture_state_snapshot() == before
    assert fin.run_record.new_backup() == recorded["metadata"]["name"]


def test_recorded_stale_backup_during_verify_new_backups_persists_replacement_name(make_finalization):
    """#238: Interrupted after record_new_backup before verify_new_backups marker rolls forward and persists."""
    now = datetime.now(timezone.utc)
    enabled = (now - timedelta(minutes=50)).isoformat()
    stale_ts = (now - timedelta(minutes=40)).isoformat()
    fresh_ts = (now - timedelta(minutes=1)).isoformat()

    recorded = _make_backup("acm-managed-clusters-recorded", created=stale_ts, completed=stale_ts)
    fresh = _make_backup("acm-managed-clusters-fresh", created=fresh_ts, completed=fresh_ts)

    fin, transport = make_finalization([page([recorded, fresh])])
    fin.run_record.record_backup_watch_started(enabled)
    fin.run_record.record_new_backup(recorded["metadata"]["name"])
    fin._cached_schedules = [{"metadata": {"name": "schedule-rhacm"}, "spec": {"veleroSchedule": "*/15 * * * *"}}]
    _serve_by_name_strict(transport, recorded, fresh)

    fin._verify_new_backups(timeout=5)

    assert fin.run_record.new_backup() == fresh["metadata"]["name"]


def test_select_replacement_requires_strictly_newer_effective_timestamp():
    """#238: Even when fresh, a candidate with effective timestamp == recorded is rejected."""
    owner = domain()
    now = datetime(2026, 10, 17, 12, 0, 0, tzinfo=timezone.utc)
    enabled_at = now - timedelta(minutes=10)
    boundary_ts = now - timedelta(minutes=5)
    newer_ts = boundary_ts + timedelta(seconds=1)

    equal_candidate = _make_backup(
        "acm-managed-clusters-equal",
        created=boundary_ts.isoformat(),
        completed=boundary_ts.isoformat(),
    )
    strictly_newer = _make_backup(
        "acm-managed-clusters-newer",
        created=boundary_ts.isoformat(),
        completed=newer_ts.isoformat(),
    )

    assert (
        owner._select_replacement(
            [equal_candidate],
            enabled_at=enabled_at,
            observed_at=now,
            after_timestamp=boundary_ts,
            max_age_seconds=600,
            exclude_name="acm-managed-clusters-recorded",
        )
        is None
    )
    chosen = owner._select_replacement(
        [equal_candidate, strictly_newer],
        enabled_at=enabled_at,
        observed_at=now,
        after_timestamp=boundary_ts,
        max_age_seconds=600,
        exclude_name="acm-managed-clusters-recorded",
    )
    assert chosen["metadata"]["name"] == "acm-managed-clusters-newer"


@pytest.mark.parametrize(
    "bad_completed_kind",
    ["completion_before_start", "completion_before_enable", "errors", "malformed_completion"],
)
def test_unnamed_roll_forward_rejects_invalid_completed_candidate_at_list(make_finalization, bad_completed_kind):
    """#238 fail-closed: unnamed roll-forward never selects a Completed candidate rejected by _select_replacement."""
    now = datetime.now(timezone.utc)
    enabled = (now - timedelta(minutes=50)).isoformat()
    stale_ts = (now - timedelta(minutes=40)).isoformat()
    fresh_ts = (now - timedelta(minutes=1)).isoformat()

    stale = _make_backup("acm-managed-clusters-stale", created=stale_ts, completed=stale_ts)
    bad = _make_backup("acm-managed-clusters-bad", created=fresh_ts, started=fresh_ts, completed=fresh_ts)
    if bad_completed_kind == "completion_before_start":
        bad["status"]["completionTimestamp"] = (now - timedelta(minutes=2)).isoformat()
    elif bad_completed_kind == "completion_before_enable":
        bad["status"]["completionTimestamp"] = (now - timedelta(minutes=60)).isoformat()
    elif bad_completed_kind == "errors":
        bad["status"]["errors"] = 1
    elif bad_completed_kind == "malformed_completion":
        bad["status"]["completionTimestamp"] = "not-a-timestamp"

    fin, transport = make_finalization([page([stale, bad])])
    fin.run_record.record_backup_watch_started(enabled)
    fin._cached_schedules = [{"metadata": {"name": "schedule-rhacm"}, "spec": {"veleroSchedule": "*/15 * * * *"}}]
    _serve_by_name_strict(transport, stale, bad)

    with pytest.raises(Exception, match="backup_too_old"):
        fin._verify_new_backups(timeout=5)
    assert fin.run_record.new_backup() is None
    assert [r[1] for r in transport.requests if r[0] == "GET"] == ["acm-managed-clusters-stale"]


@pytest.mark.parametrize(
    ("live_mutation", "expected_reason"),
    [
        ("completion_before_start", "invalid_backup_status"),
        ("completion_before_enable", "backup_predates_enable"),
        ("not_strictly_newer", "backup_too_old"),
        ("became_stale", "backup_too_old"),
    ],
)
def test_unnamed_roll_forward_rejects_replacement_mutated_between_list_and_get(
    make_finalization, live_mutation, expected_reason
):
    """#238 fail-closed: unnamed roll-forward validates completion chronology and recency on live GET."""
    now = datetime.now(timezone.utc)
    enabled = (now - timedelta(minutes=50)).isoformat()
    stale_ts = (now - timedelta(minutes=40)).isoformat()
    fresh_ts = (now - timedelta(minutes=1)).isoformat()

    stale = _make_backup("acm-managed-clusters-stale", created=stale_ts, completed=stale_ts)
    listed_fresh = _make_backup("acm-managed-clusters-fresh", created=fresh_ts, started=fresh_ts, completed=fresh_ts)
    live_fresh = copy.deepcopy(listed_fresh)
    if live_mutation == "completion_before_start":
        live_fresh["status"]["completionTimestamp"] = (now - timedelta(minutes=2)).isoformat()
    elif live_mutation == "completion_before_enable":
        live_fresh["status"]["completionTimestamp"] = (now - timedelta(minutes=60)).isoformat()
    elif live_mutation == "not_strictly_newer":
        live_fresh["metadata"]["creationTimestamp"] = (now - timedelta(minutes=41)).isoformat()
        live_fresh["status"]["startTimestamp"] = (now - timedelta(minutes=41)).isoformat()
        live_fresh["status"]["completionTimestamp"] = stale_ts
    elif live_mutation == "became_stale":
        stale_again = (now - timedelta(minutes=30)).isoformat()
        live_fresh["metadata"]["creationTimestamp"] = stale_again
        live_fresh["status"]["startTimestamp"] = stale_again
        live_fresh["status"]["completionTimestamp"] = stale_again

    fin, transport = make_finalization([page([stale, listed_fresh])])
    fin.run_record.record_backup_watch_started(enabled)
    fin._cached_schedules = [{"metadata": {"name": "schedule-rhacm"}, "spec": {"veleroSchedule": "*/15 * * * *"}}]
    _serve_by_name_strict(transport, stale, live_fresh)

    with pytest.raises(Exception, match=expected_reason):
        fin._verify_new_backups(timeout=5)
    assert fin.run_record.new_backup() is None


def test_unnamed_roll_forward_skips_invalid_completed_sibling_to_track_in_flight_backup(make_finalization):
    """#238: Invalid Completed sibling does not block tracking a genuinely in-flight newer Backup."""
    now = datetime.now(timezone.utc)
    enabled = (now - timedelta(minutes=50)).isoformat()
    stale_ts = (now - timedelta(minutes=40)).isoformat()
    bad_ts = (now - timedelta(minutes=2)).isoformat()
    running_ts = (now - timedelta(seconds=30)).isoformat()

    stale = _make_backup("acm-managed-clusters-stale", created=stale_ts, completed=stale_ts)
    bad_completed = _make_backup(
        "acm-managed-clusters-bad-completed",
        created=bad_ts,
        started=bad_ts,
        completed=(now - timedelta(minutes=3)).isoformat(),
    )
    in_progress = _make_backup("acm-managed-clusters-running", created=running_ts, phase="InProgress")
    completed = _make_backup(
        "acm-managed-clusters-running", created=running_ts, started=running_ts, completed=running_ts, phase="Completed"
    )

    fin, transport = make_finalization([page([stale, bad_completed, in_progress])], [in_progress, completed])
    fin.run_record.record_backup_watch_started(enabled)
    fin._cached_schedules = [{"metadata": {"name": "schedule-rhacm"}, "spec": {"veleroSchedule": "*/15 * * * *"}}]

    fin._verify_new_backups(timeout=10)

    assert fin.run_record.new_backup() == "acm-managed-clusters-running"
    assert [r[1] for r in transport.requests if r[0] == "GET"] == ["acm-managed-clusters-running"] * 2


def test_unnamed_roll_forward_in_flight_completing_with_invalid_chronology_refuses(make_finalization):
    """#238 fail-closed: an in-flight Backup tracked after a stale earliest refuses if completion precedes start."""
    now = datetime.now(timezone.utc)
    enabled = (now - timedelta(minutes=50)).isoformat()
    stale_ts = (now - timedelta(minutes=40)).isoformat()
    running_ts = (now - timedelta(minutes=1)).isoformat()

    stale = _make_backup("acm-managed-clusters-stale", created=stale_ts, completed=stale_ts)
    in_progress = _make_backup("acm-managed-clusters-running", created=running_ts, phase="InProgress")
    bad_completed = _make_backup(
        "acm-managed-clusters-running",
        created=running_ts,
        started=running_ts,
        completed=(now - timedelta(minutes=2)).isoformat(),
        phase="Completed",
    )

    fin, _ = make_finalization([page([stale, in_progress])], [in_progress, bad_completed])
    fin.run_record.record_backup_watch_started(enabled)
    fin._cached_schedules = [{"metadata": {"name": "schedule-rhacm"}, "spec": {"veleroSchedule": "*/15 * * * *"}}]

    with pytest.raises(Exception, match="invalid_backup_status"):
        fin._verify_new_backups(timeout=10)
    assert fin.run_record.new_backup() is None


def test_unnamed_roll_forward_skips_invalid_completed_sibling_for_valid_fresh_completed_backup(make_finalization):
    """#238: Invalid Completed sibling does not prevent selecting a valid fresh Completed replacement."""
    now = datetime.now(timezone.utc)
    enabled = (now - timedelta(minutes=50)).isoformat()
    stale_ts = (now - timedelta(minutes=40)).isoformat()
    bad_ts = (now - timedelta(minutes=2)).isoformat()
    fresh_ts = (now - timedelta(minutes=1)).isoformat()

    stale = _make_backup("acm-managed-clusters-stale", created=stale_ts, completed=stale_ts)
    bad_completed = _make_backup(
        "acm-managed-clusters-bad-completed",
        created=bad_ts,
        started=bad_ts,
        completed=(now - timedelta(minutes=3)).isoformat(),
    )
    valid_fresh = _make_backup(
        "acm-managed-clusters-valid-fresh", created=fresh_ts, started=fresh_ts, completed=fresh_ts
    )

    fin, transport = make_finalization([page([stale, bad_completed, valid_fresh])])
    fin.run_record.record_backup_watch_started(enabled)
    fin._cached_schedules = [{"metadata": {"name": "schedule-rhacm"}, "spec": {"veleroSchedule": "*/15 * * * *"}}]
    _serve_by_name_strict(transport, stale, bad_completed, valid_fresh)

    fin._verify_new_backups(timeout=5)

    assert fin.run_record.new_backup() == "acm-managed-clusters-valid-fresh"
    assert [r[1] for r in transport.requests if r[0] == "GET"] == ["acm-managed-clusters-valid-fresh"]


def test_complete_proof_rejects_non_strictly_newer_rolled_forward_replacement_even_when_fresh():
    """#238 fail-closed: _complete_proof rejects rolled-forward replacement with finished <= rolled_forward_after."""
    owner = domain()
    now = datetime(2026, 10, 17, 12, 0, 0, tzinfo=timezone.utc)
    enabled_at = now - timedelta(minutes=10)
    finish_ts = now - timedelta(minutes=5)
    backup = _make_backup("acm-managed-clusters-equal", created=finish_ts.isoformat(), completed=finish_ts.isoformat())
    proof = {"name": backup["metadata"]["name"], "uid": backup["metadata"]["uid"], "phase": "Completed"}

    with pytest.raises(owner.BackupContinuityError, match="backup_too_old"):
        owner._complete_proof(
            None,
            backup,
            proof,
            enabled_at=enabled_at,
            recorded_name=backup["metadata"]["name"],
            observed_at=now,
            max_age_seconds=600,
            rolled_forward_after=finish_ts,
        )
