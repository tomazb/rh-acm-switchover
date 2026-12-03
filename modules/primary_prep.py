"""
Primary hub preparation module for ACM switchover.
"""

# Runbook: Steps 1-3 (Method 1) / F1-F3 (Method 2)

import logging
from typing import Optional

from kubernetes.client.rest import ApiException

from lib.acm_minor_contract import acm_minor_contract, read_multiclusterhubs
from lib.argocd_register import ArgocdPauseRegister
from lib.constants import (
    BACKUP_NAMESPACE,
    BACKUP_SCHEDULE_PLURAL,
    CLUSTER_BACKUP_API_GROUP,
    CLUSTER_BACKUP_API_VERSION,
    DELETE_REQUEST_TIMEOUT,
    DISABLE_AUTO_IMPORT_ANNOTATION,
    HUB_ROLE_PRIMARY,
    HUB_ROLE_SECONDARY,
    LOCAL_CLUSTER_NAME,
    OBSERVABILITY_NAMESPACE,
    OBSERVABILITY_TERMINATE_INTERVAL,
    OBSERVABILITY_TERMINATE_TIMEOUT,
    STEP_PAUSE_ARGOCD_APPS,
    THANOS_COMPACTOR_LABEL_SELECTOR,
    THANOS_COMPACTOR_STATEFULSET,
)
from lib.exceptions import SwitchoverError
from lib.kube_client import KubeClient
from lib.run_record import RunRecord
from lib.utils import Phase, StateManager
from lib.waiter import WaitConditionResult, wait_for_condition

from .backup_schedule import acm_supports_backup_schedule_pause, fail_on_multiple_backup_schedules

logger = logging.getLogger("acm_switchover")


class PrimaryPreparation:
    """Handles preparation steps on primary hub."""

    def __init__(
        self,
        primary_client: KubeClient,
        state_manager: StateManager,
        acm_version: str,
        has_observability: bool,
        dry_run: bool = False,
        argocd_manage: bool = False,
        secondary_client: Optional[KubeClient] = None,
    ):
        self.primary = primary_client
        self.state = state_manager
        self.acm_version = acm_version
        self.has_observability = has_observability
        self.dry_run = dry_run
        self.argocd_manage = argocd_manage
        self.secondary = secondary_client
        self.run_record = RunRecord(self.state)

    def prepare(self) -> bool:
        """
        Execute all primary hub preparation steps.

        Returns:
            True if all steps completed successfully
        """
        logger.info("Starting primary hub preparation...")

        try:
            # #418: decided again at every entry, before any step, whatever preflight or
            # earlier attempts recorded; a resumed run does not rerun preflight.
            self._require_pinned_controller_contract()

            # Optional: Pause Argo CD auto-sync for ACM-touching Applications (both hubs)
            if self.argocd_manage:
                if self.dry_run:
                    if self.state.is_step_completed(STEP_PAUSE_ARGOCD_APPS):
                        logger.info("Argo CD pause already completed, skipping")
                    else:
                        self._pause_argocd_acm_apps()
                else:
                    with self.state.step(STEP_PAUSE_ARGOCD_APPS, logger) as should_run:
                        if should_run:
                            self._pause_argocd_acm_apps()

            # Step 1: Pause BackupSchedule
            with self.state.step("pause_backup_schedule", logger) as should_run:
                if should_run:
                    self._pause_backup_schedule()

            # Step 2: Add disable-auto-import annotations
            with self.state.step("disable_auto_import", logger) as should_run:
                if should_run:
                    self._disable_auto_import()

            # Step 3: Scale down Thanos compactor (if Observability present)
            if self.has_observability:
                with self.state.step("scale_down_thanos", logger) as should_run:
                    if should_run:
                        self._scale_down_thanos_compactor()
                        logger.info(
                            "Optional: pause Observatorium API on the old hub manually if needed (runbook Step 3)."
                        )
            else:
                logger.info("Skipping Thanos compactor scaling (Observability not detected)")

            logger.info("Primary hub preparation completed successfully")
            return True

        except SwitchoverError as e:
            logger.error("Primary hub preparation failed: %s", e)
            self.state.add_error(str(e), Phase.PRIMARY_PREP.value)
            return False
        except Exception as e:
            logger.error("Unexpected error during primary preparation: %s", e)
            self.state.add_error(f"Unexpected: {str(e)}", Phase.PRIMARY_PREP.value)
            return False

    def _require_pinned_controller_contract(self) -> None:
        """Refuse when either hub's live ACM minor has no pinned controller contract (#418).

        Activation refuses the destination hub on the same decision, but only after this
        phase has changed the primary hub. Preflight records it too, yet a run resumed at
        PRIMARY_PREP does not rerun preflight and a hub can be upgraded in between, so the
        decision is taken here from fresh strict reads of both hubs: the secondary is what
        activation will require, the primary is the hub this phase changes, and preflight
        requires the two to be on the same version. A missing client is unreadable, never skipped.
        """
        for hub_role, client in ((HUB_ROLE_PRIMARY, self.primary), (HUB_ROLE_SECONDARY, self.secondary)):
            if client is None:
                decision = acm_minor_contract(None)
            else:
                decision = acm_minor_contract(read_multiclusterhubs(client))
            if not decision["supported"]:
                raise SwitchoverError(
                    f"Primary hub preparation refused before any further change: the {hub_role} hub "
                    f"{decision['message']}. Steps an earlier attempt completed are not undone; "
                    "see the rollback procedure if any were."
                )
            logger.info("%s hub: %s", hub_role.capitalize(), decision["message"])

    def _pause_argocd_acm_apps(self) -> None:
        """Pause auto-sync for ACM-touching Argo CD Applications on primary and optionally secondary hub."""
        hubs = [(self.primary, HUB_ROLE_PRIMARY)] + ([(self.secondary, HUB_ROLE_SECONDARY)] if self.secondary else [])
        register = ArgocdPauseRegister(self.state, dry_run=self.dry_run)
        try:
            summary = register.pause_hubs(hubs)
        except Exception as exc:
            raise SwitchoverError(f"Argo CD pause failed: {exc}") from exc
        if summary.blocked:
            raise SwitchoverError(
                f"Argo CD auto-sync pause blocked for {summary.blocked} Application(s); "
                "pause the owning ApplicationSet first"
            )
        if summary.failed:
            raise SwitchoverError(f"Argo CD auto-sync pause failed for {summary.failed} Application(s)")
        if summary.run_id is not None:
            logger.info(
                "Argo CD: %d Application(s) %s (run_id=%s). "
                "Resume explicitly with --argocd-resume-only after retargeting Git.",
                summary.newly_paused,
                "would be paused" if summary.dry_run else "paused",
                summary.run_id,
            )

    def _pause_backup_schedule(self):
        """Pause BackupSchedule (version-aware)."""
        logger.info("Pausing BackupSchedule...")

        # Get BackupSchedule
        backup_schedules = self.primary.list_custom_resources(
            group=CLUSTER_BACKUP_API_GROUP,
            version=CLUSTER_BACKUP_API_VERSION,
            plural=BACKUP_SCHEDULE_PLURAL,
            namespace=BACKUP_NAMESPACE,
            max_items=2,
        )
        fail_on_multiple_backup_schedules(backup_schedules, "primary hub")

        if not backup_schedules:
            logger.warning("No BackupSchedule found to pause")
            return

        bs = backup_schedules[0]
        bs_name = bs.get("metadata", {}).get("name")

        if not bs_name:
            raise SwitchoverError(
                "BackupSchedule object found but has no name in metadata — cannot pause it. "
                "Inspect the BackupSchedule resource and retry."
            )

        # Check if already paused
        if bs.get("spec", {}).get("paused") is True:
            logger.info("BackupSchedule %s is already paused", bs_name)
            # Still save to state for finalization (in case new hub needs it)
            if not self.run_record.saved_backup_schedule():
                self.run_record.record_saved_backup_schedule(bs)
            return

        # Always save the BackupSchedule to state for finalization
        # This allows the new hub to recreate the schedule if it doesn't have one
        # (common in passive sync scenarios where secondary only had a Restore)
        self.run_record.record_saved_backup_schedule(bs)

        # ACM 2.12+ supports pausing via spec.paused
        if acm_supports_backup_schedule_pause(self.acm_version):
            logger.info("Using spec.paused for ACM %s", self.acm_version)

            patch = {"spec": {"paused": True}}
            self.primary.patch_custom_resource(
                group=CLUSTER_BACKUP_API_GROUP,
                version=CLUSTER_BACKUP_API_VERSION,
                plural=BACKUP_SCHEDULE_PLURAL,
                name=bs_name,
                patch=patch,
                namespace=BACKUP_NAMESPACE,
            )

            logger.info("BackupSchedule %s paused successfully (saved to state)", bs_name)
        else:
            # ACM 2.11: Need to delete BackupSchedule
            logger.info("ACM %s requires deleting BackupSchedule", self.acm_version)

            self.primary.delete_custom_resource(
                group=CLUSTER_BACKUP_API_GROUP,
                version=CLUSTER_BACKUP_API_VERSION,
                plural=BACKUP_SCHEDULE_PLURAL,
                name=bs_name,
                namespace=BACKUP_NAMESPACE,
                timeout_seconds=DELETE_REQUEST_TIMEOUT,
            )

            logger.info("BackupSchedule %s deleted (saved to state)", bs_name)

    def _disable_auto_import(self):
        """Add disable-auto-import annotation to all ManagedClusters."""
        logger.info("Disabling auto-import on ManagedClusters...")

        managed_clusters = self.primary.list_managed_clusters()

        if not managed_clusters:
            logger.warning("No ManagedClusters found")
            return

        count = 0
        for mc in managed_clusters:
            mc_name = mc.get("metadata", {}).get("name")

            # Skip local-cluster
            if mc_name == LOCAL_CLUSTER_NAME:
                logger.debug("Skipping local-cluster")
                continue

            # Check if annotation already exists
            annotations = mc.get("metadata", {}).get("annotations", {})
            if DISABLE_AUTO_IMPORT_ANNOTATION in annotations:
                logger.debug(
                    "ManagedCluster %s already has disable-auto-import annotation",
                    mc_name,
                )
                continue

            # Add annotation
            patch = {"metadata": {"annotations": {DISABLE_AUTO_IMPORT_ANNOTATION: ""}}}

            self.primary.patch_managed_cluster(name=mc_name, patch=patch)

            count += 1
            logger.debug("Added disable-auto-import annotation to %s", mc_name)

        logger.info("Disabled auto-import on %s ManagedCluster(s)", count)

    def _scale_down_thanos_compactor(self):
        """Scale down Thanos compactor StatefulSet."""
        logger.info("Scaling down Thanos compactor...")

        try:
            self.primary.scale_statefulset(
                name=THANOS_COMPACTOR_STATEFULSET,
                namespace=OBSERVABILITY_NAMESPACE,
                replicas=0,
            )

            # Skip verification in dry-run mode
            if self.dry_run:
                logger.info("[DRY-RUN] Skipping Thanos compactor pod verification")
                return

            def _thanos_compactor_terminated():
                pods = self.primary.get_pods(
                    namespace=OBSERVABILITY_NAMESPACE,
                    label_selector=THANOS_COMPACTOR_LABEL_SELECTOR,
                )
                if not pods:
                    return WaitConditionResult.complete("all Thanos compactor pods terminated")
                return WaitConditionResult.pending(f"{len(pods)} pod(s) remaining")

            success = wait_for_condition(
                "Thanos compactor pod termination",
                _thanos_compactor_terminated,
                timeout=OBSERVABILITY_TERMINATE_TIMEOUT,
                interval=OBSERVABILITY_TERMINATE_INTERVAL,
                logger=logger,
            )

            if not success:
                pods = self.primary.get_pods(
                    namespace=OBSERVABILITY_NAMESPACE,
                    label_selector=THANOS_COMPACTOR_LABEL_SELECTOR,
                )
                if pods:
                    raise SwitchoverError(
                        f"Thanos compactor still has {len(pods)} pod(s) running after scale-down timeout"
                    )

            logger.info("Thanos compactor scaled down successfully")

        except (RuntimeError, ValueError) as e:
            logger.error("Failed to scale down Thanos compactor: %s", e)
            raise
        except ApiException as e:
            if e.status == 404:
                logger.error("Failed to scale down Thanos compactor: StatefulSet not found")
                raise SwitchoverError("Thanos compactor StatefulSet not found") from e
            else:
                logger.error("Failed to scale down Thanos compactor: %s", e)
                raise
        except Exception as e:
            logger.error("Failed to scale down Thanos compactor: %s", e)
            raise
