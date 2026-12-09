"""Backup and restore validation checks."""

import logging
import re
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from lib.constants import (
    ACM_BACKUP_SCHEDULE_TYPE_LABEL,
    BACKUP_NAMESPACE,
    BACKUP_POLL_INTERVAL,
    BACKUP_SCHEDULE_DEFAULT_NAME,
    BACKUP_SCHEDULE_PLURAL,
    BACKUP_VERIFY_TIMEOUT,
    CLUSTER_BACKUP_API_GROUP,
    CLUSTER_BACKUP_API_VERSION,
    LOCAL_CLUSTER_NAME,
    MANAGED_CLUSTER_API_GROUP,
    MANAGED_CLUSTER_API_VERSION,
    MANAGED_CLUSTER_PLURAL,
    RESTORE_PASSIVE_SYNC_NAME,
    SPEC_SYNC_RESTORE_WITH_NEW_BACKUPS,
    SPEC_USE_MANAGED_SERVICE_ACCOUNT,
    VELERO_BACKUP_IN_FLIGHT_PHASES,
)
from lib.gitops_detector import safe_record_gitops_markers
from lib.kube_client import KubeClient
from lib.migration_child_evidence import check_activation_backups
from lib.migration_evidence import ACM_MINOR_CONTRACTS, MigrationEvidenceError
from lib.strict_read import StrictReadOutcome
from lib.utils import parse_acm_version
from lib.validation import InputValidator, ValidationError

from ..restore_discovery import find_passive_sync_restore, restore_messages_are_benign_already_available
from .base_validator import BaseValidator

logger = logging.getLogger("acm_switchover")


def _as_mapping(value: Any) -> Dict[str, Any]:
    """Return mapping values as-is and normalize malformed nested fields."""
    return value if isinstance(value, dict) else {}


def _labels_from(resource: Dict[str, Any]) -> Dict[str, Any]:
    """Return metadata.labels from a Kubernetes resource, or an empty mapping."""
    return _as_mapping(_as_mapping(resource.get("metadata")).get("labels"))


def _format_condition_details(conditions: Optional[List[dict]]) -> str:
    """Format condition details for human-readable output."""
    if not conditions:
        return ""

    details = []
    for condition in conditions:
        cond_type = condition.get("type", "unknown")
        status = condition.get("status", "unknown")
        reason = condition.get("reason") or "n/a"
        message = condition.get("message") or "n/a"
        details.append(f"{cond_type}={status} reason={reason} message={message}")

    return "; ".join(details)


def _describe_bsl_issue(bsl: dict) -> str:
    """Build a descriptive message for a problematic BackupStorageLocation."""
    name = bsl.get("metadata", {}).get("name", "unknown")
    phase = bsl.get("status", {}).get("phase", "unknown")
    conditions = bsl.get("status", {}).get("conditions") or []
    condition_summary = _format_condition_details(conditions)

    message = f"{name} phase={phase}"
    if condition_summary:
        message += f" conditions={condition_summary}"
    return message


def _collect_bsl_unavailable_details(kube_client: KubeClient) -> str:
    """Return a descriptive string for unavailable BSLs or missing BSLs."""
    try:
        bsls = kube_client.list_custom_resources(
            group="velero.io",
            version="v1",
            plural="backupstoragelocations",
            namespace=BACKUP_NAMESPACE,
        )
    except Exception:
        logger.debug("Unable to inspect BackupStorageLocations.")
        return ""

    if not bsls:
        return "no BackupStorageLocation found"

    unavailable = []
    for bsl in bsls:
        phase = bsl.get("status", {}).get("phase", "unknown")
        if phase != "Available":
            unavailable.append(_describe_bsl_issue(bsl))

    return "; ".join(unavailable)


class BackupValidator(BaseValidator):
    """Ensures backups exist and no job is stuck."""

    def _wait_for_backups_complete(self, primary: KubeClient, in_progress: List[str]) -> List[str]:
        """Wait for in-progress backups to complete within a timeout.

        Args:
            primary: Primary hub KubeClient instance
            in_progress: List of backup names currently in progress

        Returns:
            List of backup names still in progress after waiting
        """
        if not in_progress:
            return []

        logger.info("Backup work is still in progress; waiting for completion.")

        start_time = time.time()
        remaining = in_progress

        while remaining and (time.time() - start_time) < BACKUP_VERIFY_TIMEOUT:
            time.sleep(BACKUP_POLL_INTERVAL)
            try:
                backups = primary.list_custom_resources(
                    group="velero.io",
                    version="v1",
                    plural="backups",
                    namespace=BACKUP_NAMESPACE,
                )
            except Exception:
                logger.debug("Unable to inspect backups while waiting.")
                return remaining

            remaining = [
                b.get("metadata", {}).get("name")
                for b in backups
                if b.get("status", {}).get("phase") in VELERO_BACKUP_IN_FLIGHT_PHASES
            ]

        return remaining

    def _get_backup_age_info(self, completion_timestamp: Optional[str]) -> str:
        """
        Calculate backup age and return human-readable info with freshness indicator.

        Args:
            completion_timestamp: ISO 8601 timestamp string from backup.status.completionTimestamp

        Returns:
            Human-readable age string with freshness indicator, or empty string if timestamp unavailable
        """
        if not completion_timestamp:
            return ""

        try:
            # Parse ISO 8601 timestamp (Kubernetes format: 2025-12-03T10:15:30Z)
            completion_dt = datetime.fromisoformat(completion_timestamp.replace("Z", "+00:00"))
            now_dt = datetime.now(timezone.utc)

            # Calculate age
            age_seconds = int((now_dt - completion_dt).total_seconds())

            # Format human-readable age
            if age_seconds < 60:
                age_display = f"{age_seconds}s"
            elif age_seconds < 3600:
                age_minutes = age_seconds // 60
                age_display = f"{age_minutes}m"
            elif age_seconds < 86400:
                age_hours = age_seconds // 3600
                age_minutes = (age_seconds % 3600) // 60
                age_display = f"{age_hours}h{age_minutes}m"
            else:
                age_days = age_seconds // 86400
                age_hours = (age_seconds % 86400) // 3600
                age_display = f"{age_days}d{age_hours}h"

            # Determine freshness indicator
            if age_seconds < 3600:  # < 1 hour
                freshness = "FRESH"
            elif age_seconds < 86400:  # < 24 hours
                freshness = "acceptable"
            else:  # >= 24 hours
                freshness = "consider running a fresh backup"

            return f"age: {age_display}, {freshness}"
        except (ValueError, AttributeError):
            logger.debug("Unable to parse a backup timestamp.")
            return ""

    def check_activation_eligibility(self, secondary: KubeClient, version: str, kind: str) -> None:
        """Predict the fresh activation's Backup choices from the destination inventory."""
        parsed = parse_acm_version(version)
        contract = ACM_MINOR_CONTRACTS.get(f"{parsed[0]}.{parsed[1]}") if parsed else None
        if contract is None:
            # VersionValidator already reports an unsupported destination controller.
            return
        check = "Activation backup eligibility"
        outcome = secondary.list_custom_resources_strict(
            group="velero.io", version="v1", plural="backups", namespace=BACKUP_NAMESPACE
        )
        if not isinstance(outcome, StrictReadOutcome) or not outcome.is_success:
            detail = outcome.status.value if isinstance(outcome, StrictReadOutcome) else "error"
            self.add_result(check, False, f"Secondary hub Velero Backup inventory read failed ({detail})")
            return
        decision = check_activation_backups(kind, contract, outcome.items, BACKUP_NAMESPACE)
        self.add_result(check, decision["eligible"], decision["message"])

    def run(self, primary: KubeClient) -> None:  # noqa: C901
        """Run validation with primary client.

        Args:
            primary: Primary hub KubeClient instance
        """
        try:
            backups = primary.list_custom_resources(
                group="velero.io",
                version="v1",
                plural="backups",
                namespace=BACKUP_NAMESPACE,
            )

            if not backups:
                self.add_result(
                    "Backup status",
                    False,
                    "no backups found",
                    critical=True,
                )
                return

            backups.sort(
                key=lambda b: b.get("metadata", {}).get("creationTimestamp", ""),
                reverse=True,
            )

            latest_backup = backups[0]
            backup_name = latest_backup.get("metadata", {}).get("name", "unknown")
            phase = latest_backup.get("status", {}).get("phase", "unknown")

            in_progress = [
                b.get("metadata", {}).get("name")
                for b in backups
                if b.get("status", {}).get("phase") in VELERO_BACKUP_IN_FLIGHT_PHASES
            ]

            if in_progress:
                remaining = self._wait_for_backups_complete(primary, in_progress)
                if remaining:
                    self.add_result(
                        "Backup status",
                        False,
                        f"backup(s) in progress after waiting {BACKUP_VERIFY_TIMEOUT}s: {', '.join(remaining)}",
                        critical=True,
                    )
                    return

                # Refresh backup list after waiting to ensure we inspect the latest completion state
                backups = primary.list_custom_resources(
                    group="velero.io",
                    version="v1",
                    plural="backups",
                    namespace=BACKUP_NAMESPACE,
                )

                if not backups:
                    self.add_result(
                        "Backup status",
                        False,
                        "no backups found after waiting for in-progress backups to complete (backups may have been deleted)",
                        critical=True,
                    )
                    return

                backups.sort(
                    key=lambda b: b.get("metadata", {}).get("creationTimestamp", ""),
                    reverse=True,
                )

                latest_backup = backups[0]
                backup_name = latest_backup.get("metadata", {}).get("name", "unknown")
                phase = latest_backup.get("status", {}).get("phase", "unknown")

            if phase == "Completed":
                # Get backup completion timestamp to calculate age
                completion_ts = latest_backup.get("status", {}).get("completionTimestamp")
                age_info = self._get_backup_age_info(completion_ts)

                message = f"latest backup {backup_name} completed successfully"
                if age_info:
                    message += f" ({age_info})"

                self.add_result(
                    "Backup status",
                    True,
                    message,
                    critical=True,
                )
            else:
                self.add_result(
                    "Backup status",
                    False,
                    f"latest backup {backup_name} in unexpected state: {phase}",
                    critical=True,
                )
        except Exception as exc:
            self.add_result(
                "Backup status",
                False,
                f"error checking backups: {exc}",
                critical=True,
            )


class BackupScheduleValidator(BaseValidator):
    """Validates BackupSchedule has useManagedServiceAccount enabled for passive sync.

    The useManagedServiceAccount setting is critical for passive sync switchover.
    When enabled, the hub creates a ManagedServiceAccount for each managed cluster,
    allowing klusterlet agents to automatically reconnect to the new hub after
    the restore activates managed clusters.

    Without this setting, managed clusters would require manual re-import after
    switchover because the klusterlet bootstrap-hub-kubeconfig still points to
    the old hub.
    """

    def run(self, primary: KubeClient) -> None:  # noqa: C901
        """Check that BackupSchedule has useManagedServiceAccount enabled.

        Args:
            primary: KubeClient for the primary hub
        """
        try:
            # Try to find a BackupSchedule resource
            backup_schedules = primary.list_custom_resources(
                group=CLUSTER_BACKUP_API_GROUP,
                version=CLUSTER_BACKUP_API_VERSION,
                plural=BACKUP_SCHEDULE_PLURAL,
                namespace=BACKUP_NAMESPACE,
            )

            if not backup_schedules:
                self.add_result(
                    "BackupSchedule configuration",
                    False,
                    "no BackupSchedule found - required for passive sync",
                    critical=True,
                )
                return

            if len(backup_schedules) > 1:
                names = sorted(
                    ((schedule.get("metadata") or {}).get("name") or "<unnamed>") for schedule in backup_schedules
                )
                self.add_result(
                    "BackupSchedule configuration",
                    False,
                    f"multiple BackupSchedule resources found ({', '.join(names)}). "
                    "Refusing to choose one automatically; ensure only one BackupSchedule exists "
                    f"in {BACKUP_NAMESPACE}.",
                    critical=True,
                )
                return

            # Exactly one BackupSchedule exists
            schedule = backup_schedules[0]
            metadata = schedule.get("metadata", {})
            schedule_name = metadata.get("name", BACKUP_SCHEDULE_DEFAULT_NAME)
            spec = schedule.get("spec", {})
            use_msa = spec.get(SPEC_USE_MANAGED_SERVICE_ACCOUNT, False)

            # Record GitOps markers if present (non-critical)
            safe_record_gitops_markers(
                logger=logger,
                context="primary",
                namespace=BACKUP_NAMESPACE,
                kind="BackupSchedule",
                name=schedule_name,
                metadata=metadata,
            )

            if use_msa:
                self.add_result(
                    "BackupSchedule configuration",
                    True,
                    f"{schedule_name}: useManagedServiceAccount=true (managed clusters will auto-reconnect)",
                    critical=True,
                )
            else:
                self.add_result(
                    "BackupSchedule configuration",
                    False,
                    f"{schedule_name}: useManagedServiceAccount is not enabled. "
                    "Managed clusters will NOT auto-reconnect to new hub after switchover. "
                    "Set spec.useManagedServiceAccount=true in BackupSchedule.",
                    critical=True,
                )

        except Exception as exc:
            self.add_result(
                "BackupSchedule configuration",
                False,
                f"error checking BackupSchedule: {exc}",
                critical=True,
            )


class BackupStorageLocationValidator(BaseValidator):
    """Validates BackupStorageLocation availability on each hub.

    A BackupStorageLocation must be Available, otherwise backups cannot be restored.
    """

    def run(self, kube_client: KubeClient, hub_label: str) -> None:
        """Check BackupStorageLocation availability for a hub.

        Args:
            kube_client: KubeClient instance for the hub
            hub_label: Label for the hub (primary/secondary)
        """
        try:
            InputValidator.validate_kubernetes_namespace(BACKUP_NAMESPACE)

            bsls = kube_client.list_custom_resources(
                group="velero.io",
                version="v1",
                plural="backupstoragelocations",
                namespace=BACKUP_NAMESPACE,
            )

            if not bsls:
                self.add_result(
                    f"BackupStorageLocation ({hub_label})",
                    False,
                    "no BackupStorageLocation found - restores cannot proceed",
                    critical=True,
                )
                return

            unavailable = []
            for bsl in bsls:
                phase = bsl.get("status", {}).get("phase", "unknown")
                if phase != "Available":
                    unavailable.append(_describe_bsl_issue(bsl))

            if unavailable:
                details = "; ".join(unavailable)
                self.add_result(
                    f"BackupStorageLocation ({hub_label})",
                    False,
                    f"unavailable BSL(s) block restore: {details}. "
                    "BackupStorageLocation must be Available to restore backups.",
                    critical=True,
                )
            else:
                self.add_result(
                    f"BackupStorageLocation ({hub_label})",
                    True,
                    f"all {len(bsls)} BackupStorageLocation(s) are Available",
                    critical=True,
                )

        except ValidationError as exc:
            self.add_result(
                f"BackupStorageLocation ({hub_label})",
                False,
                f"invalid backup namespace: {exc}",
                critical=True,
            )
        except Exception as exc:
            self.add_result(
                f"BackupStorageLocation ({hub_label})",
                False,
                f"error checking BackupStorageLocation: {exc}",
                critical=True,
            )


class PassiveSyncValidator(BaseValidator):
    """Checks the passive synchronization restore object."""

    def run(self, secondary: KubeClient) -> None:
        """Run validation with secondary client.

        Args:
            secondary: Secondary hub KubeClient instance
        """
        try:
            # Validate namespace and resource name before using them
            InputValidator.validate_kubernetes_namespace(BACKUP_NAMESPACE)
            InputValidator.validate_kubernetes_name(RESTORE_PASSIVE_SYNC_NAME, "restore")

            context = secondary.context or "default"

            restore = find_passive_sync_restore(secondary, namespace=BACKUP_NAMESPACE)

            if not restore:
                self.add_result(
                    "Passive sync restore",
                    False,
                    "No passive sync restore found on secondary hub (required for passive method). "
                    f"Expected a sync-enabled passive Restore with spec.{SPEC_SYNC_RESTORE_WITH_NEW_BACKUPS}=true. "
                    f"Debug: oc --context={context} -n {BACKUP_NAMESPACE} get restore.{CLUSTER_BACKUP_API_GROUP} -o wide",
                    critical=True,
                )
                return

            metadata = restore.get("metadata", {})
            restore_name = metadata.get("name", "") or RESTORE_PASSIVE_SYNC_NAME

            # Record GitOps markers if present (non-critical)
            safe_record_gitops_markers(
                logger=logger,
                context="secondary",
                namespace=BACKUP_NAMESPACE,
                kind="Restore",
                name=restore_name,
                metadata=metadata,
            )

            status = restore.get("status", {})
            phase = status.get("phase", "unknown")
            message = status.get("lastMessage", "")

            # "Enabled" = continuous sync running
            # "Finished"/"Completed" = initial sync completed successfully (valid for switchover)
            # "Running" = actively syncing a new backup (transient, valid for passive-sync)
            if phase in ("Enabled", "Finished", "Completed", "Running"):
                self.add_result(
                    "Passive sync restore",
                    True,
                    f"{restore_name} ready ({phase}): {message}",
                    critical=True,
                )
            elif phase == "FinishedWithErrors":
                messages = status.get("messages", [])
                if restore_messages_are_benign_already_available(messages):
                    self.add_result(
                        "Passive sync restore",
                        True,
                        f"{restore_name} ({phase}): clusters already available"
                        " (expected for consecutive switchovers)",
                        critical=True,
                    )
                else:
                    self._report_restore_failure(restore_name, phase, message, context, secondary)
            else:
                self._report_restore_failure(restore_name, phase, message, context, secondary)
        except Exception as exc:
            self.add_result(
                "Passive sync restore",
                False,
                f"error checking passive sync: {exc}",
                critical=True,
            )

    def _report_restore_failure(
        self,
        restore_name: str,
        phase: str,
        message: str,
        context: str,
        secondary: KubeClient,
    ) -> None:
        """Build an enriched error message for a failed restore and add it as a critical result."""
        velero_details = ""
        bsl_details = ""
        bsl_unavailable = _collect_bsl_unavailable_details(secondary)
        if bsl_unavailable:
            bsl_details = (
                " BackupStorageLocation issue(s): " f"{bsl_unavailable}. Restore cannot proceed until BSL is Available."
            )

        velero_match = re.search(r"Velero restore\s+(\S+)", message)
        if velero_match:
            velero_restore_name = velero_match.group(1)
            try:
                velero_restore = secondary.get_custom_resource(
                    group="velero.io",
                    version="v1",
                    plural="restores",
                    name=velero_restore_name,
                    namespace=BACKUP_NAMESPACE,
                )
                if velero_restore:
                    velero_status = velero_restore.get("status", {})
                    velero_phase = velero_status.get("phase", "unknown")
                    validation_errors = velero_status.get("validationErrors") or []
                    if validation_errors:
                        joined = "; ".join(str(e) for e in validation_errors)
                        velero_details = (
                            f" Velero restore {velero_restore_name} phase={velero_phase} validationErrors={joined}."
                        )
                    else:
                        velero_details = f" Velero restore {velero_restore_name} phase={velero_phase}."
            except Exception:
                logger.debug("Unable to inspect the related Velero restore.")

        error_message = f"{restore_name} in unexpected state: {phase} - {message}"
        if velero_details:
            error_message += f" {velero_details.strip()}"
        if bsl_details:
            error_message += f"{bsl_details}"
        error_message += " Wait for the Restore to reach Enabled, Finished, Completed, or Running before activation."
        error_message += (
            " (check ACM restore + Velero restore for details). "
            f"Debug: oc --context={context} -n {BACKUP_NAMESPACE} get "
            f"restore.{CLUSTER_BACKUP_API_GROUP} {restore_name} -o yaml; "
            f"oc --context={context} -n {BACKUP_NAMESPACE} get restore.velero.io -o wide"
        )

        self.add_result(
            "Passive sync restore",
            False,
            error_message,
            critical=True,
        )


class ManagedClusterBackupValidator(BaseValidator):
    """Validates that all joined ManagedClusters are included in the latest backup."""

    def record_inventory_error(self, error: MigrationEvidenceError) -> None:
        """Report both backup checks as unproven when their required inventory is unusable."""
        message = (
            f"Cannot validate managed-clusters backup coverage ({error}). "
            "Restore a complete, readable ManagedCluster inventory on the primary hub and re-run preflight."
        )
        for check in ("ManagedClusters in backup", "Clusters imported after backup"):
            self.add_result(check, False, message, critical=True)

    def run(self, primary: KubeClient, managed_clusters: List[Dict[str, Any]]) -> None:  # noqa: C901
        """Check backup coverage using the complete inventory validated by preflight."""
        try:
            joined_clusters = []
            for mc in managed_clusters:
                metadata = mc["metadata"]
                mc_name = metadata["name"]
                if mc_name == LOCAL_CLUSTER_NAME:
                    continue

                # Check if cluster is joined (has Joined condition = True)
                status = mc.get("status", {})
                conditions = status.get("conditions", []) if isinstance(status, dict) else None
                created = metadata.get("creationTimestamp")
                if created is not None and not isinstance(created, str):
                    raise MigrationEvidenceError(
                        "malformed_inventory", f"ManagedCluster {mc_name} has a malformed creation timestamp"
                    )
                if not isinstance(conditions, list) or not all(
                    isinstance(condition, dict)
                    and isinstance(condition.get("type"), str)
                    and condition["type"].strip()
                    and condition.get("status") in ("True", "False", "Unknown")
                    for condition in conditions
                ):
                    raise MigrationEvidenceError(
                        "malformed_inventory", f"ManagedCluster {mc_name} has malformed status or conditions"
                    )
                is_joined = any(c["type"] == "ManagedClusterJoined" and c["status"] == "True" for c in conditions)
                if is_joined:
                    joined_clusters.append(mc_name)

            if not joined_clusters:
                self.add_result(
                    "ManagedClusters in backup",
                    True,
                    "no joined ManagedClusters found (only local-cluster)",
                    critical=False,
                )
                return

            # Find the latest managed-clusters backup
            try:
                # Validate namespace before using it
                InputValidator.validate_kubernetes_namespace(BACKUP_NAMESPACE)
            except ValidationError:
                self.add_result(
                    "ManagedClusters in backup",
                    False,
                    f"invalid backup namespace: {BACKUP_NAMESPACE}",
                    critical=True,
                )
                return

            backups = primary.list_custom_resources(
                group="velero.io",
                version="v1",
                plural="backups",
                namespace=BACKUP_NAMESPACE,
            )

            # Filter for managed-clusters backups using ACM backup schedule type label
            mc_backups = [
                b for b in backups if _labels_from(b).get(ACM_BACKUP_SCHEDULE_TYPE_LABEL) == "managedClusters"
            ]

            if not mc_backups:
                self.add_result(
                    "ManagedClusters in backup",
                    False,
                    "no managed-clusters backups found",
                    critical=True,
                )
                return

            # Sort by creation timestamp and get the latest
            mc_backups.sort(
                key=lambda b: b.get("metadata", {}).get("creationTimestamp", ""),
                reverse=True,
            )
            latest_backup = mc_backups[0]

            # Check backup status
            phase = latest_backup.get("status", {}).get("phase", "unknown")
            if phase != "Completed":
                backup_name = latest_backup.get("metadata", {}).get("name", "unknown")
                self.add_result(
                    "ManagedClusters in backup",
                    False,
                    f"latest managed-clusters backup {backup_name} not completed: {phase}",
                    critical=True,
                )
                return

            # Get backup completion timestamp for comparison
            backup_completion_time = latest_backup.get("status", {}).get("completionTimestamp", "")
            clusters_after_backup = []

            backup_time = None
            if backup_completion_time:
                try:
                    # Parse backup completion time (ISO 8601 format)
                    backup_time = datetime.fromisoformat(backup_completion_time.replace("Z", "+00:00"))
                except (ValueError, TypeError):
                    logger.warning("Could not compare managed cluster timestamps.")

            if backup_time is not None:
                # Check each joined cluster's creation time against backup time. Only timestamp
                # parsing is guarded here: an API failure or a malformed response must reach the
                # critical-failure handler below, never stop the comparison and pass.
                for cluster_name in joined_clusters:
                    cluster_info = primary.get_custom_resource(
                        group=MANAGED_CLUSTER_API_GROUP,
                        version=MANAGED_CLUSTER_API_VERSION,
                        plural=MANAGED_CLUSTER_PLURAL,
                        name=cluster_name,
                    )
                    if not cluster_info:
                        continue
                    cluster_creation = cluster_info.get("metadata", {}).get("creationTimestamp", "")
                    if not cluster_creation:
                        continue
                    try:
                        cluster_time = datetime.fromisoformat(cluster_creation.replace("Z", "+00:00"))
                        newer = cluster_time > backup_time
                    except (ValueError, TypeError):
                        logger.warning("Could not compare the creation timestamp of managed cluster %s.", cluster_name)
                        continue
                    if newer:
                        clusters_after_backup.append(cluster_name)

            # Report failure if clusters were imported after the backup
            if clusters_after_backup:
                self.add_result(
                    "Clusters imported after backup",
                    False,
                    f"clusters imported after latest backup will be lost: {', '.join(clusters_after_backup)}",
                    critical=True,  # Critical failure - these clusters will be lost on switchover
                )
            else:
                # Backup is completed - report success with joined cluster count
                # Note: joined_clusters is guaranteed non-empty (validated earlier in this method)
                self.add_result(
                    "ManagedClusters in backup",
                    True,
                    f"found {len(joined_clusters)} joined cluster(s), latest backup completed successfully",
                    critical=False,
                )

        except MigrationEvidenceError as exc:
            self.record_inventory_error(exc)
        except Exception as exc:
            self.add_result(
                "ManagedClusters in backup",
                False,
                f"error checking ManagedClusters backup: {exc}",
                critical=True,
            )
