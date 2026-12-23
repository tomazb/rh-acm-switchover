"""Collection raw checkpoint facts and independent Backup chronology decisions."""

import copy
import json
from datetime import datetime
from pathlib import Path

import pytest

from ansible_collections.tomazb.acm_switchover.plugins.module_utils import backup_continuity as owner
from ansible_collections.tomazb.acm_switchover.plugins.module_utils.checkpoint import (
    backup_continuity_facts,
    checkpoint_facts,
)

VECTORS = Path(__file__).resolve().parents[5] / "tests/fixtures/backup_continuity_compatibility.json"


@pytest.mark.parametrize("case", json.loads(VECTORS.read_text()), ids=lambda c: c["id"])
def test_collection_boundary_creation_vectors(case):
    before = copy.deepcopy(case)
    now = datetime.fromisoformat(case["observed_at"].replace("Z", "+00:00"))
    try:
        boundary = owner.resolve_enable_boundary(case["inputs"], observed_at=now)
        owner.validate_backup(case["backup"], enabled_at=boundary, observed_at=now)
    except owner.BackupContinuityError as exc:
        assert exc.reason == case["collection_reason"]
    else:
        assert case["collection_reason"] is None
    assert case == before


@pytest.mark.parametrize("value", [None, False, 0, "", [], {}, "not-a-time"])
def test_raw_fact_presence_survives_falsey_or_malformed_value(value):
    checkpoint = {
        "operational_data": {"backup_schedule_enabled_at": value},
        "completed_phases": ["preflight", "finalization"],
        "phase": "finalization",
        "phase_status": "passed",
        "operation_identity": {"restore_only": False},
    }
    before = copy.deepcopy(checkpoint)
    facts = backup_continuity_facts(checkpoint)
    assert facts["enabled_at_present"] is True and facts["enabled_at"] == value
    assert facts["finalization_completed"] is True
    assert checkpoint_facts(checkpoint)["backup_continuity"] == facts
    assert checkpoint == before


@pytest.mark.parametrize("checkpoint", [None, {"operational_data": []}, {"completed_phases": "finalization"}])
def test_malformed_checkpoint_fact_containers_refuse(checkpoint):
    with pytest.raises(owner.BackupContinuityError, match="invalid_backup_evidence"):
        owner.resolve_enable_boundary(
            backup_continuity_facts(checkpoint), observed_at=datetime.fromisoformat("2026-10-17T11:00:00+00:00")
        )


@pytest.mark.parametrize(
    "case",
    [
        "pending",
        "not-started",
        "revalidated",
        "boundary",
        "completed",
        "passed",
        "malformed",
        "terminal",
        "repaired",
        "absent",
    ],
)
def test_pre_enable_cleanup_retry_requires_canonical_pending_cleanup_and_raw_absence(case):
    vectors = json.loads((VECTORS.parent / "r4_04_migration_evidence_vectors.json").read_text())
    name = {
        "not-started": "journal-post-activation-completed",
        "revalidated": "journal-teardown-revalidated",
        "terminal": "journal-cleanup-completed",
        "repaired": "journal-cleanup-repaired",
    }.get(case, "journal-cleanup-intent-persisted")
    journal = copy.deepcopy(next(c["input"]["candidate"] for c in vectors["cases"] if c["id"] == name))
    checkpoint: dict = {
        "phase": "finalization",
        "phase_status": "fail",
        "completed_phases": [],
        "operational_data": {"migration_backups": journal},
    }
    if case == "boundary":
        checkpoint["operational_data"]["backup_schedule_enabled_at"] = None
    elif case == "completed":
        checkpoint["completed_phases"] = ["finalization"]
    elif case == "passed":
        checkpoint["phase_status"] = "invalid-status"
    elif case == "malformed":
        journal["cleanup"]["uid"] = "another-owner"
    elif case == "absent":
        checkpoint["operational_data"] = {}
    original = copy.deepcopy(checkpoint)
    assert backup_continuity_facts(checkpoint)["pre_enable_cleanup_retry"] == (
        case in ("pending", "not-started", "revalidated", "terminal", "repaired")
    )
    assert checkpoint == original


@pytest.mark.parametrize("terminal", ["completed", "repaired"])
@pytest.mark.parametrize("boundary", [None, "", False, 0, 1, [], {}, "invalid", "2020-01-01T00:00:00Z"])
def test_terminal_recovery_never_overrides_any_present_boundary(terminal, boundary):
    vectors = json.loads((VECTORS.parent / "r4_04_migration_evidence_vectors.json").read_text())
    journal = next(c["input"]["candidate"] for c in vectors["cases"] if c["id"] == "journal-cleanup-" + terminal)
    checkpoint = {
        "phase": "finalization",
        "phase_status": "fail",
        "completed_phases": [],
        "operational_data": {"migration_backups": journal, "backup_schedule_enabled_at": boundary},
    }
    before = copy.deepcopy(checkpoint)
    assert not backup_continuity_facts(checkpoint)["pre_enable_cleanup_retry"]
    assert checkpoint == before


def test_strict_transport_creation_bound_positive():
    from ansible_collections.tomazb.acm_switchover.tests.unit.test_k8s_read_outcome import (
        _FakeClient,
        _FakeDynamicClient,
        _ResolvedResource,
    )

    case = json.loads(VECTORS.read_text())[0]
    good = copy.deepcopy(case["backup"])
    good["metadata"].update(
        name="acm-managed-clusters-current",
        uid="uid-1",
        resourceVersion="12",
        creationTimestamp="2026-10-17T10:30:00+00:00",
    )
    good["status"] = {"phase": "Completed", "errors": 0, "startTimestamp": "2026-10-17T10:30:00+00:00"}
    route = _ResolvedResource("backups", namespaced=True, group_version="velero.io/v1")
    discovery = {
        "kind": "APIResourceList",
        "groupVersion": "velero.io/v1",
        "resources": [{"name": "backups", "kind": "Backup", "namespaced": True}],
    }
    api = _FakeClient(
        resource=route,
        pages=[{"items": [good], "metadata": {"resourceVersion": "100"}}, good],
        dynamic=_FakeDynamicClient(discovery),
    )
    proof = owner.verify_backup_continuity(
        api, enabled_at=datetime.fromisoformat("2026-10-17T10:00:00+00:00"), timeout=1, poll_interval=0
    )
    assert proof["name"] == good["metadata"]["name"] and proof["phase"] == "Completed"
    assert api.get_calls == 2 and api.get_params[1]["name"] == proof["name"]


@pytest.fixture
def strict_transport(monkeypatch):
    from ansible_collections.tomazb.acm_switchover.tests.unit.test_k8s_read_outcome import (
        _FakeClient,
        _FakeDynamicClient,
        _ResolvedResource,
    )

    class Clock:
        at = 0.0

        def monotonic(self):
            self.at += 0.01
            return self.at

        def sleep(self, seconds):
            self.at += seconds

    monkeypatch.setattr(owner, "time", Clock())
    discovery = {
        "kind": "APIResourceList",
        "groupVersion": "velero.io/v1",
        "resources": [{"name": "backups", "kind": "Backup", "namespaced": True}],
    }

    def make(pages, *, served=True, discovery_error=None):
        return _FakeClient(
            resource=_ResolvedResource("backups", namespaced=True, group_version="velero.io/v1"),
            pages=pages,
            dynamic=_FakeDynamicClient(
                discovery=discovery if served else {**discovery, "resources": []}, discovery_error=discovery_error
            ),
        )

    return make


def current_backup(**changes):
    backup: dict = {
        "apiVersion": "velero.io/v1",
        "kind": "Backup",
        "metadata": {
            "name": "acm-managed-clusters-current",
            "uid": "uid-current",
            "resourceVersion": "12",
            "creationTimestamp": "2024-01-01T00:01:00Z",
        },
        "status": {"phase": "Completed", "errors": 0, "startTimestamp": "2024-01-01T00:01:00Z"},
    }
    for section, value in changes.items():
        backup[section].update(value)
    return backup


def complete_page(items, **metadata):
    return {"items": items, "metadata": {"resourceVersion": "100", **metadata}}


def prove(api):
    return owner.verify_backup_continuity(
        api, enabled_at=datetime.fromisoformat("2024-01-01T00:00:00+00:00"), timeout=0.1, poll_interval=0.01
    )


@pytest.mark.parametrize("fault", [404, 403, "transport", "discovery", "unserved", "malformed", "page404", "revision"])
def test_failed_initial_strict_transport_cannot_become_empty_baseline(strict_transport, fault):
    from kubernetes.client.rest import ApiException

    good = current_backup()
    errors = {
        404: ApiException(status=404),
        403: ApiException(status=403),
        "transport": TimeoutError("SENSITIVE transport detail"),
        "malformed": {"metadata": {"resourceVersion": "1"}},
        "page404": complete_page([], **{"continue": "next"}),
        "revision": {"items": [], "metadata": {}},
    }
    initial = errors.get(fault, complete_page([]))
    pages = [initial, ApiException(status=404)] if fault == "page404" else [initial, complete_page([good]), good]
    api = strict_transport(
        pages, served=fault != "unserved", discovery_error=TimeoutError("SENSITIVE") if fault == "discovery" else None
    )
    with pytest.raises(owner.BackupContinuityError, match="backup_inventory_unavailable") as refused:
        prove(api)
    assert "SENSITIVE" not in str(refused.value)
    assert not any("name" in p for p in api.get_params)


@pytest.mark.parametrize("first_poll_fails", [False, True])
def test_positive_empty_then_current_new_completes_with_strict_identity(strict_transport, first_poll_fails):
    good = current_backup()
    pages = (
        [complete_page([])] + ([TimeoutError("transient")] if first_poll_fails else []) + [complete_page([good]), good]
    )
    api = strict_transport(pages)
    assert prove(api)["uid"] == "uid-current"
    assert api.get_params[-1]["name"] == good["metadata"]["name"]


@pytest.mark.parametrize("failed_poll", [False, True])
def test_recovered_old_inventory_never_certifies_continuity(strict_transport, failed_poll):
    old = current_backup(metadata={"creationTimestamp": "2023-01-01T00:00:00Z"})
    pages = [complete_page([])] + ([TimeoutError("transient")] if failed_poll else []) + [complete_page([old])] * 12
    api = strict_transport(pages)
    with pytest.raises(owner.BackupContinuityError, match="verification timeout"):
        prove(api)
    assert not any("name" in p for p in api.get_params)


@pytest.mark.parametrize(
    "change,reason",
    [
        ({"metadata": {"uid": "replacement"}}, "backup_identity_changed"),
        ({"metadata": {"creationTimestamp": "2023-01-01T00:00:00Z"}}, "backup_predates_enable"),
        ({"metadata": {"creationTimestamp": "invalid"}}, "invalid_backup_creation"),
        ({"metadata": {"name": "unrelated"}}, "backup_identity_changed"),
        ({"status": {"phase": "Failed"}}, "backup_not_completed"),
        ({"status": {"phase": "PartiallyFailed"}}, "backup_not_completed"),
        ({"status": {"errors": 1}}, "backup_errors"),
        ({"status": {"startTimestamp": "2023-12-31T23:59:59Z"}}, "backup_predates_enable"),
        ({"status": {"startTimestamp": None}}, "invalid_backup_start"),
        ({"status": {"startTimestamp": "invalid"}}, "invalid_backup_start"),
    ],
)
def test_terminal_read_revalidates_identity_chronology_and_health(strict_transport, change, reason):
    api = strict_transport([complete_page([current_backup()]), current_backup(**change)])
    with pytest.raises(owner.BackupContinuityError, match=reason):
        prove(api)


def test_current_pending_completion_and_disappearance(strict_transport):
    from kubernetes.client.rest import ApiException

    pending = current_backup(status={"phase": "InProgress"})
    api = strict_transport([complete_page([pending]), pending, current_backup()])
    assert prove(api)["phase"] == "Completed"
    missing = strict_transport([complete_page([pending]), ApiException(status=404)])
    with pytest.raises(owner.BackupContinuityError, match="recorded_backup_unavailable"):
        prove(missing)


def prove_sequence(api):
    # One LIST plus one named GET per phase needs more than prove()'s fake-clock bound.
    return owner.verify_backup_continuity(
        api, enabled_at=datetime.fromisoformat("2024-01-01T00:00:00+00:00"), timeout=1.0, poll_interval=0.01
    )


def test_plugin_operations_wait_reaches_clean_completion_with_same_uid(strict_transport):
    phases = ["New", "InProgress", "WaitingForPluginOperations", "Finalizing", "Completed"]
    observed = [current_backup(status={"phase": phase}) for phase in phases]
    api = strict_transport([complete_page([observed[0]]), *observed])
    proof = prove_sequence(api)
    assert proof["uid"] == "uid-current" and proof["phase"] == "Completed"
    assert [p["name"] for p in api.get_params[1:]] == ["acm-managed-clusters-current"] * 5


@pytest.mark.parametrize("failed", ["WaitingForPluginOperationsPartiallyFailed", "FinalizingPartiallyFailed"])
def test_partially_failed_intermediate_phase_refuses_without_waiting(strict_transport, failed):
    observed = [current_backup(status={"phase": phase}) for phase in ["New", "InProgress", failed]]
    api = strict_transport([complete_page([observed[0]]), *observed])
    with pytest.raises(owner.BackupContinuityError, match="backup_not_completed"):
        prove_sequence(api)
    assert api.get_calls == 4


def test_queued_backup_is_followed_to_clean_completion_with_same_uid(strict_transport):
    phases = ["New", "Queued", "ReadyToStart", "InProgress", "Completed"]
    observed = [current_backup(status={"phase": phase}) for phase in phases]
    api = strict_transport([complete_page([observed[0]]), *observed])
    proof = prove_sequence(api)
    assert proof["uid"] == "uid-current" and proof["phase"] == "Completed"
    assert [p["name"] for p in api.get_params[1:]] == ["acm-managed-clusters-current"] * 5


def test_failed_validation_after_queue_refuses_without_waiting(strict_transport):
    # Velero 1.18 validates at ReadyToStart, so a queued Backup can still fail validation.
    phases = ["New", "Queued", "ReadyToStart", "FailedValidation"]
    observed = [current_backup(status={"phase": phase}) for phase in phases]
    api = strict_transport([complete_page([observed[0]]), *observed])
    with pytest.raises(owner.BackupContinuityError, match="backup_not_completed"):
        prove_sequence(api)
    assert api.get_calls == 5


def test_backup_stuck_in_queued_ends_in_timeout_refusal(strict_transport):
    queued = current_backup(status={"phase": "Queued"})
    api = strict_transport([complete_page([queued])] + [queued] * 40)
    with pytest.raises(owner.BackupContinuityError, match="verification timeout"):
        prove(api)
    assert api.get_calls > 2


def test_retry_exhaustion_cannot_promote_prior_selection(strict_transport):
    api = strict_transport([complete_page([])] + [TimeoutError("unreadable")] * 12)
    with pytest.raises(owner.BackupContinuityError, match="verification timeout"):
        prove(api)
    assert not any("name" in p for p in api.get_params)


@pytest.mark.parametrize("older_failed", [False, True])
def test_latest_fresh_creation_is_selected_and_only_its_health_authorizes_success(strict_transport, older_failed):
    older = current_backup(status={"phase": "Failed" if older_failed else "Completed"})
    latest = current_backup(
        metadata={
            "name": "acm-managed-clusters-latest",
            "uid": "uid-latest",
            "creationTimestamp": "2024-01-01T00:02:00Z",
        }
    )
    api = strict_transport([complete_page([older, latest]), latest])
    assert prove(api)["uid"] == "uid-latest"
    assert api.get_params[-1]["name"] == "acm-managed-clusters-latest"


def test_latest_unhealthy_never_falls_back_to_an_older_healthy_backup(strict_transport):
    older = current_backup()
    latest = current_backup(
        metadata={
            "name": "acm-managed-clusters-latest",
            "uid": "uid-latest",
            "creationTimestamp": "2024-01-01T00:02:00Z",
        },
        status={"phase": "Failed"},
    )
    api = strict_transport([complete_page([older, latest]), latest])
    with pytest.raises(owner.BackupContinuityError, match="backup_not_completed"):
        prove(api)


def newest_backup(status):
    newest = current_backup(
        metadata={
            "name": "acm-managed-clusters-latest",
            "uid": "uid-latest",
            "creationTimestamp": "2024-01-01T00:02:00Z",
        }
    )
    newest["status"] = status
    return newest


def hub_transport(strict_transport, items):
    """Answer every LIST with these items and every named GET with the object of that name."""
    api = strict_transport([])

    def get(_resource, **params):
        api.get_params.append(params)
        if "name" not in params:
            return complete_page(items)
        return next(item for item in items if item["metadata"]["name"] == params["name"])

    api.get = get
    return api


@pytest.mark.parametrize("status", [{}, {"phase": ""}, {"phase": None}], ids=["absent", "empty", "null"])
def test_newest_backup_without_a_phase_is_not_selected(strict_transport, status):
    # #572: up to Velero 1.17 a scheduled Backup has no phase until its turn comes.
    api = hub_transport(strict_transport, [current_backup(), newest_backup(status)])
    assert prove(api)["uid"] == "uid-current"
    assert [p["name"] for p in api.get_params[1:]] == ["acm-managed-clusters-current"]


@pytest.mark.parametrize(
    "status,reason",
    [
        (None, "invalid_backup_status"),
        ({"phase": 0}, "backup_not_completed"),
        ({"phase": False}, "backup_not_completed"),
        ({"phase": []}, "backup_not_completed"),
        ({"phase": {}}, "backup_not_completed"),
    ],
    ids=["no-status", "zero", "false", "list", "dict"],
)
def test_newest_backup_with_a_malformed_status_or_phase_is_still_refused(strict_transport, status, reason):
    api = hub_transport(strict_transport, [current_backup(), newest_backup(status)])
    with pytest.raises(owner.BackupContinuityError, match=reason):
        prove(api)
    assert [p["name"] for p in api.get_params[1:]] == ["acm-managed-clusters-latest"]


# #682: Velero's BackupStorageLocation sync recreates a Backup taken elsewhere with a new
# creationTimestamp but copies its status, including startTimestamp, from object storage.
def synced_old_backup(created="2024-01-01T00:05:00Z"):
    return current_backup(
        metadata={"name": "acm-managed-clusters-synced", "uid": "uid-synced", "creationTimestamp": created},
        status={"startTimestamp": "2023-12-31T23:00:00Z"},
    )


@pytest.mark.parametrize("synced_first", [True, False])
def test_synced_old_backup_is_skipped_for_the_genuine_new_one(strict_transport, synced_first):
    # The synced Backup has the newest creation time, so latest-fresh selection by creation picks it.
    genuine = current_backup()
    inventory = [synced_old_backup(), genuine] if synced_first else [genuine, synced_old_backup()]
    api = strict_transport([complete_page(inventory), genuine])
    assert prove(api)["uid"] == "uid-current"
    assert [p["name"] for p in api.get_params[1:]] == ["acm-managed-clusters-current"]


def test_lone_synced_old_backup_never_certifies_continuity(strict_transport):
    synced = synced_old_backup()
    api = strict_transport([complete_page([synced])] * 12 + [synced])
    with pytest.raises(owner.BackupContinuityError, match="verification timeout"):
        prove(api)
    assert not any("name" in p for p in api.get_params)
