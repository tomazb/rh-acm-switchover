"""Finalization module for ACM switchover."""

# Runbook: Steps 11-12 (finalization) and Step 14 (old hub handling)

import copy
import json
import logging
import time
import uuid
from contextlib import AbstractContextManager, nullcontext
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Mapping, NoReturn, Optional, Sequence

from kubernetes.client.rest import ApiException

from lib.constants import (
    ACM_NAMESPACE,
    AUTO_IMPORT_STRATEGY_DEFAULT,
    AUTO_IMPORT_STRATEGY_KEY,
    AUTO_IMPORT_STRATEGY_SYNC,
    BACKUP_INTEGRITY_MAX_AGE_SECONDS,
    BACKUP_NAMESPACE,
    BACKUP_POLL_INTERVAL,
    BACKUP_SCHEDULE_DEFAULT_NAME,
    BACKUP_SCHEDULE_DELETE_INTERVAL,
    BACKUP_SCHEDULE_DELETE_TIMEOUT,
    BACKUP_SCHEDULE_PLURAL,
    BACKUP_VERIFY_TIMEOUT,
    CLEANUP_BEFORE_RESTORE_VALUE,
    CLUSTER_BACKUP_API_GROUP,
    CLUSTER_BACKUP_API_VERSION,
    CLUSTER_BACKUP_API_VERSION_FULL,
    DELETE_REQUEST_TIMEOUT,
    IMPORT_CONTROLLER_CONFIG_CM,
    LOCAL_CLUSTER_NAME,
    MANAGED_CLUSTER_API_GROUP,
    MANAGED_CLUSTER_API_VERSION,
    MANAGED_CLUSTER_PLURAL,
    MANAGED_CLUSTER_RESTORE_NAME,
    MCE_NAMESPACE,
    MCH_VERIFY_INTERVAL,
    MCH_VERIFY_TIMEOUT,
    RESTORE_CLEANUP_POLL_INTERVAL,
    RESTORE_CLEANUP_POLL_TIMEOUT,
    RESTORE_CLEANUP_REQUEST_TIMEOUT,
    RESTORE_FAST_POLL_INTERVAL,
    RESTORE_FAST_POLL_TIMEOUT,
    RESTORE_FULL_NAME,
    RESTORE_PASSIVE_SYNC_NAME,
    RESTORE_PLURAL,
    RESTORE_POLL_INTERVAL,
    RESTORE_WAIT_TIMEOUT,
    SPEC_SYNC_RESTORE_WITH_NEW_BACKUPS,
    SPEC_VELERO_MANAGED_CLUSTERS_BACKUP_NAME,
    VELERO_BACKUP_LATEST,
    VELERO_BACKUP_SKIP,
)
from lib.decommission_outcome import UNSUCCESSFUL_OUTCOMES
from lib.exceptions import FatalError, PreconditionConflict, SwitchoverError, TargetDisappeared, TransientError
from lib.kube_client import KubeClient
from lib.migration_cleanup import (
    absence_poll,
    cleanup_intent,
    cleanup_schedule,
    cleanup_step,
    delete_outcome,
    final_absence,
    generic_cleanup_restores,
    poll_read_timeout,
    pre_delete,
    repair_cleanup,
    require_locator_absent,
    require_old_hub_evidence,
    require_within_deadline,
    teardown_revalidated,
)
from lib.migration_evidence import MigrationEvidenceError
from lib.run_record import RunRecord, StateStructureError
from lib.strict_read import StrictReadStatus
from lib.utils import Phase, StateManager, dry_run_skip, is_acm_version_ge
from lib.waiter import WaitConditionResult, wait_for_condition
from modules.backup_continuity import BackupContinuityError, resolve_enable_boundary, verify_backup_continuity

from .activation import SecondaryActivation
from .backup_schedule import (
    BACKUP_COLLISION_PHASE,
    BackupScheduleManager,
    classify_backup_schedule_collision,
    fail_on_multiple_backup_schedules,
)
from .decommission import Decommission

logger = logging.getLogger("acm_switchover")


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _identifies_restore(restore: Any, name: str) -> bool:
    """Whether this reply is the backup namespace's Restore ``name``, with a usable name, UID and resourceVersion.

    A list row may leave out its kind and apiVersion, but may not carry others.
    """
    metadata = restore.get("metadata") if isinstance(restore, dict) else None
    if not isinstance(metadata, dict):
        return False
    if (restore.get("kind", "Restore"), restore.get("apiVersion", CLUSTER_BACKUP_API_VERSION_FULL)) != (
        "Restore",
        CLUSTER_BACKUP_API_VERSION_FULL,
    ):
        return False
    return (metadata.get("name"), metadata.get("namespace")) == (name, BACKUP_NAMESPACE) and all(
        isinstance(value, str) and value and value == value.strip()
        for value in (name, metadata.get("uid"), metadata.get("resourceVersion"))
    )


def _require_bindable_restores(restores: Sequence[Dict]) -> None:
    """Refuse the whole inventory, before any DELETE, when one of its Restores could not be bound to."""
    names = [restore["metadata"]["name"] for restore in restores]
    for name, restore in zip(names, restores):
        if not _identifies_restore(restore, name):
            raise SwitchoverError(
                f"Restore {name} was listed with another kind or apiVersion, without metadata.namespace "
                f"{BACKUP_NAMESPACE}, or without a usable metadata.name, metadata.uid or metadata.resourceVersion, "
                "so a DELETE could not be bound to it. Nothing was deleted."
            )
        if names.count(name) > 1:
            raise SwitchoverError(
                f"Restore {name} was listed more than once, so a DELETE could not be bound to one object. "
                "Nothing was deleted. Inspect the hub, then rerun finalization."
            )


def _replaced_restore_message(name: str, read_uid: str, found_uid: str) -> str:
    return (
        f"Restore {name} was replaced after it was read (UID {read_uid} was read, UID {found_uid} is there now). "
        "The replacement was not deleted. Inspect it, then rerun finalization."
    )


def _unexpected_restores_message(names: Sequence[str]) -> str:
    return (
        "Found unexpected Restore resource(s) blocking BackupSchedule enablement: "
        + ", ".join(names)
        + ". Refusing to delete non-switchover Restore resources automatically."
    )


def _old_hub_restore_body() -> Dict[str, Any]:
    """The passive sync Restore every old hub gets when it becomes the new secondary."""
    return {
        "apiVersion": CLUSTER_BACKUP_API_VERSION_FULL,
        "kind": "Restore",
        "metadata": {
            "name": RESTORE_PASSIVE_SYNC_NAME,
            "namespace": BACKUP_NAMESPACE,
        },
        "spec": {
            SPEC_SYNC_RESTORE_WITH_NEW_BACKUPS: True,
            "restoreSyncInterval": "10m",
            "cleanupBeforeRestore": CLEANUP_BEFORE_RESTORE_VALUE,
            SPEC_VELERO_MANAGED_CLUSTERS_BACKUP_NAME: VELERO_BACKUP_SKIP,
            "veleroCredentialsBackupName": VELERO_BACKUP_LATEST,
            "veleroResourcesBackupName": VELERO_BACKUP_LATEST,
        },
    }


# The Restore controller's finalizer update writes the whole object back, and its Go type
# (metav1.Duration) spells the requested 10m as 10m0s, so a read-back may see either.
_SYNC_INTERVAL_READ_BACK = ("10m", "10m0s")


def _old_hub_restore_mismatch(live: Optional[Dict], requested_spec: Dict[str, Any], created_uid: str) -> Optional[str]:
    """Why the Restore read back is not the one just created, or None when it is."""
    if live is None:
        return "it is absent"
    metadata = live.get("metadata") or {}
    if metadata.get("uid") != created_uid:
        return f"found UID {metadata.get('uid')}, created UID {created_uid}"
    if metadata.get("deletionTimestamp"):
        return "it is being deleted"
    live_spec = live.get("spec")
    if not isinstance(live_spec, dict):
        return "it has no spec"

    def as_requested(key: str, value: Any) -> bool:
        live_value = live_spec.get(key)
        # The type counts too: 1 == True in Python, and the API's booleans are not numbers.
        return type(live_value) is type(value) and live_value in (
            _SYNC_INTERVAL_READ_BACK if key == "restoreSyncInterval" else (value,)
        )

    different = sorted(key for key, value in requested_spec.items() if not as_requested(key, value))
    return f"these spec fields differ from the request: {', '.join(different)}" if different else None


# A strict read that would end after the absence-poll deadline: never classified.
_DEADLINE_PASSED = object()

MCH_CRITICAL_WAITING_REASONS = frozenset(
    {"CrashLoopBackOff", "ImagePullBackOff", "ErrImagePull", "CreateContainerConfigError"}
)


def _extract_waiting_reasons(container_statuses: Any) -> List[str]:
    """Collect critical container waiting reasons from Pod status container lists."""
    reasons: List[str] = []
    if not isinstance(container_statuses, list):
        return reasons
    for entry in container_statuses:
        if not isinstance(entry, dict):
            continue
        reason = ((entry.get("state") or {}).get("waiting") or {}).get("reason")
        if isinstance(reason, str) and reason in MCH_CRITICAL_WAITING_REASONS:
            reasons.append(reason)
    return reasons


def _find_unhealthy_mch_pods(pods: List[Dict[str, Any]]) -> List[str]:
    """Return descriptions for MCH pods that are not Running/Ready or have critical waiting errors."""
    unhealthy: List[str] = []
    for pod in pods:
        if not isinstance(pod, dict):
            unhealthy.append("unknown (malformed pod)")
            continue
        pod_name = (pod.get("metadata") or {}).get("name") or "unknown"
        status = pod.get("status") or {}
        phase = status.get("phase")
        if phase == "Succeeded":
            continue
        conditions = status.get("conditions") or []
        is_ready = any(
            isinstance(cond, dict) and cond.get("type") == "Ready" and cond.get("status") == "True"
            for cond in conditions
        )
        container_statuses = (
            status.get("container_statuses")
            if status.get("container_statuses") is not None
            else (status.get("containerStatuses") or [])
        )
        waiting_reasons = _extract_waiting_reasons(container_statuses)
        if waiting_reasons:
            unhealthy.append(f"{pod_name} ({', '.join(waiting_reasons)})")
        elif phase != "Running":
            unhealthy.append(f"{pod_name} (phase={phase})")
        elif not is_ready:
            unhealthy.append(f"{pod_name} (not ready)")
    return unhealthy


def _collision_repair_body(schedule_name: str, schedule: Dict[str, Any]) -> Dict[str, Any]:
    """The re-create body: name, namespace, labels, annotations and spec; no server-managed metadata."""
    metadata = schedule.get("metadata") or {}
    return {
        "apiVersion": CLUSTER_BACKUP_API_VERSION_FULL,
        "kind": "BackupSchedule",
        "metadata": {
            "name": schedule_name,
            "namespace": BACKUP_NAMESPACE,
            "labels": copy.deepcopy(metadata.get("labels") or {}),
            "annotations": copy.deepcopy(metadata.get("annotations") or {}),
        },
        "spec": copy.deepcopy(schedule.get("spec") or {}),
    }


def _replaced_before_delete(schedule_name: str, classified_uid: str, live_uid: Optional[str]) -> str:
    """The refusal when the object at the name is no longer the classified schedule; nothing was deleted."""
    live = f" (now uid {live_uid})" if live_uid else ""
    return (
        f"BackupSchedule {schedule_name} was not deleted: it is no longer the BackupSchedule classified in "
        f"BackupCollision (uid {classified_uid}){live}; it was left intact. Rerun finalization."
    )


def _describe_repair_failure(error: BaseException) -> str:
    """An API failure as its status and reason only: str(ApiException) carries response headers and body."""
    if isinstance(error, ApiException):
        return f"API error {error.status} {error.reason}"
    return str(error)


def _schedule_phase(schedule: Dict[str, Any]) -> Optional[str]:
    status = schedule.get("status")
    phase = status.get("phase") if isinstance(status, dict) else None
    return phase if isinstance(phase, str) else None


def _describe_schedule(schedule: Optional[Dict[str, Any]], deleted_uid: Optional[str]) -> str:
    """Identity facts of the object at the name, for a refusal message."""
    if schedule is None:
        return "absent after the create"
    metadata = schedule.get("metadata") or {}
    uid = metadata.get("uid") or "unknown"
    facts = [f"uid {uid}" + (", the deleted schedule" if uid == deleted_uid else "")]
    if metadata.get("deletionTimestamp"):
        facts.append("being deleted")
    phase = _schedule_phase(schedule)
    if phase:
        facts.append(f"phase {phase}")
    return ", ".join(facts)


def _stranded_schedule_guidance(body: Dict[str, Any]) -> str:
    """Operator guidance once a repair DELETE may have run. A BackupSchedule spec carries no secrets."""
    metadata = body["metadata"]
    return (
        f"The new active hub may have no BackupSchedule. Check with "
        f"'oc get backupschedule -n {metadata['namespace']}'; if none exists, re-create "
        f"{metadata['name']} in {metadata['namespace']} with this spec: {json.dumps(body['spec'], sort_keys=True)}"
    )


class Finalization:
    """Handles finalization steps on secondary hub."""

    def __init__(
        self,
        secondary_client: KubeClient,
        state_manager: StateManager,
        acm_version: str,
        primary_client: Optional[KubeClient] = None,
        primary_has_observability: bool = False,
        dry_run: bool = False,
        old_hub_action: str = "secondary",
        manage_auto_import_strategy: bool = False,
        disable_observability_on_secondary: bool = False,  # deprecated, no-op
        restore_only: bool = False,
        acknowledge_observability_not_migrated: bool = False,
        migration_cleanup_repair: Optional[Dict] = None,
        require_backup_continuity: bool = False,
    ):
        # `disable_observability_on_secondary` is deprecated and intentionally
        # unused: old-hub observability cleanup is now driven by detected
        # observability state, not this flag. Kept in the signature only for
        # CLI/back-compat. Explicitly discard it to make the intent clear.
        del disable_observability_on_secondary
        self.secondary = secondary_client
        self.state = state_manager
        self.acm_version = acm_version
        self.primary = primary_client
        self.primary_has_observability = primary_has_observability
        self.dry_run = dry_run
        self.old_hub_action = old_hub_action  # "secondary", "decommission", or "none"
        self.manage_auto_import_strategy = manage_auto_import_strategy
        self.restore_only = restore_only
        # Workflow-owned history-free recovery requires ordinary enablement and new
        # proof, including terminal-journal retries; no historical no-schedule success.
        self.require_backup_continuity = require_backup_continuity
        # Operator acknowledgement that destination observability was never migrated.
        # CLI validation restricts it to old_hub_action=decommission; it converts one
        # proven-absent destination block and nothing else.
        self.acknowledge_observability_not_migrated = acknowledge_observability_not_migrated
        # A validated --repair-migration-cleanup request (lib.validation): an audited
        # acknowledgement checked against the journal and a fresh strict read, never evidence.
        self.migration_cleanup_repair = migration_cleanup_repair
        self.backup_manager = BackupScheduleManager(
            secondary_client,
            state_manager,
            "secondary hub",
            dry_run=dry_run,
        )
        self._cached_schedules: Optional[List[Dict]] = None  # Cache for backup schedules
        # Tri-state outcome of this pass's enable step (#756): None = not run yet,
        # True = a BackupSchedule existed/was enabled, False = skipped in fresh restore-only.
        self._backup_schedule_present_at_enable: Optional[bool] = None
        # The migration journal this pass reconciled; every enabled-BackupSchedule write is gated on it.
        self._cleanup_journal: Optional[Dict] = None
        self.run_record = RunRecord(self.state)

    def _step(self, step_name: str) -> AbstractContextManager:
        """Guard one step; a dry-run consults completion markers but never records one.

        A dry-run skips the step's work, so a marker it recorded would let a later
        executing run skip work that never ran.
        """
        if self.dry_run:
            return nullcontext(not self.state.is_step_completed(step_name))
        return self.state.step(step_name, logger)

    def _run_skippable_step(
        self,
        step_name: str,
        action: Callable[[], Any],
        *,
        force_run: bool = False,
    ) -> None:
        """Run a step and mark it completed only when it actually executed.

        A step that skips itself (returns ``False``) leaves no completion marker so
        a later retry can run it once prerequisites exist. Dry-runs consult markers
        but never record them.
        """
        already_completed = self.state.is_step_completed(step_name)
        if already_completed:
            logger.info("Step already completed: %s", step_name)
            if not force_run:
                return
        result = action()
        if not already_completed and result is not False and not self.dry_run:
            self.state.mark_step_completed(step_name)

    def finalize(self) -> bool:  # noqa: C901
        """
        Execute finalization steps.

        Returns:
            True if finalization completed successfully
        """
        logger.info("Starting finalization...")

        try:
            # R4-04: the journaled Restore cleanup runs on every pass, ahead of every old-hub
            # action and of BackupSchedule enablement; the journal, not a marker, decides it.
            journal = self._run_restore_cleanup_transaction()
            self._cleanup_journal = journal

            # When the old hub remains as a secondary, the runbook requires MCO deletion.
            if self.primary and self.old_hub_action == "secondary" and self.primary_has_observability:
                with self._step("disable_observability_on_secondary") as should_run:
                    if should_run:
                        self._disable_observability_on_old_hub()

            # Step 11: Enable BackupSchedule on new hub
            self._run_skippable_step(
                "enable_backup_schedule",
                lambda: self._enable_backup_schedule(journal),
            )

            self._run_skippable_step(
                "verify_backup_schedule_enabled",
                self._verify_backup_schedule_enabled,
                force_run=self.restore_only and self.require_backup_continuity,
            )

            # Fix BackupSchedule collision if detected
            self._run_skippable_step(
                "fix_backup_collision",
                self._fix_backup_schedule_collision,
            )

            # Verify new backups are being created
            self._run_skippable_step(
                "verify_new_backups",
                lambda: self._verify_new_backups(
                    timeout=(
                        BACKUP_VERIFY_TIMEOUT
                        if self._backup_schedule_present_at_enable is False
                        else self._get_backup_verify_timeout()
                    )
                ),
            )

            self._run_skippable_step(
                "verify_backup_integrity",
                self._verify_backup_integrity,
            )

            with self._step("verify_mch_health") as should_run:
                if should_run:
                    self._verify_multiclusterhub_health()

            # Ensure auto-import strategy reset to default (ACM 2.14+)
            self._run_reset_auto_import_strategy_step()

            # Handle old primary hub based on --old-hub-action
            with self._step("handle_old_hub") as should_run:
                if should_run:
                    self._handle_old_hub()

            if self.primary and self.old_hub_action not in ("decommission", "none"):
                with self._step("verify_old_hub_state") as should_run:
                    if should_run:
                        self._verify_old_hub_state()

            logger.info("Finalization completed successfully")
            return True

        except SwitchoverError as e:
            logger.error("Finalization failed: %s", e)
            self.state.add_error(str(e), Phase.FINALIZATION.value)
            return False
        except Exception as e:
            logger.error("Unexpected error during finalization: %s", e)
            self.state.add_error(f"Unexpected: {str(e)}", Phase.FINALIZATION.value)
            return False

    def _enable_backup_schedule(self, journal: Optional[Dict] = None) -> bool:
        """Enable BackupSchedule on new hub (version-aware).

        Important: Before creating the BackupSchedule, we must delete any active
        restore resources. ACM will not allow a BackupSchedule to run while a
        restore is active (to prevent data corruption). The journaled Restore is
        already gone through its own transaction; a fresh strict read must still
        prove its locator empty immediately before enablement.

        Returns:
            True when a BackupSchedule exists/was enabled, False when no
            BackupSchedule exists and none was saved in state.
        """
        logger.info("Enabling BackupSchedule on new hub...")

        # First, delete any other switchover restore resources
        self._cleanup_restore_resources(journal)
        if not self.dry_run:
            self._require_journaled_locator_absent(journal)

        # Now create/enable the BackupSchedule. A retry interrupted after the boundary save
        # re-enters before the step marker; the workflow entry guard already proved that
        # saved boundary, so keep it and start a new watch only when none is saved.
        enabled = self.backup_manager.ensure_enabled(self.acm_version)
        schedule_present = enabled is not False
        if not self.dry_run:
            self._backup_schedule_present_at_enable = schedule_present
            if (
                schedule_present or (self.restore_only and not self.require_backup_continuity)
            ) and not self.run_record.backup_continuity_inputs().get("enabled_at_present"):
                self.run_record.record_backup_watch_started(datetime.now(timezone.utc).isoformat())
        return schedule_present

    # -- R4-04 durable Restore-cleanup transaction (July design section 4a) --

    def _run_restore_cleanup_transaction(self) -> Optional[Dict]:
        """Reconcile the journaled Restore cleanup to a terminal state, or fail before any other work.

        The strict journal is loaded and validated first; the journal alone decides
        the step. A fresh teardown barrier and durable intent precede the guarded
        DELETE; recovery and an operator repair are durable journal writes. A
        dry-run reads and writes nothing and reports the step it would take.
        Returns the journal the rest of finalization relies on (None only in a
        dry-run without one).
        """
        if self.dry_run:
            return self._preview_restore_cleanup()
        journal = self._load_cleanup_journal()
        if journal is not None:
            # #422 (amendment 2026-12-01 section 4.2 rule 2): the journaled controller lane is
            # proven before the step decision, so it covers the barrier, the guarded delete, an
            # operator repair and a terminal journal alike.
            SecondaryActivation(self.secondary, self.state).require_journaled_controller_contract(journal)
        step = self._evidence(
            cleanup_step, journal=journal, repair_requested=self.migration_cleanup_repair is not None
        )["step"]
        if step == "repair":
            return self._repair_restore_cleanup(journal)
        if step == "revalidate":
            journal = self._revalidate_for_teardown(journal)
            operation_id = str(uuid.uuid4())
            journal = self._persist_decision(
                self._evidence(cleanup_intent, journal=journal, operation_id=operation_id, now=_now_iso())
            )
            logger.info("Recorded cleanup intent %s for Restore %s", operation_id, journal["restore"]["name"])
            step = "delete"
        if step == "delete":
            journal = self._delete_journaled_restore(journal)
        return journal

    def _preview_restore_cleanup(self) -> Optional[Dict]:
        journal = self._load_cleanup_journal()
        if journal is None:
            logger.info("[DRY-RUN] Would revalidate and delete the journaled Restore under its UID and resourceVersion")
            return None
        step = self._evidence(
            cleanup_step, journal=journal, repair_requested=self.migration_cleanup_repair is not None
        )["step"]
        logger.info("[DRY-RUN] Journaled Restore %s cleanup step: %s", journal["restore"]["name"], step)
        return journal

    def _load_cleanup_journal(self) -> Optional[Dict]:
        """The validated migration journal; restore-only and full runs journal it at activation too."""
        try:
            return self.run_record.migration_backups()
        except (MigrationEvidenceError, StateStructureError) as exc:
            raise FatalError(f"The recorded migration journal is invalid and blocks finalization: {exc}") from exc

    def _revalidate_for_teardown(self, journal: Dict) -> Dict:
        """The July section 4a evidence barrier, on every pass that has not created intent.

        The completion proof activation recorded is re-run live against the journaled
        Restore (identity, generation, owned spec, cleanup policy, accepted child
        evidence and frozen Backups); only its success records
        restore.teardown_revalidated_at, which a later pass keeps but never trusts.
        """
        SecondaryActivation(self.secondary, self.state).revalidate_completion_evidence(journal)
        decision = self._evidence(teardown_revalidated, journal=journal, now=_now_iso())
        if decision["write"]:
            self._persist_journal(decision["candidate"])
        logger.info("Teardown revalidation passed for Restore %s", journal["restore"]["name"])
        return decision["candidate"]

    def _delete_journaled_restore(self, journal: Dict) -> Dict:
        """Delete the journaled Restore under UID and resourceVersion, then prove its absence.

        Every attempt re-reads and re-validates the locator in full; a conflict or a
        404 retries within the shared bound. Only this uninterrupted attempt, holding
        the most recent accepted DELETE, may write completion; a replacement or an
        absence it did not prove is recorded as recovery and blocks.
        """
        schedule = cleanup_schedule()
        name, namespace = journal["restore"]["name"], journal["restore"]["namespace"]
        for attempt in range(1, schedule["attempts"] + 1):
            decision = self._evidence(
                pre_delete, journal=journal, live=self._strict_get_journaled_restore(journal), now=_now_iso()
            )
            if decision["action"] == "recover":
                self._record_recovery(decision["candidate"])
            logger.info("Deleting journaled Restore %s under its UID and resourceVersion", name)
            result = self.secondary.delete_restore_guarded(
                name,
                namespace=namespace,
                uid=decision["uid"],
                resource_version=decision["resource_version"],
                timeout_seconds=schedule["request_timeout"],
            )
            outcome = self._evidence(
                delete_outcome,
                journal=journal,
                result=result,
                resource_version=decision["resource_version"],
                attempt=attempt,
                now=_now_iso(),
            )
            if outcome["outcome"] == "accepted":
                journal = self._persist_decision(outcome)
                break
            logger.warning("Guarded delete of %s removed nothing (%s); re-validating", name, result.get("reason"))
        # The poll timeout is elapsed time: waits, reads and the final verification all count.
        deadline = time.monotonic() + schedule["poll_timeout"]
        for delay in schedule["poll_delays"]:
            if delay:
                time.sleep(max(0.0, min(delay, deadline - time.monotonic())))
            live = self._strict_get_before(journal, deadline)
            if live is _DEADLINE_PASSED:
                break
            poll = self._evidence(absence_poll, journal=journal, live=live, now=_now_iso())
            if poll["state"] == "recover":
                self._require_within(deadline)
                self._record_recovery(poll["candidate"])
            if poll["state"] == "absent":
                live = self._strict_get_before(journal, deadline)
                if live is _DEADLINE_PASSED:
                    break
                final = self._evidence(final_absence, journal=journal, live=live, now=_now_iso())
                # Re-checked at the decision itself, never taken from the read's check.
                self._require_within(deadline)
                if final["state"] == "recover":
                    self._record_recovery(final["candidate"])
                logger.info("Journaled Restore %s deleted and its absence verified", name)
                return self._persist_decision(final)
        raise FatalError(
            f"Timeout waiting for the journaled Restore {name} to disappear after "
            f"{schedule['poll_timeout']}s; the cleanup stays resumable"
        )

    def _strict_get_before(self, journal: Dict, deadline: float):
        """One strict locator GET within the floored remaining poll budget; _DEADLINE_PASSED once it is spent."""
        timeout = self._evidence(poll_read_timeout, remaining=deadline - time.monotonic())
        if timeout is None:
            return _DEADLINE_PASSED
        live = self._strict_get_journaled_restore(journal, request_timeout=timeout)
        return _DEADLINE_PASSED if time.monotonic() > deadline else live

    def _require_within(self, deadline: float) -> None:
        """The poll deadline, checked immediately before a poll decision is persisted."""
        self._evidence(require_within_deadline, remaining=deadline - time.monotonic())

    def _repair_restore_cleanup(self, journal: Dict) -> Dict:
        """Record the operator's audited repair once a fresh strict read proves the locator absent."""
        decision = self._evidence(
            repair_cleanup,
            journal=journal,
            request=self.migration_cleanup_repair,
            live=self._strict_get_journaled_restore(journal),
            now=_now_iso(),
        )
        journal = self._persist_decision(decision)
        repair = journal["cleanup"]["repair"]
        logger.warning(
            "Restore cleanup %s repaired by %s (%s); no delete or absence is claimed for this run",
            journal["cleanup"]["operation_id"],
            repair["actor"],
            repair["reason"],
        )
        return journal

    def _require_journaled_locator_absent(self, journal: Optional[Dict]) -> None:
        """Immediately before enablement: terminal cleanup and a fresh strict read proving absence."""
        live = self._strict_get_journaled_restore(journal) if journal is not None else None
        self._evidence(require_locator_absent, journal=journal, live=live)

    def _require_old_hub_evidence(self) -> None:
        """Immediately before an integrated old-hub action: the complete evidence and a fresh absent locator.

        The cleanup transaction ran first in this pass, so a cleanup it started was
        preceded by this pass's teardown barrier. A dry-run previews and is never gated.
        """
        if self.dry_run:
            return
        journal = self._cleanup_journal
        live = self._strict_get_journaled_restore(journal) if journal is not None else None
        self._evidence(require_old_hub_evidence, journal=journal, live=live)

    def _strict_get_journaled_restore(self, journal: Dict, request_timeout: Optional[int] = None) -> Optional[Dict]:
        """One strict GET of the journaled locator: the object, None for a proven 404, or FatalError."""
        restore = journal["restore"]
        outcome = self.secondary.get_custom_resource_strict(
            group=CLUSTER_BACKUP_API_GROUP,
            version=CLUSTER_BACKUP_API_VERSION,
            plural=RESTORE_PLURAL,
            name=restore["name"],
            namespace=restore["namespace"],
            **({} if request_timeout is None else {"request_timeout": request_timeout}),
        )
        if outcome.status is StrictReadStatus.OBJECT_ABSENT:
            return None
        if not outcome.is_success:
            raise FatalError(
                f"Restore {restore['name']} could not be read ({outcome.status.value}: {outcome.reason}); "
                "unreadable is never absent, so the cleanup state is unchanged"
            )
        return outcome.resource

    def _record_recovery(self, candidate: Dict) -> None:
        """Durably record recovery_required, then block with the operator's repair guidance."""
        self._persist_journal(candidate)
        cleanup = candidate["cleanup"]
        recovery = cleanup["recovery"]
        observed = f", observed UID {recovery['observed_uid']}" if recovery["observed_uid"] else ""
        raise FatalError(
            f"The journaled Restore {cleanup['name']} cleanup requires recovery ({recovery['reason_code']}{observed}). "
            "Nothing at the locator was deleted or adopted. Inspect the destination hub, then acknowledge with "
            "--repair-migration-cleanup and the --cleanup-repair-* options, naming run ID "
            f"{candidate['run_id']} and operation ID {cleanup['operation_id']}."
        )

    def _persist_decision(self, decision: Dict) -> Dict:
        self._persist_journal(decision["candidate"])
        return decision["candidate"]

    def _persist_journal(self, candidate: Dict) -> None:
        """Durably record a journal transition through RunRecord; a failure stops before the next mutation."""
        try:
            self.run_record.record_migration_backups(candidate)
        except MigrationEvidenceError as exc:
            raise FatalError(f"The migration journal transition was refused: {exc}") from exc
        except OSError as exc:
            raise FatalError(f"The migration journal could not be recorded durably: {exc}") from exc

    @staticmethod
    def _evidence(function, *args, **kwargs):
        """Call a pure evidence helper, turning its fail-closed refusal into a FatalError."""
        try:
            return function(*args, **kwargs)
        except MigrationEvidenceError as exc:
            raise FatalError(f"Migration evidence refused ({exc})") from exc

    @staticmethod
    def _is_cleanup_candidate_restore(restore: Dict) -> bool:
        """Return True when the restore is owned by the switchover workflow."""
        restore_name = (restore.get("metadata", {}) or {}).get("name", "")
        if restore_name in {RESTORE_PASSIVE_SYNC_NAME, RESTORE_FULL_NAME, MANAGED_CLUSTER_RESTORE_NAME}:
            return True
        return (restore.get("spec", {}) or {}).get(SPEC_SYNC_RESTORE_WITH_NEW_BACKUPS) is True

    def _cleanup_restore_resources(self, journal: Optional[Dict] = None):
        """Delete restore resources before enabling BackupSchedule.

        ACM backup operator won't allow BackupSchedule to be active while
        a Restore resource exists. We need to clean them up first.

        Before deletion, we archive the restore details to the state file
        for audit trail and troubleshooting purposes.

        This method discovers all restores dynamically by strictly listing all
        Restore resources in the backup namespace, rather than relying on
        hardcoded names. The journaled Restore locator is reserved for its own
        transaction: only once that cleanup is terminal are the other
        switchover Restores classified here, and an object at the journaled
        locator blocks instead of being deleted.

        Each DELETE is bound to the object the inventory showed (#611): see
        _delete_judged_restore. A refused one does not stop the others, and any
        of them fails the cleanup before BackupSchedule enablement.
        """
        archived_restores = []
        delete_failures = []

        # Strictly list all restores in the namespace
        outcome = self.secondary.list_custom_resources_strict(
            group=CLUSTER_BACKUP_API_GROUP,
            version=CLUSTER_BACKUP_API_VERSION,
            plural=RESTORE_PLURAL,
            namespace=BACKUP_NAMESPACE,
            kind="Restore",
        )
        if not outcome.is_success:
            raise SwitchoverError(
                f"Restore inventory read failed before BackupSchedule enablement ({outcome.status.value}: "
                f"{outcome.reason})"
            )
        all_restores = outcome.items
        if not self.dry_run:
            all_restores = self._evidence(generic_cleanup_restores, journal=journal, restores=all_restores)["restores"]
        elif journal is not None:
            # A preview predicts the journaled Restore's guarded transaction separately.
            all_restores = [
                restore
                for restore in all_restores
                if (restore.get("metadata", {}) or {}).get("name") != journal["restore"]["name"]
            ]

        if not all_restores:
            logger.info("No restore resources found to clean up")
            return

        unexpected_restores = sorted(
            (restore.get("metadata", {}) or {}).get("name", "unknown")
            for restore in all_restores
            if not self._is_cleanup_candidate_restore(restore)
        )
        if unexpected_restores:
            raise SwitchoverError(_unexpected_restores_message(unexpected_restores))
        if not self.dry_run:
            _require_bindable_restores(all_restores)

        logger.info("Found %s switchover restore resource(s) to clean up", len(all_restores))

        deleted_uids: Dict[str, str] = {}
        for restore in all_restores:
            restore_name = (restore.get("metadata", {}) or {}).get("name", "unknown")
            try:
                # Archive restore details before deletion
                restore_archive = self._archive_restore_details(restore)
                archived_restores.append(restore_archive)
                logger.info(
                    "Archived restore '%s' details: phase=%s, veleroBackups=%s",
                    restore_name,
                    restore_archive.get("phase"),
                    restore_archive.get("velero_backups", {}),
                )

                logger.info("Deleting restore resource: %s", restore_name)
                if self.dry_run:
                    logger.info("[DRY-RUN] Would delete %s/%s", RESTORE_PLURAL, restore_name)
                    logger.info("Deleted restore resource: %s", restore_name)
                    continue
                deleted_uid = self._delete_judged_restore(
                    self.secondary, restore_name, restore, still_deletable=self._is_cleanup_candidate_restore
                )
                if deleted_uid is None:
                    logger.info("Restore resource already absent: %s", restore_name)
                else:
                    deleted_uids[restore_name] = deleted_uid
                    logger.info("Deleted restore resource: %s", restore_name)
            except Exception as e:
                logger.warning("Error deleting restore %s: %s", restore_name, e)
                delete_failures.append(str(e))

        # Save archived restores to state for audit trail
        if archived_restores:
            self.run_record.record_archived_restores(archived_restores)
            logger.info("Saved %s restore record(s) to state file", len(archived_restores))

        if delete_failures:
            raise SwitchoverError(
                "Failed to delete restore resource(s) before enabling BackupSchedule: " + "; ".join(delete_failures)
            )

        if deleted_uids:
            self._wait_for_restores_deleted(deleted_uids)

    @staticmethod
    def _read_restore_strict(client: KubeClient, name: str, request_timeout: Optional[int] = None) -> Optional[Dict]:
        """One strict GET of a Restore: the object, None for a proven 404, or SwitchoverError.

        A reply that does not name exactly this Restore, or carries no usable UID and
        resourceVersion, is a failed read: never absence, and never another object to act on.
        """
        outcome = client.get_custom_resource_strict(
            group=CLUSTER_BACKUP_API_GROUP,
            version=CLUSTER_BACKUP_API_VERSION,
            plural=RESTORE_PLURAL,
            name=name,
            namespace=BACKUP_NAMESPACE,
            **({} if request_timeout is None else {"request_timeout": request_timeout}),
        )
        if outcome.status is StrictReadStatus.OBJECT_ABSENT:
            return None
        failure = f"{outcome.status.value}: {outcome.reason}"
        if outcome.is_success:
            if _identifies_restore(outcome.resource, name):
                return outcome.resource
            failure = "the reply does not identify it by kind, name, namespace, UID and resourceVersion"
        raise SwitchoverError(
            f"Restore {name} could not be read ({failure}); unreadable is never absent. "
            "Rerun finalization after resolving the read failure."
        )

    def _delete_judged_restore(
        self, client: KubeClient, name: str, judged: Dict, *, still_deletable: Callable[[Dict], bool]
    ) -> Optional[str]:
        """Delete exactly the Restore the caller judged, never another one at its name (#611).

        ``name`` is the caller's and, like the judged UID, stays the target of every attempt; only
        the resourceVersion is refreshed. When a DELETE conflicts, a fresh strict read decides:
        the same UID is judged again by ``still_deletable`` and retried at its new
        resourceVersion, within the shared cleanup bound; another UID is kept.
        Only an accepted DELETE or a proven absence counts as success, so an unanswered or
        refused one fails and a rerun starts from a fresh read.

        Returns the UID whose disappearance the caller waits for, or None when it is already gone.
        """
        uid, resource_version = judged["metadata"]["uid"], judged["metadata"]["resourceVersion"]
        attempts = cleanup_schedule()["attempts"]
        for _attempt in range(attempts):
            result = client.delete_restore_guarded(
                name,
                namespace=BACKUP_NAMESPACE,
                uid=uid,
                resource_version=resource_version,
                timeout_seconds=DELETE_REQUEST_TIMEOUT,
            )
            if result["accepted"]:
                return uid
            if result["reason"] == "not_found":
                return None
            if result["reason"] != "precondition_failed":
                raise SwitchoverError(
                    f"The DELETE of Restore {name} was not confirmed ({result['reason']}), so it is not known to be "
                    "deleted. Check the hub, then rerun finalization: it starts from a fresh read."
                )
            current = self._read_restore_strict(client, name)
            if current is None:
                return None
            if current["metadata"]["uid"] != uid:
                raise SwitchoverError(_replaced_restore_message(name, uid, current["metadata"]["uid"]))
            if not still_deletable(current):
                raise SwitchoverError(_unexpected_restores_message([name]))
            resource_version = current["metadata"]["resourceVersion"]
        raise SwitchoverError(
            f"Restore {name} changed before each of {attempts} guarded DELETE attempts, so it was not deleted. "
            "Find out what keeps changing it, then rerun finalization."
        )

    def _poll_restore_names_once(
        self,
        deleted_uids: Mapping[str, str],
        deadline: float,
        timeout: int,
        last_present: Sequence[str],
    ) -> List[str]:
        """Run one bounded strict-GET pass across all deleted Restores before deadline.

        Only the deleted UID is waited for: another UID at the name is a replacement, which is
        kept and ends the wait at once.
        """
        still_present: List[str] = []
        for restore_name, deleted_uid in deleted_uids.items():
            request_timeout = poll_read_timeout(remaining=deadline - time.monotonic())
            if request_timeout is None:
                raise SwitchoverError(
                    "Timeout waiting for restore resource(s) to be deleted before enabling BackupSchedule "
                    f"after {timeout}s: {', '.join(still_present or last_present)}"
                )

            try:
                current = self._read_restore_strict(self.secondary, restore_name, request_timeout)
            except SwitchoverError as exc:
                if time.monotonic() >= deadline:
                    raise SwitchoverError(
                        "Timeout waiting for restore resource(s) to be deleted before enabling BackupSchedule "
                        f"after {timeout}s: {', '.join(still_present or last_present)}"
                    ) from exc
                raise SwitchoverError(
                    f"Failed to verify deletion of restore '{restore_name}' before enabling BackupSchedule: {exc}"
                ) from exc
            if current is None:
                continue
            if current["metadata"]["uid"] != deleted_uid:
                raise SwitchoverError(_replaced_restore_message(restore_name, deleted_uid, current["metadata"]["uid"]))
            still_present.append(restore_name)
        return still_present

    def _wait_for_restores_deleted(
        self,
        deleted_uids: Mapping[str, str],
        timeout: int = RESTORE_CLEANUP_POLL_TIMEOUT,
        interval: int = RESTORE_CLEANUP_POLL_INTERVAL,
    ) -> None:
        """Wait until all deleted non-journaled Restore resources disappear before enabling BackupSchedule."""
        logger.info(
            "Waiting for deletion of %s restore resource(s): %s",
            len(deleted_uids),
            ", ".join(deleted_uids),
        )
        start = time.monotonic()
        deadline = start + timeout
        last_present = list(deleted_uids)

        while True:
            if poll_read_timeout(remaining=deadline - time.monotonic()) is None:
                raise SwitchoverError(
                    "Timeout waiting for restore resource(s) to be deleted before enabling BackupSchedule "
                    f"after {timeout}s: {', '.join(last_present)}"
                )

            still_present = self._poll_restore_names_once(deleted_uids, deadline, timeout, last_present)
            if not still_present:
                if time.monotonic() > deadline:
                    raise SwitchoverError(
                        "Timeout waiting for restore resource(s) to be deleted before enabling BackupSchedule "
                        f"after {timeout}s: {', '.join(last_present)}"
                    )
                logger.info("All deleted restore resource(s) are absent")
                return

            last_present = still_present
            remaining_budget = deadline - time.monotonic()
            if poll_read_timeout(remaining=remaining_budget) is None:
                raise SwitchoverError(
                    "Timeout waiting for restore resource(s) to be deleted before enabling BackupSchedule "
                    f"after {timeout}s: {', '.join(last_present)}"
                )

            logger.debug(
                "Waiting for %s restore resource(s) to finish deleting: %s",
                len(last_present),
                ", ".join(last_present),
            )
            time.sleep(min(interval, remaining_budget))

    def _archive_restore_details(self, restore: dict) -> dict:
        """Extract and return important details from a Restore resource for archiving.

        Args:
            restore: The full Restore CR dict

        Returns:
            A dict containing the essential restore information for audit trail
        """
        metadata = restore.get("metadata", {})
        spec = restore.get("spec", {})
        status = restore.get("status", {})

        return {
            # Metadata details
            "name": metadata.get("name"),
            "namespace": metadata.get("namespace"),
            "uid": metadata.get("uid"),
            "resource_version": metadata.get("resourceVersion"),
            "generation": metadata.get("generation"),
            "creation_timestamp": metadata.get("creationTimestamp"),
            "labels": metadata.get("labels", {}),
            "annotations": metadata.get("annotations", {}),
            "owner_references": metadata.get("ownerReferences", []),
            "archived_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            # Spec details
            "velero_backups": {
                "veleroManagedClustersBackupName": spec.get("veleroManagedClustersBackupName"),
                "veleroCredentialsBackupName": spec.get("veleroCredentialsBackupName"),
                "veleroResourcesBackupName": spec.get("veleroResourcesBackupName"),
            },
            "sync_restore_with_new_backups": spec.get("syncRestoreWithNewBackups"),
            "restore_sync_interval": spec.get("restoreSyncInterval"),
            "cleanup_before_restore": spec.get("cleanupBeforeRestore"),
            # Status details
            "phase": status.get("phase"),
            "last_message": status.get("lastMessage"),
            "velero_managed_clusters_restore_name": status.get("veleroManagedClustersRestoreName"),
            "velero_credentials_restore_name": status.get("veleroCredentialsRestoreName"),
            "velero_resources_restore_name": status.get("veleroResourcesRestoreName"),
        }

    def _prove_backup_continuity(
        self,
        timeout,
        max_age_seconds=BACKUP_INTEGRITY_MAX_AGE_SECONDS,
        *,
        require_live_schedule: bool = False,
        allow_paused_schedule: bool = False,
    ):
        """Read current proof without changing historical names or step markers."""
        try:
            inputs = self.run_record.backup_continuity_inputs()
            boundary = resolve_enable_boundary(inputs, observed_at=datetime.now(timezone.utc))
            if inputs.get("verification_steps") and not inputs.get("recorded_name_present"):
                raise BackupContinuityError("missing_recorded_backup")
            name = inputs.get("recorded_name") if inputs.get("recorded_name_present") else None
            if inputs.get("recorded_name_present") and (not isinstance(name, str) or not name):
                raise BackupContinuityError("invalid_backup_identity")
            if require_live_schedule:
                self._require_live_backup_schedule(allow_paused=allow_paused_schedule)
            return verify_backup_continuity(
                self.secondary,
                enabled_at=boundary,
                recorded_name=name,
                timeout=timeout,
                poll_interval=BACKUP_POLL_INTERVAL,
                max_age_seconds=self._get_backup_max_age_seconds(max_age_seconds),
            )
        except BackupContinuityError as exc:
            raise SwitchoverError(str(exc)) from exc

    def _persist_verified_backup_name(self, verified_name: str, *, allow_initial_record: bool) -> None:
        """Persist a verified Backup name in RunRecord after full validation succeeds."""
        inputs = self.run_record.backup_continuity_inputs()
        recorded_present = bool(inputs.get("recorded_name_present"))
        recorded_name = inputs.get("recorded_name")
        if not recorded_present:
            if allow_initial_record:
                self.run_record.record_new_backup(verified_name)
        elif verified_name != recorded_name:
            logger.info(
                "Recorded backup %s exceeded age threshold; persisting newer verified backup %s",
                recorded_name,
                verified_name,
            )
            self.run_record.record_new_backup(verified_name)

    @dry_run_skip(message="Skipping new backup verification", return_value=True)
    def _verify_new_backups(self, timeout: int = BACKUP_VERIFY_TIMEOUT) -> bool:
        if self._restore_only_missing_backup_schedule():
            logger.warning(
                "Skipping backup continuity verification in restore-only mode because no BackupSchedule exists yet"
            )
            return False
        proof = self._prove_backup_continuity(timeout)
        self._persist_verified_backup_name(proof["name"], allow_initial_record=True)
        return True

    def _get_backup_verify_timeout(self) -> int:
        """Derive backup verification timeout from BackupSchedule cadence."""
        schedule_interval = self._get_backup_schedule_interval_seconds()
        if schedule_interval:
            derived_timeout = max(BACKUP_VERIFY_TIMEOUT, schedule_interval)
            logger.info(
                "Derived backup verification timeout from schedule cadence: %ss (interval=%ss)",
                derived_timeout,
                schedule_interval,
            )
            return derived_timeout
        return BACKUP_VERIFY_TIMEOUT

    def _get_backup_max_age_seconds(self, default_max_age: int) -> int:
        schedule_interval = self._get_backup_schedule_interval_seconds()
        if schedule_interval and schedule_interval > default_max_age:
            derived_max_age = schedule_interval + default_max_age
            logger.info(
                "Derived backup age threshold from schedule cadence: %ss (interval=%ss)",
                derived_max_age,
                schedule_interval,
            )
            return derived_max_age
        return default_max_age

    def _get_backup_schedule_interval_seconds(self) -> Optional[int]:
        schedules = self._get_backup_schedules()
        if not schedules:
            logger.warning("No BackupSchedule found; using default backup verification timeout")
            return None

        schedule = schedules[0]
        schedule_name = schedule.get("metadata", {}).get("name", BACKUP_SCHEDULE_DEFAULT_NAME)
        spec = schedule.get("spec", {}) or {}
        cron_expr = spec.get("veleroSchedule")

        if not cron_expr:
            logger.warning(
                "BackupSchedule %s missing spec.veleroSchedule; using default backup verification timeout",
                schedule_name,
            )
            return None

        interval = self._parse_cron_interval_seconds(cron_expr)
        if interval is None:
            logger.warning(
                "Unable to derive schedule cadence from BackupSchedule %s veleroSchedule=%s; "
                "using default backup verification timeout",
                schedule_name,
                cron_expr,
            )
        return interval

    @staticmethod
    def _parse_cron_interval_seconds(cron_expr: str) -> Optional[int]:
        """Estimate cron schedule interval in seconds for common Velero patterns.

        This is a simplified parser that supports typical Velero-style expressions
        such as '*/15 * * * *', '0 * * * *', '0 */4 * * *', or '0 0 * * *'. It does
        not handle all valid cron syntax (lists like '1,15,30', ranges like '1-5',
        or complex day-of-week/month combinations) and may return None or an approximate
        interval for those cases.
        """
        fields = cron_expr.split()
        if len(fields) != 5:
            return None

        minute, hour, dom, month, dow = fields

        def _parse_every(field: str) -> Optional[int]:
            if field.startswith("*/"):
                value = field[2:]
                if value.isdigit():
                    interval = int(value)
                    if interval > 0:
                        return interval
            return None

        def _is_number(field: str) -> bool:
            return field.isdigit()

        every_minute = _parse_every(minute)
        if every_minute and hour == dom == month == dow == "*":
            return every_minute * 60

        every_hour = _parse_every(hour)
        if every_hour and dom == month == dow == "*" and _is_number(minute):
            return every_hour * 3600

        if _is_number(minute) and hour == dom == month == dow == "*":
            return 3600

        every_day = _parse_every(dom)
        if every_day and month == dow == "*" and _is_number(minute) and _is_number(hour):
            return every_day * 86400

        if dom == "*" and month == "*" and dow == "*" and _is_number(minute) and _is_number(hour):
            return 86400

        if dom == "*" and month == "*" and _is_number(minute) and _is_number(hour) and dow.isdigit():
            return 7 * 86400

        if _is_number(minute) and _is_number(hour) and dom.isdigit() and month == "*" and dow == "*":
            return 30 * 86400

        return None

    def _check_velero_logs_for_backup(self, backup_name: str, tail_lines: int = 2000) -> None:
        """Scan recent Velero logs for errors related to a backup."""
        try:
            velero_pods = self.secondary.get_pods(
                namespace=BACKUP_NAMESPACE,
                label_selector="app.kubernetes.io/name=velero",
            )
        except Exception as e:
            logger.warning("Unable to list Velero pods for log inspection: %s", e)
            return

        if not velero_pods:
            logger.warning("No Velero pods found for log inspection")
            return

        error_hits = 0
        for pod in velero_pods:
            pod_name = pod.get("metadata", {}).get("name")
            if not pod_name:
                continue
            try:
                logs = self.secondary.get_pod_logs(
                    name=pod_name,
                    namespace=BACKUP_NAMESPACE,
                    container="velero",
                    tail_lines=tail_lines,
                )
            except Exception as e:
                logger.warning("Unable to read Velero logs from %s: %s", pod_name, e)
                continue

            if not logs:
                continue

            lines = [line for line in logs.splitlines() if backup_name in line]
            error_lines = [line for line in lines if "error" in line.lower() or "failed" in line.lower()]
            if error_lines:
                error_hits += len(error_lines)
                logger.warning(
                    "Velero logs from %s show %s error line(s) for backup %s",
                    pod_name,
                    len(error_lines),
                    backup_name,
                )

        if error_hits == 0:
            logger.info(
                "No Velero log errors found for backup %s (recent logs checked)",
                backup_name,
            )

    @dry_run_skip(message="Skipping backup integrity verification", return_value=True)
    def _verify_backup_integrity(self, max_age_seconds: int = BACKUP_INTEGRITY_MAX_AGE_SECONDS) -> bool:
        if self._restore_only_missing_backup_schedule():
            logger.warning(
                "Skipping backup integrity verification in restore-only mode because no BackupSchedule exists yet"
            )
            return False
        proof = self._prove_backup_continuity(self._get_backup_verify_timeout(), max_age_seconds)
        self._persist_verified_backup_name(proof["name"], allow_initial_record=False)
        self._check_velero_logs_for_backup(proof["name"])
        return True

    def _get_backup_schedules(self, force_refresh: bool = False) -> List[Dict]:
        """Get backup schedules with caching.

        Args:
            force_refresh: If True, bypass cache and fetch fresh data

        Returns:
            List of backup schedule resources
        """
        if self._cached_schedules is None or force_refresh:
            outcome = self.secondary.list_custom_resources_strict(
                group=CLUSTER_BACKUP_API_GROUP,
                version=CLUSTER_BACKUP_API_VERSION,
                plural=BACKUP_SCHEDULE_PLURAL,
                namespace=BACKUP_NAMESPACE,
            )
            if not outcome.is_success:
                raise SwitchoverError(
                    f"BackupSchedule inventory on the secondary hub could not be read ({outcome.status.value}: "
                    f"{outcome.reason})"
                )
            self._cached_schedules = outcome.items
        fail_on_multiple_backup_schedules(self._cached_schedules, "secondary hub")
        return self._cached_schedules

    def _restore_only_missing_backup_schedule(self, schedules: Optional[List[Dict]] = None) -> bool:
        """Return True when restore-only finalization should tolerate no BackupSchedule."""
        if not self.restore_only or self.require_backup_continuity or self._backup_schedule_present_at_enable is True:
            return False
        if self._backup_schedule_present_at_enable is False:
            return True
        if schedules is None:
            schedules = self._get_backup_schedules()
        return not schedules

    def _require_live_backup_schedule(self, *, allow_paused: bool = False) -> str:
        """Require a live BackupSchedule on the secondary hub and return its name."""
        schedules = self._get_backup_schedules()
        if not schedules:
            raise SwitchoverError("No BackupSchedule found while verifying finalization")
        schedule = schedules[0]
        schedule_name = schedule.get("metadata", {}).get("name", BACKUP_SCHEDULE_DEFAULT_NAME)
        if not allow_paused and schedule.get("spec", {}).get("paused", False):
            raise SwitchoverError(f"BackupSchedule {schedule_name} is still paused")
        return schedule_name

    @dry_run_skip(message="Skipping BackupSchedule verification", return_value=True)
    def _verify_backup_schedule_enabled(self) -> bool:
        """Ensure BackupSchedule is present and not paused."""
        schedules = [] if self._backup_schedule_present_at_enable is False else self._get_backup_schedules()

        if not schedules:
            if self._restore_only_missing_backup_schedule(schedules):
                logger.warning(
                    "No BackupSchedule found during restore-only finalization; manual backup setup is required"
                )
                return False
            raise SwitchoverError("No BackupSchedule found while verifying finalization")

        schedule_name = self._require_live_backup_schedule(allow_paused=False)
        logger.info("BackupSchedule %s is enabled", schedule_name)
        return True

    @dry_run_skip(message="Skipping MultiClusterHub health verification")
    def _verify_multiclusterhub_health(self, timeout: int = MCH_VERIFY_TIMEOUT, interval: int = MCH_VERIFY_INTERVAL):
        """Ensure MultiClusterHub reports healthy and pods are running, with wait."""

        logger.info("Verifying MultiClusterHub health...")
        start = time.time()

        while True:
            try:
                mch = self.secondary.get_custom_resource(
                    group="operator.open-cluster-management.io",
                    version="v1",
                    plural="multiclusterhubs",
                    name="multiclusterhub",
                    namespace=ACM_NAMESPACE,
                )
            except ApiException as e:
                if getattr(e, "status", None) == 404:
                    mch = None
                else:
                    raise

            if not mch:
                hubs = self.secondary.list_custom_resources(
                    group="operator.open-cluster-management.io",
                    version="v1",
                    plural="multiclusterhubs",
                    namespace=ACM_NAMESPACE,
                )
                if hubs:
                    mch = hubs[0]

            if not mch:
                raise SwitchoverError("No MultiClusterHub resource found on secondary hub")

            mch_name = (mch.get("metadata") or {}).get("name") or "multiclusterhub"
            phase = (mch.get("status") or {}).get("phase") or "unknown"

            pods = self.secondary.get_pods(namespace=ACM_NAMESPACE)
            unhealthy = _find_unhealthy_mch_pods(pods) if pods else []

            if phase == "Running" and pods and not unhealthy:
                logger.info("MultiClusterHub %s is Running and all pods are healthy", mch_name)
                return

            elapsed = time.time() - start
            unhealthy_summary = ", ".join(unhealthy) if unhealthy else ("no pods found" if not pods else "none")
            if elapsed >= timeout:
                raise SwitchoverError(
                    f"MultiClusterHub {mch_name} not healthy after {timeout}s "
                    f"(phase={phase}, unhealthy pods={unhealthy_summary})"
                )

            logger.info(
                "Waiting for MultiClusterHub %s to become healthy (phase=%s, unhealthy pods=%s)...",
                mch_name,
                phase,
                unhealthy_summary,
            )
            time.sleep(interval)

    def _disable_observability_on_old_hub(self) -> None:
        """Delete MultiClusterObservability on the old hub through the shared machine.

        GLM-H6: this method owns **no** MCO deletion logic. It keeps only the
        caller-specific concerns amendment section 11 item 2 assigns to Finalization --
        the gating below (with the R4-04 migration-evidence gate at this entry), the
        GitOps marker opt-in, and finalization-specific failure text -- and delegates the algorithm to ``Decommission.teardown_observability``.

        Expected failures arrive on the return channel, so this never catches an
        exception from the teardown; it inspects the outcome and raises its own
        ``SwitchoverError`` with finalization's message context. That is the
        documented adapter, not a second channel.
        """
        if not self.primary:
            logger.info("No primary client available, skipping observability disablement")
            return
        if self.old_hub_action != "secondary":
            logger.info(
                "Skipping observability disablement (old hub action is '%s')",
                self.old_hub_action,
            )
            return

        self._require_old_hub_evidence()
        logger.info("Disabling observability on old hub by deleting MultiClusterObservability...")

        decommission = Decommission(
            self.primary,
            self.primary_has_observability,
            run_record=self.run_record,
            dry_run=self.dry_run,
            secondary_client=self.secondary,
            acknowledge_observability_not_migrated=self.acknowledge_observability_not_migrated,
        )
        execution = decommission.teardown_observability(record_gitops_markers=True)

        if execution.outcome in UNSUCCESSFUL_OUTCOMES:
            raise SwitchoverError(
                "Failed to disable observability on the old hub: the MultiClusterObservability "
                f"teardown reported {execution.outcome.value}. The old hub was not left in the "
                "expected secondary state."
            )

    def _handle_old_hub(self):
        """
        Handle the old primary hub based on --old-hub-action setting.

        Options:
        - 'secondary': Set up passive sync restore for failback capability
        - 'decommission': Remove ACM components from old hub
        - 'none': Leave old hub unchanged (manual handling required)
        """
        if not self.primary:
            logger.debug("No primary client available, skipping old hub handling")
            return

        if self.old_hub_action == "none":
            logger.info("Old hub action is 'none' - leaving old primary hub unchanged")
            logger.info("NOTE: You will need to manually configure the old hub")
            return

        if self.old_hub_action == "secondary":
            logger.info("Setting up old primary hub as new secondary (for failback capability)...")
            self._require_old_hub_evidence()
            self._setup_old_hub_as_secondary()
            return

        if self.old_hub_action == "decommission":
            logger.info("Decommissioning old primary hub...")
            # #629: wait first, read-only, so the evidence proof below stays immediately
            # before the decommission (R4-04). The wait decides nothing: the gate inside
            # decommission() reads once afterwards and refuses or passes.
            self._wait_for_old_hub_detachment()
            self._require_old_hub_evidence()
            self._decommission_old_hub()
            return

        raise SwitchoverError(
            f"Unknown old_hub_action '{self.old_hub_action}'. " "Expected one of: secondary, decommission, none."
        )

    def _old_hub_decommission(self) -> Decommission:
        """The Decommission the integrated old-hub action uses, for its pre-wait and its run."""
        return Decommission(
            self.primary,
            self.primary_has_observability,
            run_record=self.run_record,
            dry_run=self.dry_run,
            secondary_client=self.secondary,
            acknowledge_observability_not_migrated=self.acknowledge_observability_not_migrated,
        )

    @dry_run_skip(message="Would wait for the old hub's ManagedClusters to become Available=Unknown")
    def _wait_for_old_hub_detachment(self) -> None:
        """#629: the read-only wait before the old-hub evidence check; it decides nothing.

        The old hub marks its ManagedClusters Unknown only after five missed lease periods,
        which can still be running when finalization reaches this step. Waiting here, before
        ``_require_old_hub_evidence``, keeps that proof fresh for the decommission.
        """
        if not self.primary:
            return
        self._old_hub_decommission().wait_for_detached_managed_clusters()

    @dry_run_skip(message="Would decommission old primary hub")
    def _decommission_old_hub(self):
        """
        Decommission the old primary hub by removing ACM components.

        This is run non-interactively as part of the switchover finalization.
        """
        if not self.primary:
            logger.debug("No primary client available, skipping decommission")
            return

        logger.warning("=" * 60)
        logger.warning("DECOMMISSIONING OLD PRIMARY HUB")
        logger.warning("This will remove ACM components from the old hub!")
        logger.warning("=" * 60)

        # #629: no wait here. `_wait_for_old_hub_detachment` already waited, before the
        # evidence check; the gate inside decommission() reads once and decides.
        decom = self._old_hub_decommission()

        # Run decommission non-interactively since we're in automated mode
        result = decom.decommission(interactive=False)
        for line in result.summary_lines():
            logger.info("Decommission summary - %s", line)

        # Explicit .succeeded, never dataclass truthiness: a partially mutated run
        # is both changed and unsuccessful, and truthiness cannot express that.
        if result.succeeded:
            logger.info("Old hub decommissioned successfully")
        elif result.refusal is not None:
            raise SwitchoverError(
                f"Old hub decommission refused: {result.refusal.message} "
                f"Substep outcomes: {'; '.join(result.summary_lines())}"
            )
        else:
            raise SwitchoverError(
                "Old hub decommission failed or completed incompletely. "
                "Manual cleanup is required before considering switchover finalized. "
                f"Substep outcomes: {'; '.join(result.summary_lines())}"
            )

    @dry_run_skip(message="Would set up old primary as secondary with passive sync")
    def _setup_old_hub_as_secondary(self):
        """
        Set up the old primary hub as a new secondary with passive sync restore.

        After switchover, the old primary should:
        1. NOT have a BackupSchedule (already handled by primary_prep)
        2. HAVE a passive sync restore to continuously receive backups from new primary

        This ensures the old hub is ready for a future failback if needed.
        """
        if not self.primary:
            logger.debug("No primary client available, skipping secondary setup")
            return

        logger.info("Setting up old primary hub as new secondary...")

        # Always delete and recreate the passive-sync restore. Even when the spec
        # already says "skip", stale status/controller state can leave the old hub
        # without a usable passive-sync restore for the next failback.
        existing_restore = self._read_restore_strict(self.primary, RESTORE_PASSIVE_SYNC_NAME)

        if existing_restore is not None:
            mc_backup = (existing_restore.get("spec") or {}).get(SPEC_VELERO_MANAGED_CLUSTERS_BACKUP_NAME)
            logger.info(
                "Existing passive sync restore on old primary has veleroManagedClustersBackupName=%s; "
                "deleting it so finalization creates a fresh passive-sync restore",
                mc_backup or "unknown",
            )
            try:
                deleted_uid = self._delete_judged_restore(
                    self.primary, RESTORE_PASSIVE_SYNC_NAME, existing_restore, still_deletable=lambda _restore: True
                )
            except SwitchoverError as e:
                raise SwitchoverError(f"Failed to delete stale passive sync restore on old primary hub: {e}") from e
            if deleted_uid is not None:
                self._wait_for_primary_restore_deletion(RESTORE_PASSIVE_SYNC_NAME, deleted_uid)

        self._create_old_hub_restore_proven()
        logger.info("Created passive sync restore on old primary hub")

    def _create_old_hub_restore_proven(self) -> None:
        """Create the old hub's passive sync Restore with one POST, then prove it with one strict read (#611).

        A Restore already at the name is a conflict: it is neither adopted nor changed. An
        unanswered create fails too, because a rerun reads the hub afresh and replaces whatever
        is there.
        """
        body = _old_hub_restore_body()
        failed = f"Failed to create passive sync restore on old primary hub: Restore {RESTORE_PASSIVE_SYNC_NAME}"
        result = self.primary.create_restore_guarded(body, namespace=BACKUP_NAMESPACE)
        if result["conflict"]:
            raise SwitchoverError(
                f"{failed} was not created because the name is already taken. The Restore found there was neither "
                "adopted nor changed. Inspect it, then rerun finalization."
            )
        if not result["accepted"]:
            raise SwitchoverError(
                f"{failed} was not confirmed ({result['reason']}), so it may or may not exist. Rerun finalization: "
                "it starts from a fresh read."
            )
        live = self._read_restore_strict(self.primary, RESTORE_PASSIVE_SYNC_NAME)
        mismatch = _old_hub_restore_mismatch(live, body["spec"], result["uid"])
        if mismatch:
            raise SwitchoverError(
                f"{failed} is not proven after its create: {mismatch}. Inspect it, then rerun finalization."
            )

    def _wait_for_primary_restore_deletion(
        self, restore_name: str, deleted_uid: str, timeout: int = RESTORE_WAIT_TIMEOUT
    ) -> None:
        """Wait until the deleted Restore (this UID) is gone from the old primary hub.

        A failed read or another UID at the name ends the wait at once.
        """

        def _poll_restore_deletion() -> WaitConditionResult:
            restore = self._read_restore_strict(self.primary, restore_name)
            if restore is None:
                return WaitConditionResult.complete("deleted")
            if restore["metadata"]["uid"] != deleted_uid:
                raise SwitchoverError(_replaced_restore_message(restore_name, deleted_uid, restore["metadata"]["uid"]))
            status = restore.get("status")
            phase = status.get("phase", "unknown") if isinstance(status, dict) else "unknown"
            return WaitConditionResult.pending(f"still present (phase={phase})")

        completed = wait_for_condition(
            f"deletion of restore {restore_name} on primary",
            _poll_restore_deletion,
            timeout=timeout,
            interval=RESTORE_POLL_INTERVAL,
            fast_interval=RESTORE_FAST_POLL_INTERVAL,
            fast_timeout=RESTORE_FAST_POLL_TIMEOUT,
            logger=logger,
        )
        if not completed:
            raise FatalError(f"Timeout waiting for restore {restore_name} to be deleted on primary after {timeout}s")

    def _fix_backup_schedule_collision(self) -> bool:
        """Repair an observed BackupSchedule collision by deleting and re-creating the schedule (#341).

        Upstream keeps a schedule in ``BackupCollision`` until it is deleted and re-created, and in
        that phase it has already stopped the Velero schedules. A schedule in any other phase is left
        alone: create and unpause already (re)initialise the Velero schedules, and on ACM 2.15+ an
        extra pause/unpause can itself trigger a collision. The decision comes from a fresh strict
        read (``classify_backup_schedule_collision``); an unreadable or paused schedule fails closed.
        The DELETE is preconditioned on the classified UID, so a replacement is never deleted.
        """
        if self.dry_run:
            self._preview_backup_schedule_collision_repair(self._get_backup_schedules(force_refresh=True))
            return True
        schedules = (
            [] if self._backup_schedule_present_at_enable is False else self._get_backup_schedules(force_refresh=True)
        )
        action = classify_backup_schedule_collision(schedules)

        if action == "missing":
            if self._restore_only_missing_backup_schedule(schedules):
                logger.warning(
                    "Skipping BackupSchedule collision repair in restore-only mode because no BackupSchedule exists yet"
                )
                return False
            raise SwitchoverError("No BackupSchedule found on new primary while repairing collision state")

        schedule = schedules[0]
        schedule_name = schedule.get("metadata", {}).get("name", BACKUP_SCHEDULE_DEFAULT_NAME)
        if action == "none":
            logger.info(
                "BackupSchedule %s is not in BackupCollision (phase: %s); no repair needed",
                schedule_name,
                schedule.get("status", {}).get("phase") or "not reported",
            )
            return True

        logger.warning("BackupSchedule %s reports BackupCollision; deleting and re-creating it", schedule_name)
        schedule_uid = schedule.get("metadata", {}).get("uid")
        if not isinstance(schedule_uid, str) or not schedule_uid:
            raise SwitchoverError(
                f"BackupSchedule {schedule_name} has no UID to guard the delete; it was left intact. "
                "Rerun finalization."
            )

        # Re-verify schedule still exists before deletion (handles race conditions)
        current_schedule = self.secondary.get_custom_resource(
            group=CLUSTER_BACKUP_API_GROUP,
            version=CLUSTER_BACKUP_API_VERSION,
            plural=BACKUP_SCHEDULE_PLURAL,
            name=schedule_name,
            namespace=BACKUP_NAMESPACE,
        )
        if current_schedule:
            current_uid = current_schedule.get("metadata", {}).get("uid")
            if current_uid != schedule_uid:
                raise SwitchoverError(_replaced_before_delete(schedule_name, schedule_uid, current_uid))
            # Use the latest object to avoid re-creating from stale data.
            schedule = current_schedule
        body = _collision_repair_body(schedule_name, schedule)

        # R4-04: an enabled BackupSchedule is recreated only after terminal Restore cleanup and a
        # fresh strict read proving the journaled locator empty, enablement marker or not. The
        # proof is the last step before the first mutation, never between the delete and the
        # re-create: a refusal or a read failure there would leave the hub without a schedule.
        self._require_journaled_locator_absent(self._cleanup_journal)
        if not current_schedule:
            logger.warning(
                "BackupSchedule %s no longer exists (may have been deleted by another process), creating new one",
                schedule_name,
            )
        else:
            try:
                self._delete_backup_schedule_for_repair(schedule_name, schedule_uid)
            except PreconditionConflict as e:
                # The UID precondition refused the DELETE: nothing was deleted, nothing to restore.
                raise SwitchoverError(_replaced_before_delete(schedule_name, schedule_uid, None)) from e
            except Exception as e:
                self._restore_after_failed_repair(body, schedule_uid, e)

        # Every failure after the DELETE goes through the one guarded recovery path.
        try:
            if current_schedule:
                self._wait_for_backup_schedule_deletion(schedule_name, schedule_uid)
            new_uid = self._create_backup_schedule_proven(body, schedule_uid)
        except Exception as e:
            self._restore_after_failed_repair(body, schedule_uid, e)
        logger.info("Recreated BackupSchedule %s after BackupCollision (uid %s)", schedule_name, new_uid)
        return True

    def _preview_backup_schedule_collision_repair(self, schedules: List[Dict[str, Any]]) -> None:
        """Dry-run: report the planned repair from the fresh read, as the collection's preview does."""
        if not schedules:
            logger.info("[DRY-RUN] No BackupSchedule to check for BackupCollision")
            return
        schedule = schedules[0]
        schedule_name = schedule.get("metadata", {}).get("name", BACKUP_SCHEDULE_DEFAULT_NAME)
        if _schedule_phase(schedule) == BACKUP_COLLISION_PHASE:
            logger.info(
                "[DRY-RUN] Would delete and re-create BackupSchedule %s (it reports BackupCollision)", schedule_name
            )
        else:
            logger.info(
                "[DRY-RUN] No BackupSchedule collision repair planned: %s does not report BackupCollision",
                schedule_name,
            )

    def _delete_backup_schedule_for_repair(self, schedule_name: str, schedule_uid: str) -> None:
        """DELETE preconditioned on the classified UID; PreconditionConflict means nothing was deleted."""
        try:
            self.secondary.delete_custom_resource_preconditioned(
                CLUSTER_BACKUP_API_GROUP,
                CLUSTER_BACKUP_API_VERSION,
                BACKUP_SCHEDULE_PLURAL,
                schedule_name,
                uid=schedule_uid,
                namespace=BACKUP_NAMESPACE,
                timeout_seconds=DELETE_REQUEST_TIMEOUT,
            )
            logger.info("Deleted BackupSchedule %s in BackupCollision (uid %s)", schedule_name, schedule_uid)
        except TargetDisappeared:
            # Already gone; the deletion wait proves the absence before anything is created.
            logger.info("BackupSchedule %s already deleted", schedule_name)

    def _read_backup_schedule_strict(self, schedule_name: str) -> Optional[Dict[str, Any]]:
        """The object at the name from one fresh strict GET; None only for a proven absence."""
        outcome = self.secondary.get_custom_resource_strict(
            group=CLUSTER_BACKUP_API_GROUP,
            version=CLUSTER_BACKUP_API_VERSION,
            plural=BACKUP_SCHEDULE_PLURAL,
            name=schedule_name,
            namespace=BACKUP_NAMESPACE,
        )
        if outcome.status is StrictReadStatus.OBJECT_ABSENT:
            return None
        if not outcome.is_success or not isinstance(outcome.resource, dict):
            raise SwitchoverError(
                f"BackupSchedule {schedule_name} could not be read ({outcome.status.value}: {outcome.reason}); "
                "nothing was written"
            )
        return outcome.resource

    def _create_backup_schedule_proven(self, body: Dict[str, Any], deleted_uid: Optional[str]) -> str:
        """Create-only write of ``body``, proven by a fresh strict read; returns the new UID.

        A schedule already at the name is never overwritten, and the create is one guarded POST
        whose 409 is a conflict, never reconciled or adopted. Success is decided only by the
        read-back: a UID other than the deleted one, no deletionTimestamp, not in BackupCollision,
        and every saved spec field unchanged.
        """
        schedule_name = body["metadata"]["name"]
        present = self._read_backup_schedule_strict(schedule_name)
        if present is not None:
            raise SwitchoverError(
                f"BackupSchedule {schedule_name} is still at the name ({_describe_schedule(present, deleted_uid)}); "
                "it was not overwritten"
            )
        # One POST, never retried and never reconciled: a 409 is a conflict, not an update or an
        # adoption (KubeClient.create_custom_resource would accept a matching object on a 409).
        created_result = self.secondary.create_custom_resource_guarded(
            copy.deepcopy(body), plural=BACKUP_SCHEDULE_PLURAL, namespace=BACKUP_NAMESPACE
        )
        self._cached_schedules = None
        if not created_result.get("accepted"):
            if created_result.get("conflict"):
                raise SwitchoverError(
                    f"The create of {schedule_name} was refused: the name is already taken. It is never adopted."
                )
            raise SwitchoverError(f"The create of {schedule_name} did not complete verifiably; it is not accepted.")
        created = self._read_backup_schedule_strict(schedule_name)
        metadata = (created or {}).get("metadata") or {}
        uid = metadata.get("uid")
        live_spec = (created or {}).get("spec")
        spec_matches = isinstance(live_spec, dict) and all(
            live_spec.get(key) == value for key, value in body["spec"].items()
        )
        if (
            created is None
            or not isinstance(uid, str)
            or not uid
            or uid == deleted_uid
            or metadata.get("deletionTimestamp")
            or _schedule_phase(created) == BACKUP_COLLISION_PHASE
            or not spec_matches
        ):
            facts = _describe_schedule(created, deleted_uid)
            if created is not None and not spec_matches:
                facts += ", spec differs"
            raise SwitchoverError(f"BackupSchedule {schedule_name} is not proven re-created ({facts})")
        return uid

    def _restore_after_failed_repair(
        self, body: Dict[str, Any], deleted_uid: Optional[str], failure: Exception
    ) -> NoReturn:
        """The one recovery path after the first repair mutation; always raises.

        Mirrors the collection's rescue around the delete/wait/re-create block. The journaled
        Restore locator is proved absent again first (R4-04), so a failed proof skips the
        restoration. The restoration is the same create-only, read-back-proven write as the
        re-create: it never overwrites a schedule at the name and claims success only for a
        live object with a new UID.
        """
        schedule_name = body["metadata"]["name"]
        failed = f"BackupSchedule collision repair of {schedule_name} failed: {_describe_repair_failure(failure)}."
        try:
            self._require_journaled_locator_absent(self._cleanup_journal)
        except Exception as proof_error:
            raise SwitchoverError(
                f"{failed} The restoration was not attempted because the journaled Restore locator was not "
                f"proved absent: {proof_error}. {_stranded_schedule_guidance(body)}"
            ) from failure
        try:
            restored_uid = self._create_backup_schedule_proven(body, deleted_uid)
        except Exception as restore_error:
            raise SwitchoverError(
                f"{failed} Restoring the saved BackupSchedule body also failed: "
                f"{_describe_repair_failure(restore_error)}. {_stranded_schedule_guidance(body)}"
            ) from failure
        raise SwitchoverError(
            f"{failed} The saved BackupSchedule body was restored (uid {restored_uid}); rerun finalization after "
            "resolving the failure."
        ) from failure

    def _wait_for_backup_schedule_deletion(
        self,
        schedule_name: str,
        schedule_uid: Optional[str],
        timeout: int = BACKUP_SCHEDULE_DELETE_TIMEOUT,
        interval: int = BACKUP_SCHEDULE_DELETE_INTERVAL,
    ) -> None:
        """Wait until a deleted BackupSchedule is absent before recreating it."""

        def _poll_schedule_absence() -> WaitConditionResult:
            schedule = self.secondary.get_custom_resource(
                group=CLUSTER_BACKUP_API_GROUP,
                version=CLUSTER_BACKUP_API_VERSION,
                plural=BACKUP_SCHEDULE_PLURAL,
                name=schedule_name,
                namespace=BACKUP_NAMESPACE,
            )
            if not schedule:
                return WaitConditionResult.complete("absent")

            current_uid = schedule.get("metadata", {}).get("uid")
            if schedule_uid and current_uid and current_uid != schedule_uid:
                raise SwitchoverError(
                    "BackupSchedule %s reappeared with a different uid (%s, previous=%s) after deletion. "
                    "Manual verification is required before retrying collision repair."
                    % (schedule_name, current_uid, schedule_uid)
                )
            return WaitConditionResult.pending("still present (uid=%s)" % (current_uid or "unknown"))

        deleted = wait_for_condition(
            f"BackupSchedule {schedule_name} deletion",
            _poll_schedule_absence,
            timeout=timeout,
            interval=interval,
            logger=logger,
        )
        if deleted:
            return

        self._cached_schedules = None
        schedule_after_delete = self.secondary.get_custom_resource(
            group=CLUSTER_BACKUP_API_GROUP,
            version=CLUSTER_BACKUP_API_VERSION,
            plural=BACKUP_SCHEDULE_PLURAL,
            name=schedule_name,
            namespace=BACKUP_NAMESPACE,
        )
        if not schedule_after_delete:
            logger.info("BackupSchedule %s deleted after final re-check", schedule_name)
            return

        after_uid = (schedule_after_delete or {}).get("metadata", {}).get("uid")
        raise SwitchoverError(
            "BackupSchedule %s still present (uid=%s) after deletion attempt. "
            "Deletion has not completed; manual verification is required before retrying collision repair."
            % (schedule_name, after_uid or "unknown")
        )

    def _verify_old_hub_state(self):
        """Run regression checks on the old (primary) hub."""
        if not self.primary:
            return

        logger.info("Running regression checks on old primary hub...")

        clusters = self.primary.list_custom_resources(
            group=MANAGED_CLUSTER_API_GROUP,
            version=MANAGED_CLUSTER_API_VERSION,
            plural=MANAGED_CLUSTER_PLURAL,
        )

        still_available = []
        for cluster in clusters:
            name = cluster.get("metadata", {}).get("name")
            if name == LOCAL_CLUSTER_NAME:
                continue

            conditions = cluster.get("status", {}).get("conditions", [])
            available = any(
                c.get("type") == "ManagedClusterConditionAvailable" and c.get("status") == "True" for c in conditions
            )
            if available:
                still_available.append(name or "unknown")

        if still_available:
            logger.warning(
                "Old hub still reports the following ManagedClusters as Available: %s",
                ", ".join(still_available),
            )
        else:
            logger.info("All ManagedClusters show as disconnected from old hub")

        schedules = self.primary.list_custom_resources(
            group=CLUSTER_BACKUP_API_GROUP,
            version=CLUSTER_BACKUP_API_VERSION,
            plural=BACKUP_SCHEDULE_PLURAL,
            namespace=BACKUP_NAMESPACE,
        )
        if schedules:
            paused = schedules[0].get("spec", {}).get("paused", False)
            if paused:
                logger.info("Old hub BackupSchedule remains paused as expected")
            else:
                logger.warning("Old hub BackupSchedule is not paused")

    def _run_reset_auto_import_strategy_step(self) -> None:
        """Execute the explicit reset_auto_import_strategy step when applicable."""
        if not is_acm_version_ge(self.acm_version, "2.14.0"):
            return

        step_name = "reset_auto_import_strategy"
        if self.state.is_step_completed(step_name):
            logger.info("Step already completed: %s", step_name)
            return

        if self._ensure_auto_import_default() and not self.dry_run:
            self.state.mark_step_completed(step_name)

    @dry_run_skip(message="Would reset autoImportStrategy to default ImportOnly", return_value=True)
    def _ensure_auto_import_default(self) -> bool:
        """Reset autoImportStrategy to default ImportOnly when applicable."""
        if not is_acm_version_ge(self.acm_version, "2.14.0"):
            return True

        auto_import_strategy_set = self.run_record.auto_import_override_pending()
        try:
            cm = self.secondary.get_configmap(MCE_NAMESPACE, IMPORT_CONTROLLER_CONFIG_CM)
        except ApiException as e:
            if auto_import_strategy_set:
                raise SwitchoverError(
                    "Failed to verify autoImportStrategy before restoring default by checking "
                    f"{MCE_NAMESPACE}/{IMPORT_CONTROLLER_CONFIG_CM}: {e.status} {e.reason}"
                ) from e
            logger.warning("Unable to verify auto-import strategy: %s", e)
            return True

        if not cm:
            if auto_import_strategy_set:
                # ConfigMap is gone — reset is complete; clear flag so retries skip re-entering
                self.run_record.clear_auto_import_override()
            return True

        strategy = (cm.get("data") or {}).get(AUTO_IMPORT_STRATEGY_KEY, "default")
        if strategy != AUTO_IMPORT_STRATEGY_SYNC:
            if auto_import_strategy_set:
                # Strategy already at non-sync value — reset is complete; clear flag
                self.run_record.clear_auto_import_override()
            return True

        if auto_import_strategy_set:
            logger.info(
                "Removing %s/%s to restore default autoImportStrategy (%s)",
                MCE_NAMESPACE,
                IMPORT_CONTROLLER_CONFIG_CM,
                AUTO_IMPORT_STRATEGY_DEFAULT,
            )
            try:
                self.secondary.delete_configmap(MCE_NAMESPACE, IMPORT_CONTROLLER_CONFIG_CM)
            except ApiException as e:
                if getattr(e, "status", None) == 404:
                    logger.debug(
                        "ConfigMap %s/%s already absent",
                        MCE_NAMESPACE,
                        IMPORT_CONTROLLER_CONFIG_CM,
                    )
                else:
                    raise SwitchoverError(
                        "Failed to reset autoImportStrategy to default by deleting "
                        f"{MCE_NAMESPACE}/{IMPORT_CONTROLLER_CONFIG_CM}: {e.status} {e.reason}"
                    ) from e
            self.run_record.clear_auto_import_override()
            return True

        logger.warning(
            "autoImportStrategy is %s; remove %s/%s to reset to default (%s)",
            AUTO_IMPORT_STRATEGY_SYNC,
            MCE_NAMESPACE,
            IMPORT_CONTROLLER_CONFIG_CM,
            AUTO_IMPORT_STRATEGY_DEFAULT,
        )
        return False
