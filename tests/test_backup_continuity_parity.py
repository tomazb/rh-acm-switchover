"""Shared declared vectors, independently implemented Backup proof decisions."""

import copy
import json
from datetime import datetime
from pathlib import Path

import pytest

from ansible_collections.tomazb.acm_switchover.plugins.module_utils import backup_continuity as collection_owner
from ansible_collections.tomazb.acm_switchover.plugins.module_utils import k8s_read
from lib.strict_read import StrictReadOutcome
from modules import backup_continuity as python_owner

VECTORS = Path(__file__).parent / "fixtures/backup_continuity_compatibility.json"


@pytest.mark.parametrize("case", json.loads(VECTORS.read_text()), ids=lambda c: c["id"])
@pytest.mark.parametrize("owner,expected_key", [(python_owner, "reason"), (collection_owner, "collection_reason")])
def test_independent_creation_boundary_decisions(case, owner, expected_key):
    before = copy.deepcopy(case)
    observed = datetime.fromisoformat(case["observed_at"].replace("Z", "+00:00"))
    try:
        boundary = owner.resolve_enable_boundary(case["inputs"], observed_at=observed)
        result = owner.validate_backup(case["backup"], enabled_at=boundary, observed_at=observed)
    except owner.BackupContinuityError as exc:
        assert exc.reason == case[expected_key]
    else:
        assert case[expected_key] is None
        assert result["uid"] == "proof-uid"
    assert case == before


def test_backup_ownership_constants_stay_with_each_form_factor_owner():
    from ansible_collections.tomazb.acm_switchover.plugins.module_utils import constants as collection_constants
    from lib import constants as python_constants

    assert python_constants.ACM_BACKUP_SCHEDULE_TYPE_LABEL == collection_constants.ACM_BACKUP_SCHEDULE_TYPE_LABEL
    assert python_constants.ACM_BACKUP_SCHEDULE_TYPES == collection_constants.ACM_BACKUP_SCHEDULE_TYPES
    assert python_constants.ACM_BACKUP_NAME_RE.pattern == collection_constants.ACM_BACKUP_NAME_RE.pattern


ENABLED_AT = datetime.fromisoformat("2024-01-01T00:00:00+00:00")
TIMED_OUT = "No qualifying new backup completed within the verification timeout"


def listed_backup(name, minute, status):
    created = f"2024-01-01T00:{minute:02}:00Z"
    if status.get("phase"):
        status = {"startTimestamp": created, **status}
    return {
        "metadata": {"name": f"acm-managed-clusters-{name}", "uid": f"uid-{name}", "creationTimestamp": created},
        "status": status,
    }


class Hub:
    """Serve one Backup inventory per LIST (the last one repeats) and named reads from it."""

    def __init__(self, inventories):
        self.inventories = inventories
        self.lists = 0
        self.named = []

    def list(self):
        self.lists += 1
        return copy.deepcopy(self._current())

    def get(self, name):
        self.named.append(name)
        return copy.deepcopy(next(b for b in self._current() if b["metadata"]["name"] == name))

    def _current(self):
        return self.inventories[min(max(self.lists, 1), len(self.inventories)) - 1]


class Clock:
    at = 0.0

    def time(self):
        self.at += 0.01
        return self.at

    monotonic = time

    def sleep(self, seconds):
        self.at += seconds


def prove_python(hub, monkeypatch):
    class Client:
        def list_custom_resources_strict(self, **_kwargs):
            return StrictReadOutcome.from_items(hub.list())

        def get_custom_resource_strict(self, *, name, **_kwargs):
            return StrictReadOutcome.from_resource(hub.get(name))

    monkeypatch.setattr(python_owner, "time", Clock())
    return python_owner.verify_backup_continuity(
        Client(), enabled_at=ENABLED_AT, recorded_name=None, timeout=1, poll_interval=0.1
    )


def prove_collection(hub, monkeypatch):
    def strict_read(_client, *, read_mode, name=None, **_kwargs):
        return "ok", hub.list() if read_mode == "list" else [hub.get(name)], "1"

    monkeypatch.setattr(k8s_read, "strict_read", strict_read)
    monkeypatch.setattr(collection_owner, "time", Clock())
    return collection_owner.verify_backup_continuity(object(), enabled_at=ENABLED_AT, timeout=1, poll_interval=0.1)


BOTH_OWNERS = pytest.mark.parametrize(
    "owner,prove", [(python_owner, prove_python), (collection_owner, prove_collection)], ids=["python", "collection"]
)
# Velero stores a Backup it has not started with an empty status (#572).
WITHOUT_PHASE = pytest.mark.parametrize("waiting", [{}, {"phase": ""}], ids=["absent", "empty"])


@BOTH_OWNERS
@WITHOUT_PHASE
def test_newest_backup_without_a_phase_is_skipped_for_an_older_completed_one(monkeypatch, owner, prove, waiting):
    hub = Hub([[listed_backup("older", 1, {"phase": "Completed"}), listed_backup("newest", 2, waiting)]])
    assert prove(hub, monkeypatch)["uid"] == "uid-older"
    assert hub.named == ["acm-managed-clusters-older"]


@BOTH_OWNERS
@WITHOUT_PHASE
def test_only_backups_without_a_phase_wait_and_end_in_the_timeout(monkeypatch, owner, prove, waiting):
    hub = Hub([[listed_backup("older", 1, waiting), listed_backup("newest", 2, waiting)]])
    with pytest.raises(owner.BackupContinuityError) as refused:
        prove(hub, monkeypatch)
    assert refused.value.reason == TIMED_OUT
    assert hub.lists > 2 and hub.named == []


@BOTH_OWNERS
def test_backup_without_a_phase_is_accepted_once_it_completes(monkeypatch, owner, prove):
    waiting = [listed_backup("only", 1, {})]
    hub = Hub([waiting, waiting, [listed_backup("only", 1, {"phase": "Completed"})]])
    assert prove(hub, monkeypatch)["uid"] == "uid-only"
    assert hub.lists == 3


@BOTH_OWNERS
def test_backup_without_a_phase_is_skipped_before_its_creation_time_is_judged(monkeypatch, owner, prove):
    # The newest Backup is the one a slow workstation clock puts in the future.
    waiting = listed_backup("newest", 2, {})
    waiting["metadata"]["creationTimestamp"] = "2999-01-01T00:00:00Z"
    hub = Hub([[listed_backup("older", 1, {"phase": "Completed"}), waiting]])
    assert prove(hub, monkeypatch)["uid"] == "uid-older"


@pytest.mark.parametrize("phase", ["Failed", "PartiallyFailed"])
def test_newest_failed_backup_is_the_declared_selection_difference(monkeypatch, phase):
    """Python proves the earliest candidate; the collection judges the newest one (behavior map)."""
    inventory = [listed_backup("older", 1, {"phase": "Completed"}), listed_backup("newest", 2, {"phase": phase})]
    python_hub, collection_hub = Hub([inventory]), Hub([inventory])
    assert prove_python(python_hub, monkeypatch)["uid"] == "uid-older"
    with pytest.raises(collection_owner.BackupContinuityError) as refused:
        prove_collection(collection_hub, monkeypatch)
    assert refused.value.reason == "backup_not_completed"
    assert collection_hub.named == ["acm-managed-clusters-newest"]
