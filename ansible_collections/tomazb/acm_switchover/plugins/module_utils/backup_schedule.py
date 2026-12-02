# SPDX-License-Identifier: MIT
"""BackupSchedule collision repair decision (#341 option B).

Mirrors modules/backup_schedule.py classify_backup_schedule_collision in the Python CLI. The
two implementations share no code; tests/test_backup_schedule_collision_parity.py feeds both
the same declared vectors.
"""

from __future__ import annotations

BACKUP_COLLISION_PHASE = "BackupCollision"


def _names(schedules):
    return ", ".join((schedule.get("metadata") or {}).get("name") or "<unnamed>" for schedule in schedules)


def classify_backup_schedule_collision(schedules):
    """Return ``missing``, ``recreate`` or ``none`` for one fresh, strictly complete inventory.

    ``recreate`` only when ``status.phase`` is exactly ``BackupCollision``. A status that is not a
    mapping with a string phase, a spec that is not a mapping, or a paused schedule raises
    ValueError: an unreadable or paused schedule is never "no collision".
    """
    if len(schedules) > 1:
        raise ValueError(f"Multiple BackupSchedules found: {_names(schedules)}. Refusing to choose one automatically.")
    if not schedules:
        return "missing"
    schedule = schedules[0]
    name = (schedule.get("metadata") or {}).get("name") or "<unnamed>"
    status = schedule.get("status", {})
    spec = schedule.get("spec", {})
    phase = status.get("phase", "") if isinstance(status, dict) else None
    if not isinstance(status, dict) or not isinstance(phase, str) or not isinstance(spec, dict):
        raise ValueError(
            f"BackupSchedule {name} has an unreadable status or spec; refusing to decide collision repair "
            "(backup_schedule_status_malformed)"
        )
    if spec.get("paused") is True:
        raise ValueError(
            f"BackupSchedule {name} is paused; finalization requires an enabled BackupSchedule. Unpause it "
            "(spec.paused: false) and rerun finalization (backup_schedule_paused)"
        )
    return "recreate" if phase == BACKUP_COLLISION_PHASE else "none"
