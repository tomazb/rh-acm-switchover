"""Parity contract (#341 option B): both form factors decide BackupSchedule collision repair identically.

The Python CLI's ``modules.backup_schedule.classify_backup_schedule_collision`` and the collection's
``module_utils.backup_schedule.classify_backup_schedule_collision`` (driven by ``acm_backup_schedule``
with ``intent: repair_collision``) are independent implementations fed the same declared vectors.
The flow vectors in the same fixture are replayed by ``tests/test_finalization.py`` and by the
collection's fake-API integration tests.
"""

import copy
import json
from pathlib import Path

import pytest

from ansible_collections.tomazb.acm_switchover.plugins.module_utils import backup_schedule as collection_owner
from lib.exceptions import SwitchoverError
from modules import backup_schedule as python_owner

VECTORS = json.loads((Path(__file__).parent / "fixtures/backup_schedule_collision_vectors.json").read_text())


def _python(schedules):
    try:
        return python_owner.classify_backup_schedule_collision(schedules), None
    except SwitchoverError as exc:
        return None, str(exc)


def _collection(schedules):
    try:
        return collection_owner.classify_backup_schedule_collision(schedules), None
    except ValueError as exc:
        return None, str(exc)


@pytest.mark.parametrize("case", VECTORS["decisions"], ids=lambda c: c["id"])
@pytest.mark.parametrize("decide", [_python, _collection], ids=["python", "collection"])
def test_independent_collision_repair_decisions(case, decide):
    before = copy.deepcopy(case)
    action, error = decide(copy.deepcopy(case["schedules"]))
    if "error" in case:
        assert action is None
        assert case["error"] in error
    else:
        assert error is None
        assert action == case["action"]
    assert case == before


def test_the_collision_phase_constant_agrees():
    assert python_owner.BACKUP_COLLISION_PHASE == collection_owner.BACKUP_COLLISION_PHASE == "BackupCollision"


def test_every_flow_vector_id_is_unique_and_the_required_vectors_exist():
    ids = [flow["id"] for flow in VECTORS["flows"]]
    assert len(ids) == len(set(ids))
    assert set(ids) >= {
        "healthy",
        "collision",
        "paused",
        "missing",
        "unreadable-inventory",
        "malformed-status",
        "create-fails-restore-succeeds",
        "create-fails-locator-proof-fails",
        "restore-fails",
    }
