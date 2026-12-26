"""Read-only Backup continuity decisions, independent of lifecycle and storage."""

import logging
import time
from datetime import datetime, timezone
from typing import Mapping

from lib.constants import (
    ACM_BACKUP_NAME_RE,
    ACM_BACKUP_SCHEDULE_TYPE_LABEL,
    ACM_BACKUP_SCHEDULE_TYPES,
    BACKUP_NAMESPACE,
    VELERO_BACKUP_IN_FLIGHT_PHASES,
)
from lib.strict_read import StrictReadStatus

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
    """Use the raw saved boundary, or the single absent-only Python legacy step."""
    if not isinstance(inputs, Mapping) or inputs.get("invalid_reason"):
        raise BackupContinuityError("invalid_backup_evidence")
    present = inputs.get("enabled_at_present")
    if not isinstance(present, bool):
        raise BackupContinuityError("invalid_backup_evidence")
    if present:
        value = inputs.get("enabled_at")
    else:
        steps = inputs.get("legacy_enable_steps", [])
        if not isinstance(steps, list):
            raise BackupContinuityError("invalid_backup_evidence")
        if not steps:
            raise BackupContinuityError("missing_enable_boundary")
        if len(steps) != 1:
            raise BackupContinuityError("ambiguous_enable_boundary")
        if not isinstance(steps[0], dict):
            raise BackupContinuityError("invalid_enable_boundary")
        value = steps[0].get("timestamp")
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
    if isinstance(labels, dict) and labels.get(ACM_BACKUP_SCHEDULE_TYPE_LABEL) in ACM_BACKUP_SCHEDULE_TYPES:
        return True
    if isinstance(name, str) and ACM_BACKUP_NAME_RE.match(name):
        logging.getLogger("acm_switchover").warning(
            "Backup %s is missing ACM ownership label %s; accepting ACM name-pattern fallback",
            name,
            ACM_BACKUP_SCHEDULE_TYPE_LABEL,
        )
        return True
    return False


def _candidate_identity_creation(backup, *, enabled_at, observed_at, expected_name=None, expected_uid=None):
    """Validate creation and identity before choosing a current candidate."""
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


def _effective_timestamp(backup) -> datetime:
    """Resolve a Completed Backup's effective finish timestamp for age and ordering.

    Uses status.completionTimestamp when present (non-None), falling back to
    status.startTimestamp and then metadata.creationTimestamp. A present but
    unparseable or naive completionTimestamp fails closed with invalid_backup_status.
    """
    status = backup.get("status")
    metadata = backup.get("metadata")
    if not isinstance(status, dict) or not isinstance(metadata, dict):
        raise BackupContinuityError("invalid_backup_status")
    raw_completion = status.get("completionTimestamp")
    if raw_completion is not None:
        return _timestamp(raw_completion, "invalid_backup_status")
    raw_start = status.get("startTimestamp")
    if raw_start is not None:
        return _timestamp(raw_start, "invalid_backup_start")
    return _timestamp(metadata.get("creationTimestamp"), "invalid_backup_creation")


def _is_stale(finished: datetime, *, observed_at: datetime, max_age_seconds) -> bool:
    return max_age_seconds is not None and (observed_at - finished).total_seconds() > max_age_seconds


def _has_valid_completion_chronology(backup, *, enabled_at, finished) -> bool:
    """True when finished is at or after both enabled_at and startTimestamp."""
    started = _timestamp(backup["status"]["startTimestamp"], "invalid_backup_start")
    return finished >= enabled_at and finished >= started


def _list_backups(client):
    """Fetch complete Backup inventory via strict LIST or fail closed."""
    outcome = client.list_custom_resources_strict(
        group="velero.io", version="v1", plural="backups", namespace=BACKUP_NAMESPACE
    )
    if outcome.status is not StrictReadStatus.ITEMS:
        raise BackupContinuityError("backup_inventory_unavailable")
    return outcome.items


def _get_backup(client, name):
    """Fetch a single Backup by strict named GET or fail closed."""
    outcome = client.get_custom_resource_strict(
        group="velero.io", version="v1", plural="backups", name=name, namespace=BACKUP_NAMESPACE
    )
    if outcome.status is not StrictReadStatus.ITEMS or not isinstance(outcome.resource, dict):
        raise BackupContinuityError("recorded_backup_unavailable")
    return outcome.resource


def _validate_completed_chronology(backup, *, enabled_at, observed_at, expected_name=None, expected_uid=None):
    """Validate a Completed Backup and its effective finish chronology."""
    proof = validate_backup(
        backup,
        enabled_at=enabled_at,
        observed_at=observed_at,
        expected_name=expected_name,
        expected_uid=expected_uid,
    )
    if proof["phase"] != "Completed":
        raise BackupContinuityError("backup_not_completed")
    finished = _effective_timestamp(backup)
    if not _has_valid_completion_chronology(backup, enabled_at=enabled_at, finished=finished):
        raise BackupContinuityError("backup_predates_enable" if finished < enabled_at else "invalid_backup_status")
    return proof, finished


def _healthy_stale_timestamp(backup, *, enabled_at, observed_at, max_age_seconds):
    """Return effective timestamp if backup is proven healthy and fails solely freshness."""
    if max_age_seconds is None:
        return None
    status = backup.get("status")
    if not isinstance(status, dict) or status.get("phase") != "Completed":
        return None
    try:
        _, finished = _validate_completed_chronology(backup, enabled_at=enabled_at, observed_at=observed_at)
    except BackupContinuityError:
        return None
    return finished if _is_stale(finished, observed_at=observed_at, max_age_seconds=max_age_seconds) else None


def _select_replacement(items, *, enabled_at, observed_at, after_timestamp, max_age_seconds, exclude_name=None):
    """Select the newest qualifying Completed post-enable ACM-owned replacement Backup.

    A replacement must be ACM-owned, Completed with zero errors, have valid chronology
    at or after enabled_at, be strictly newer than after_timestamp by effective timestamp,
    and be within max_age_seconds. Selection is deterministic by effective timestamp.
    """
    replacements = []
    for backup in items:
        if not is_acm_owned(backup):
            continue
        metadata = backup.get("metadata")
        if exclude_name is not None and isinstance(metadata, dict) and metadata.get("name") == exclude_name:
            continue
        try:
            proof, finished = _validate_completed_chronology(backup, enabled_at=enabled_at, observed_at=observed_at)
        except BackupContinuityError:
            continue
        if finished <= after_timestamp or _is_stale(finished, observed_at=observed_at, max_age_seconds=max_age_seconds):
            continue
        created = datetime.fromisoformat(proof["created_at"])
        replacements.append(((finished, created, proof["name"]), backup))
    return max(replacements, key=lambda item: item[0])[1] if replacements else None


def _select_candidate(items, *, enabled_at, max_age_seconds):
    """Select the earliest post-enable candidate, rolling past a healthy-but-stale earliest Backup.

    Returns ``(selected_backup, rolled_forward_after)`` where ``rolled_forward_after`` is
    the stale earliest Backup's effective timestamp when selection rolled past it, or ``None``
    for ordinary non-roll-forward selection.
    """
    observed_at = datetime.now(timezone.utc)
    candidates = []
    for backup in items:
        if not is_acm_owned(backup):
            continue
        status = backup.get("status")
        if not isinstance(status, dict):
            raise BackupContinuityError("invalid_backup_status")
        # Keep Python's earliest detectable candidate rule. Unselected siblings
        # do not own the chosen object's terminal health decision.
        if status.get("phase") not in _ACCEPTED_PHASES:
            continue
        try:
            proof = _candidate_identity_creation(backup, enabled_at=enabled_at, observed_at=observed_at)
        except BackupContinuityError as exc:
            if exc.reason == "backup_predates_enable":
                continue
            raise
        candidates.append((datetime.fromisoformat(proof["created_at"]), backup))
    if not candidates:
        return None, None
    earliest = min(candidates, key=lambda item: item[0])[1]
    stale_finished = _healthy_stale_timestamp(
        earliest, enabled_at=enabled_at, observed_at=observed_at, max_age_seconds=max_age_seconds
    )
    if stale_finished is None:
        return earliest, None
    earliest_name = earliest["metadata"]["name"]
    replacement = _select_replacement(
        [candidate for _, candidate in candidates],
        enabled_at=enabled_at,
        observed_at=observed_at,
        after_timestamp=stale_finished,
        max_age_seconds=max_age_seconds,
        exclude_name=earliest_name,
    )
    if replacement is not None:
        return replacement, stale_finished
    in_flight = [
        (created, candidate)
        for created, candidate in candidates
        if candidate["metadata"]["name"] != earliest_name and candidate["status"].get("phase") != "Completed"
    ]
    if in_flight:
        return min(in_flight, key=lambda item: item[0])[1], stale_finished
    return earliest, None


def _prove_replacement(client, *, enabled_at, stale_name, stale_finished, max_age_seconds):
    """Roll forward from a proven healthy-but-stale Backup to a strictly newer fresh Completed Backup."""
    current = _list_backups(client)
    observed_at = datetime.now(timezone.utc)
    replacement = _select_replacement(
        current,
        enabled_at=enabled_at,
        observed_at=observed_at,
        after_timestamp=stale_finished,
        max_age_seconds=max_age_seconds,
        exclude_name=stale_name,
    )
    if replacement is None:
        raise BackupContinuityError("backup_too_old")

    replacement_name = replacement["metadata"]["name"]
    replacement_uid = replacement["metadata"]["uid"]
    live_replacement = _get_backup(client, replacement_name)
    recheck_at = datetime.now(timezone.utc)
    proof, finished = _validate_completed_chronology(
        live_replacement,
        enabled_at=enabled_at,
        observed_at=recheck_at,
        expected_name=replacement_name,
        expected_uid=replacement_uid,
    )
    if finished <= stale_finished or _is_stale(finished, observed_at=recheck_at, max_age_seconds=max_age_seconds):
        raise BackupContinuityError("backup_too_old")
    return proof


def _complete_proof(
    client, backup, proof, *, enabled_at, recorded_name, observed_at, max_age_seconds, rolled_forward_after=None
):
    """Verify freshness of a Completed Backup, rolling forward only when freshness is the sole failure."""
    finished = _effective_timestamp(backup)
    if rolled_forward_after is not None:
        if not _has_valid_completion_chronology(backup, enabled_at=enabled_at, finished=finished):
            raise BackupContinuityError("backup_predates_enable" if finished < enabled_at else "invalid_backup_status")
        if finished <= rolled_forward_after or _is_stale(
            finished, observed_at=observed_at, max_age_seconds=max_age_seconds
        ):
            raise BackupContinuityError("backup_too_old")
        return proof
    if not _is_stale(finished, observed_at=observed_at, max_age_seconds=max_age_seconds):
        return proof
    # The limit applies however the finish relates to the enable boundary;
    # only a valid post-enable healthy Backup may roll forward to a newer one.
    if not _has_valid_completion_chronology(backup, enabled_at=enabled_at, finished=finished):
        raise BackupContinuityError("backup_too_old")
    return _prove_replacement(
        client,
        enabled_at=enabled_at,
        stale_name=recorded_name,
        stale_finished=finished,
        max_age_seconds=max_age_seconds,
    )


def verify_backup_continuity(client, *, enabled_at, recorded_name, timeout, poll_interval, max_age_seconds=None):
    """Fresh complete inventory and stable named observations; never persist proof."""
    deadline = time.time() + timeout
    if recorded_name is not None and (not isinstance(recorded_name, str) or not recorded_name):
        raise BackupContinuityError("invalid_backup_identity")

    rolled_forward_after = None
    baseline = _list_backups(client)  # A failed initial read never becomes an empty baseline.
    if recorded_name is None:
        selected, rolled_forward_after = _select_candidate(
            baseline, enabled_at=enabled_at, max_age_seconds=max_age_seconds
        )
        if selected is not None:
            recorded_name = selected["metadata"]["name"]
    else:
        selected = next((b for b in baseline if b.get("metadata", {}).get("name") == recorded_name), None)
        if selected is not None:
            validate_backup(selected, enabled_at=enabled_at, observed_at=datetime.now(timezone.utc))
    while time.time() < deadline:
        if recorded_name is None:
            try:
                current = _list_backups(client)
            except BackupContinuityError:
                current = None  # No prefix or empty substitute, and baseline remains intact.
            if current is not None:
                selected, rolled_forward_after = _select_candidate(
                    current, enabled_at=enabled_at, max_age_seconds=max_age_seconds
                )
                if selected is not None:
                    recorded_name = selected["metadata"]["name"]
        if recorded_name is not None:
            backup = _get_backup(client, recorded_name)
            observed_at = datetime.now(timezone.utc)
            proof = validate_backup(
                backup,
                enabled_at=enabled_at,
                observed_at=observed_at,
                expected_name=recorded_name,
                expected_uid=selected["metadata"]["uid"] if selected is not None else None,
            )
            if selected is None:
                selected = backup
                # Establish UID from this first current observation, then read it again.
                continue
            if proof["phase"] == "Completed":
                return _complete_proof(
                    client,
                    backup,
                    proof,
                    enabled_at=enabled_at,
                    recorded_name=recorded_name,
                    observed_at=observed_at,
                    max_age_seconds=max_age_seconds,
                    rolled_forward_after=rolled_forward_after,
                )
        remaining = deadline - time.time()
        if remaining <= 0:
            break
        time.sleep(min(poll_interval, remaining))
    raise BackupContinuityError("No qualifying new backup completed within the verification timeout")
