"""Shared helpers for BackupSchedule management."""

from __future__ import annotations

import copy
import logging
from typing import Any, Dict, List

from lib.constants import (
    BACKUP_NAMESPACE,
    BACKUP_SCHEDULE_PLURAL,
    CLUSTER_BACKUP_API_GROUP,
    CLUSTER_BACKUP_API_VERSION,
)
from lib.exceptions import SwitchoverError
from lib.kube_client import KubeClient
from lib.run_record import RunRecord
from lib.utils import StateManager, parse_acm_version

logger = logging.getLogger("acm_switchover")


def _backup_schedule_names(schedules: List[Dict[str, Any]]) -> str:
    names = [schedule.get("metadata", {}).get("name") or "<unnamed>" for schedule in schedules]
    return ", ".join(names)


def fail_on_multiple_backup_schedules(schedules: List[Dict[str, Any]], hub_label: str) -> None:
    """Reject ambiguous BackupSchedule state before choosing one."""
    if len(schedules) <= 1:
        return

    raise SwitchoverError(
        "Multiple BackupSchedules found on "
        f"{hub_label}: {_backup_schedule_names(schedules)}. "
        "Refusing to choose one automatically."
    )


BACKUP_COLLISION_PHASE = "BackupCollision"


def classify_backup_schedule_collision(schedules: List[Dict[str, Any]]) -> str:
    """Decide finalization's collision repair from one fresh, strictly complete inventory (#341).

    Returns ``missing`` (no schedule; the caller decides), ``recreate`` (``status.phase`` is exactly
    ``BackupCollision``) or ``none`` (any other phase, or none reported yet). A status that cannot
    be read as a mapping with a string phase, or a paused schedule, fails closed: neither is
    ever treated as "no collision". Mirrored by the collection's module_utils/backup_schedule.py.
    """
    fail_on_multiple_backup_schedules(schedules, "secondary hub")
    if not schedules:
        return "missing"
    schedule = schedules[0]
    name = (schedule.get("metadata") or {}).get("name") or "<unnamed>"
    status = schedule.get("status", {})
    spec = schedule.get("spec", {})
    phase = status.get("phase", "") if isinstance(status, dict) else None
    if not isinstance(status, dict) or not isinstance(phase, str) or not isinstance(spec, dict):
        raise SwitchoverError(
            f"BackupSchedule {name} has an unreadable status or spec; refusing to decide collision repair "
            "(backup_schedule_status_malformed)"
        )
    if spec.get("paused") is True:
        raise SwitchoverError(
            f"BackupSchedule {name} is paused; finalization requires an enabled BackupSchedule. Unpause it "
            "(spec.paused: false) and rerun finalization (backup_schedule_paused)"
        )
    return "recreate" if phase == BACKUP_COLLISION_PHASE else "none"


def acm_supports_backup_schedule_pause(acm_version: str) -> bool:
    """Return whether ACM version supports BackupSchedule spec.paused.

    Raises SwitchoverError when the version cannot be parsed, because falling
    back to either mutation path would risk changing the wrong resource state.
    """
    parsed = parse_acm_version(acm_version)
    if parsed is None:
        raise SwitchoverError(
            f"Invalid ACM version '{acm_version}'. "
            "Cannot determine BackupSchedule pause behavior; refusing to mutate BackupSchedule."
        )
    return parsed >= (2, 12, 0)


def require_backup_schedule_pause_support(acm_version: str) -> None:
    """Refuse a version without BackupSchedule spec.paused before any BackupSchedule read or write.

    There is no delete-to-pause path any more (#422). Unparseable versions keep the
    acm_supports_backup_schedule_pause refusal. Mirrored by the collection's
    acm_backup_schedule.backup_schedule_pause_mode.
    """
    if not acm_supports_backup_schedule_pause(acm_version):
        raise SwitchoverError(
            f"ACM {acm_version} has no BackupSchedule spec.paused support and is not a supported version; "
            "refusing to change BackupSchedules."
        )


class BackupScheduleManager:
    """Handles enabling or restoring BackupSchedules on hubs."""

    def __init__(
        self,
        kube_client: KubeClient,
        state_manager: StateManager,
        hub_label: str,
        dry_run: bool = False,
    ) -> None:
        self.client = kube_client
        self.state = state_manager
        self.hub_label = hub_label
        self.dry_run = dry_run
        self.run_record = RunRecord(self.state)

    def ensure_enabled(self, acm_version: str) -> bool:
        """Ensure a BackupSchedule exists and is not paused.

        Returns:
            True if a BackupSchedule exists (or was restored) and is enabled,
            False if no BackupSchedule exists and none was saved in state.
        """
        require_backup_schedule_pause_support(acm_version)
        schedules = self._list_schedules()
        fail_on_multiple_backup_schedules(schedules, self.hub_label)
        if not schedules:
            return self._restore_saved_schedule()

        schedule = schedules[0]
        schedule_name = schedule.get("metadata", {}).get("name")
        if not schedule_name:
            raise SwitchoverError(
                f"BackupSchedule found on {self.hub_label} but has no name in metadata; cannot verify or enable it."
            )

        paused = schedule.get("spec", {}).get("paused")

        if paused is not True:
            logger.info(
                "BackupSchedule %s already enabled on %s",
                schedule_name,
                self.hub_label,
            )
            return True

        if self.dry_run:
            logger.info(
                "[DRY-RUN] Would unpause BackupSchedule %s on %s via spec.paused",
                schedule_name,
                self.hub_label,
            )
        else:
            logger.info(
                "Unpausing BackupSchedule %s on %s via spec.paused",
                schedule_name,
                self.hub_label,
            )
        self.client.patch_custom_resource(
            group=CLUSTER_BACKUP_API_GROUP,
            version=CLUSTER_BACKUP_API_VERSION,
            plural=BACKUP_SCHEDULE_PLURAL,
            name=schedule_name,
            patch={"spec": {"paused": False}},
            namespace=BACKUP_NAMESPACE,
        )
        if not self.dry_run:
            logger.info("BackupSchedule %s enabled", schedule_name)
        return True

    def _list_schedules(self) -> List[Dict[str, Any]]:
        """The strictly complete BackupSchedule inventory; an unproven read is never "none"."""
        outcome = self.client.list_custom_resources_strict(
            group=CLUSTER_BACKUP_API_GROUP,
            version=CLUSTER_BACKUP_API_VERSION,
            plural=BACKUP_SCHEDULE_PLURAL,
            namespace=BACKUP_NAMESPACE,
        )
        if not outcome.is_success:
            raise SwitchoverError(
                f"BackupSchedule inventory on {self.hub_label} could not be read ({outcome.status.value}: "
                f"{outcome.reason}); refusing to change BackupSchedules"
            )
        return outcome.items

    def _restore_saved_schedule(self) -> bool:
        saved_bs = self.run_record.saved_backup_schedule()
        if not saved_bs:
            logger.warning(
                "No BackupSchedule found on %s and none saved in state",
                self.hub_label,
            )
            return False

        if self.dry_run:
            logger.info("[DRY-RUN] Would restore saved BackupSchedule on %s", self.hub_label)
        else:
            logger.info("Restoring saved BackupSchedule on %s", self.hub_label)
        body = copy.deepcopy(saved_bs)
        self._clean_metadata(body)
        if "spec" not in body:
            body["spec"] = {}
        body["spec"]["paused"] = False
        body.pop("status", None)

        self.client.create_custom_resource(
            group=CLUSTER_BACKUP_API_GROUP,
            version=CLUSTER_BACKUP_API_VERSION,
            plural=BACKUP_SCHEDULE_PLURAL,
            body=body,
            namespace=BACKUP_NAMESPACE,
        )
        if not self.dry_run:
            logger.info("BackupSchedule restored on %s", self.hub_label)
        return True

    @staticmethod
    def _clean_metadata(schedule: Dict[str, Any]) -> None:
        metadata = schedule.get("metadata")
        if not metadata:
            return

        for key in (
            "uid",
            "resourceVersion",
            "creationTimestamp",
            "generation",
            "managedFields",
        ):
            metadata.pop(key, None)
