"""Read-only Backup continuity decisions, independent of lifecycle and storage."""

import time
from datetime import datetime, timezone
from typing import Mapping

from ansible_collections.tomazb.acm_switchover.plugins.module_utils.constants import (
    ACM_BACKUP_NAME_RE,
    ACM_BACKUP_SCHEDULE_TYPE_LABEL,
    ACM_BACKUP_SCHEDULE_TYPES,
    VELERO_BACKUP_IN_FLIGHT_PHASES,
)

# Velero's success path: in-flight phases can still reach Completed. Every other named phase,
# including *PartiallyFailed intermediates and FailedValidation, never does. A Backup with
# an empty phase waits for Velero to start it and can still complete, but it is no proof
# yet: selection skips it, and validate_backup refuses it.
_ACCEPTED_PHASES = (*VELERO_BACKUP_IN_FLIGHT_PHASES, "Completed")


class BackupContinuityError(RuntimeError):
    """A sanitized refusal to treat historical or unavailable evidence as proof."""

    def __init__(self, reason):
        self.reason = reason
        super().__init__(f"Backup continuity refused: {reason}. Preserve the checkpoint for read-only assessment.")


def _timestamp(value, reason):
    if not isinstance(value, str) or not value:
        raise BackupContinuityError(reason)
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise BackupContinuityError(reason) from None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise BackupContinuityError(reason)
    return parsed.astimezone(timezone.utc)


def resolve_enable_boundary(inputs: Mapping, *, observed_at: datetime) -> datetime:
    """Require the raw saved boundary; Collection checkpoints have no step fallback."""
    if not isinstance(inputs, Mapping) or inputs.get("invalid_reason"):
        raise BackupContinuityError("invalid_backup_evidence")
    present = inputs.get("enabled_at_present")
    if not isinstance(present, bool):
        raise BackupContinuityError("invalid_backup_evidence")
    if present:
        value = inputs.get("enabled_at")
    else:
        raise BackupContinuityError("missing_enable_boundary")
    boundary = _timestamp(value, "invalid_enable_boundary")
    if boundary > observed_at:
        raise BackupContinuityError("invalid_enable_boundary")
    return boundary


def is_acm_owned(backup):
    metadata = backup.get("metadata") if isinstance(backup, dict) else None
    if not isinstance(metadata, dict):
        return False
    labels = metadata.get("labels") or {}
    name = metadata.get("name")
    return (isinstance(labels, dict) and labels.get(ACM_BACKUP_SCHEDULE_TYPE_LABEL) in ACM_BACKUP_SCHEDULE_TYPES) or (
        isinstance(name, str) and ACM_BACKUP_NAME_RE.match(name) is not None
    )


def _candidate_identity_creation(backup, *, enabled_at, observed_at, expected_name=None, expected_uid=None):
    """Validate the fields needed to select and bind a current candidate."""
    if not isinstance(backup, dict) or not isinstance(backup.get("metadata"), dict):
        raise BackupContinuityError("invalid_backup_identity")
    metadata = backup["metadata"]
    name, uid = metadata.get("name"), metadata.get("uid")
    if not isinstance(name, str) or not name or not isinstance(uid, str) or not uid:
        raise BackupContinuityError("invalid_backup_identity")
    if (expected_name is not None and name != expected_name) or (expected_uid is not None and uid != expected_uid):
        raise BackupContinuityError("backup_identity_changed")
    if not is_acm_owned(backup):
        raise BackupContinuityError("backup_not_acm_owned")
    created = _timestamp(metadata.get("creationTimestamp"), "invalid_backup_creation")
    if created > observed_at:
        raise BackupContinuityError("invalid_backup_creation")
    if created < enabled_at:
        raise BackupContinuityError("backup_predates_enable")
    # Velero's storage-location sync recreates Backups taken elsewhere with a new
    # creationTimestamp but copies status.startTimestamp from storage, so only the
    # start time can show that the Backup ran after the enable. Queued Backups have
    # no start yet; validate_backup requires one before Completed can prove anything.
    status = backup.get("status")
    started = status.get("startTimestamp") if isinstance(status, dict) else None
    if started is not None and _timestamp(started, "invalid_backup_start") < enabled_at:
        raise BackupContinuityError("backup_predates_enable")
    return {"name": name, "uid": uid, "created_at": created.isoformat()}


def validate_backup(backup, *, enabled_at, observed_at, expected_name=None, expected_uid=None):
    """Validate the selected object's creation, ownership, identity and health."""
    proof = _candidate_identity_creation(
        backup,
        enabled_at=enabled_at,
        observed_at=observed_at,
        expected_name=expected_name,
        expected_uid=expected_uid,
    )
    status = backup.get("status")
    if not isinstance(status, dict):
        raise BackupContinuityError("invalid_backup_status")
    phase = status.get("phase")
    if phase not in _ACCEPTED_PHASES:
        raise BackupContinuityError("backup_not_completed")
    if phase == "Completed" and status.get("startTimestamp") is None:
        raise BackupContinuityError("invalid_backup_start")
    errors = status.get("errors")
    if errors is not None:
        if isinstance(errors, bool) or not isinstance(errors, (int, str)):
            raise BackupContinuityError("invalid_backup_status")
        try:
            error_count = int(errors)
        except ValueError:
            raise BackupContinuityError("invalid_backup_status") from None
        if error_count < 0:
            raise BackupContinuityError("invalid_backup_status")
        if error_count:
            raise BackupContinuityError("backup_errors")
    return {**proof, "phase": phase}


def verify_backup_continuity(api_client, *, enabled_at, timeout, poll_interval):
    """Prove current creation and terminal health with one strict read owner."""
    from ansible_collections.tomazb.acm_switchover.plugins.module_utils.constants import BACKUP_NAMESPACE
    from ansible_collections.tomazb.acm_switchover.plugins.module_utils.k8s_read import strict_read

    deadline = time.monotonic() + timeout

    def read(mode, name=None):
        status, resources, _revision = strict_read(
            api_client,
            read_mode=mode,
            api_version="velero.io/v1",
            kind="Backup",
            resource_name="backups",
            namespace=BACKUP_NAMESPACE,
            name=name,
        )
        if status != "ok":
            raise BackupContinuityError(
                "backup_inventory_unavailable" if mode == "list" else "recorded_backup_unavailable"
            )
        return resources

    def select(items):
        candidates = []
        for backup in items:
            if not is_acm_owned(backup):
                continue
            # A Backup that Velero has not started has no phase yet (#572). Only that is
            # skipped: a failed or malformed newest Backup is still selected and refused.
            status = backup.get("status")
            if isinstance(status, dict) and status.get("phase") in (None, ""):
                continue
            try:
                proof = _candidate_identity_creation(
                    backup, enabled_at=enabled_at, observed_at=datetime.now(timezone.utc)
                )
            except BackupContinuityError as exc:
                if exc.reason == "backup_predates_enable":
                    continue
                raise
            candidates.append(proof)
        return max(candidates, key=lambda proof: datetime.fromisoformat(proof["created_at"])) if candidates else None

    baseline = read("list")  # Never manufacture inventory from an unreadable initial observation.
    selected = select(baseline)
    while time.monotonic() < deadline:
        if selected is None:
            try:
                current = read("list")
            except BackupContinuityError:
                current = None
            if current is not None:
                selected = select(current)
        if selected is not None:
            resources = read("get", selected["name"])
            if len(resources) != 1:
                raise BackupContinuityError("recorded_backup_unavailable")
            proof = validate_backup(
                resources[0],
                enabled_at=enabled_at,
                observed_at=datetime.now(timezone.utc),
                expected_name=selected["name"],
                expected_uid=selected["uid"],
            )
            if proof["phase"] == "Completed":
                return proof
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        time.sleep(min(poll_interval, remaining))
    raise BackupContinuityError("No qualifying new backup completed within the verification timeout")
