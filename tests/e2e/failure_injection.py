"""
Failure Injection Module for E2E Resilience Testing.

This module provides a FailureInjector class that can inject various failure
scenarios during E2E switchover tests to validate system resilience and
recovery behavior.

Supported failure scenarios:
- pause-backup: Pause the BackupSchedule mid-cycle
- delay-restore: Scale down Velero for the phase duration until post-phase cleanup to test restore stall/timeout handling
- kill-observability-pod: Delete the observability MCO pod

Usage:
    injector = FailureInjector(
        client=kube_client,
        scenario="pause-backup",
        dry_run=False,
    )

    # Inject failure at specified phase
    injector.inject()

    # Later: cleanup/restore (if applicable)
    injector.cleanup()
"""

import logging
import random
from dataclasses import dataclass, field
from enum import Enum
from typing import TYPE_CHECKING, Dict, List, Optional

from lib.constants import (
    BACKUP_NAMESPACE,
    BACKUP_SCHEDULE_PLURAL,
    CLUSTER_BACKUP_API_GROUP,
    CLUSTER_BACKUP_API_VERSION,
    OBSERVABILITY_NAMESPACE,
)

if TYPE_CHECKING:
    from lib.kube_client import KubeClient

logger = logging.getLogger("e2e_orchestrator")


class FailureScenario(str, Enum):
    """Available failure injection scenarios."""

    PAUSE_BACKUP = "pause-backup"
    DELAY_RESTORE = "delay-restore"
    KILL_OBSERVABILITY_POD = "kill-observability-pod"
    RANDOM = "random"

    @classmethod
    def choices(cls) -> List[str]:
        """Return list of valid scenario choices for CLI."""
        return [s.value for s in cls]

    @classmethod
    def injectable_scenarios(cls) -> List["FailureScenario"]:
        """Return scenarios that can actually be injected (excludes 'random')."""
        return [cls.PAUSE_BACKUP, cls.DELAY_RESTORE, cls.KILL_OBSERVABILITY_POD]


class InjectionPhase(str, Enum):
    """Phases at which failure can be injected."""

    PREFLIGHT = "preflight"
    PRIMARY_PREP = "primary_prep"
    ACTIVATION = "activation"
    POST_ACTIVATION = "post_activation"
    FINALIZATION = "finalization"

    @classmethod
    def choices(cls) -> List[str]:
        """Return list of valid phase choices for CLI."""
        return [p.value for p in cls]


@dataclass
class InjectionResult:
    """Result of a failure injection attempt."""

    scenario: str
    phase: str
    success: bool
    message: str
    details: Optional[dict] = field(default_factory=dict)


class FailureInjector:
    """
    Injects failures during E2E cycles for resilience testing.

    This class provides methods to inject various failure scenarios at
    specified phases during switchover cycles. Each injection can be
    cleaned up/reversed after the test.
    """

    # Velero / cluster-backup namespace for delay-restore scenario
    VELERO_NAMESPACE = BACKUP_NAMESPACE
    VELERO_DEPLOYMENT = "velero"

    # MCO pod label for observability scenario
    MCO_POD_LABEL = "name=multicluster-observability-operator"

    # Authoritative target hub routing per scenario
    SCENARIO_TARGET_HUB: Dict[FailureScenario, str] = {
        FailureScenario.PAUSE_BACKUP: "primary",
        FailureScenario.DELAY_RESTORE: "secondary",
        FailureScenario.KILL_OBSERVABILITY_POD: "secondary",
    }

    # Default injection phase per scenario (pause-backup must run before primary_prep pauses schedules)
    SCENARIO_DEFAULT_PHASE: Dict[FailureScenario, InjectionPhase] = {
        FailureScenario.PAUSE_BACKUP: InjectionPhase.PRIMARY_PREP,
        FailureScenario.DELAY_RESTORE: InjectionPhase.ACTIVATION,
        FailureScenario.KILL_OBSERVABILITY_POD: InjectionPhase.ACTIVATION,
    }
    PAUSE_BACKUP_VALID_PHASES = frozenset({InjectionPhase.PREFLIGHT, InjectionPhase.PRIMARY_PREP})

    def __init__(
        self,
        client: Optional["KubeClient"] = None,
        scenario: str = FailureScenario.PAUSE_BACKUP.value,
        inject_at_phase: Optional[str] = None,
        dry_run: bool = False,
        primary_client: Optional["KubeClient"] = None,
        secondary_client: Optional["KubeClient"] = None,
    ):
        """
        Initialize the failure injector.

        Args:
            client: Fallback KubeClient instance when hub-specific clients are omitted
            scenario: Failure scenario to inject (from FailureScenario)
            inject_at_phase: Phase at which to inject (from InjectionPhase); defaults per scenario when None
            dry_run: If True, only log what would happen
            primary_client: KubeClient for primary hub scenarios (e.g., pause-backup)
            secondary_client: KubeClient for secondary hub scenarios (delay-restore, kill-observability-pod)
        """
        self.dry_run = dry_run
        self._original_velero_replicas: Optional[int] = None
        self._paused_schedule_name: Optional[str] = None
        self._original_schedule_paused: Optional[bool] = None
        self._injected = False

        explicit_phase = InjectionPhase(inject_at_phase) if inject_at_phase is not None else None

        # Resolve 'random' scenario to an actual injectable scenario compatible with explicit_phase
        if scenario == FailureScenario.RANDOM.value:
            candidates = FailureScenario.injectable_scenarios()
            if explicit_phase is not None and explicit_phase not in self.PAUSE_BACKUP_VALID_PHASES:
                candidates = [s for s in candidates if s != FailureScenario.PAUSE_BACKUP]
            self.scenario = random.choice(candidates)
            logger.info("Random scenario selected: %s", self.scenario.value)
        else:
            self.scenario = FailureScenario(scenario)

        self.target_hub = self.SCENARIO_TARGET_HUB[self.scenario]
        selected_client = primary_client if self.target_hub == "primary" else secondary_client
        resolved_client = selected_client if selected_client is not None else client
        if resolved_client is None:
            raise ValueError(
                f"No KubeClient available for scenario '{self.scenario.value}' (target hub: {self.target_hub})"
            )
        self.client: "KubeClient" = resolved_client

        self.inject_at_phase = (
            explicit_phase if explicit_phase is not None else self.SCENARIO_DEFAULT_PHASE[self.scenario]
        )

    def validate_phase_compatibility(self) -> Optional[str]:
        """Return an error message if scenario and phase are incompatible."""
        if self.scenario == FailureScenario.PAUSE_BACKUP and self.inject_at_phase not in self.PAUSE_BACKUP_VALID_PHASES:
            return (
                f"Scenario '{FailureScenario.PAUSE_BACKUP.value}' cannot inject at phase "
                f"'{self.inject_at_phase.value}' because primary_prep already pauses the primary BackupSchedule; "
                "use 'preflight' or 'primary_prep'"
            )
        return None

    def should_inject_at(self, current_phase: str) -> bool:
        """
        Check if failure should be injected at the current phase.

        Args:
            current_phase: Name of the current phase (e.g., "activation")

        Returns:
            True if injection should occur at this phase
        """
        return current_phase.lower() == self.inject_at_phase.value

    def inject(self) -> InjectionResult:
        """
        Inject the configured failure scenario.

        Returns:
            InjectionResult with success status and details
        """
        if self._injected:
            return InjectionResult(
                scenario=self.scenario.value,
                phase=self.inject_at_phase.value,
                success=False,
                message="Failure already injected for this cycle",
            )

        logger.warning(
            "INJECTING FAILURE: %s at phase %s",
            self.scenario.value,
            self.inject_at_phase.value,
        )

        try:
            if self.scenario == FailureScenario.PAUSE_BACKUP:
                return self._inject_pause_backup()
            elif self.scenario == FailureScenario.DELAY_RESTORE:
                return self._inject_delay_restore()
            elif self.scenario == FailureScenario.KILL_OBSERVABILITY_POD:
                return self._inject_kill_observability_pod()
            else:
                return InjectionResult(
                    scenario=self.scenario.value,
                    phase=self.inject_at_phase.value,
                    success=False,
                    message=f"Unknown scenario: {self.scenario}",
                )
        except Exception as e:
            logger.error("Failure injection failed: %s", e)
            return InjectionResult(
                scenario=self.scenario.value,
                phase=self.inject_at_phase.value,
                success=False,
                message=f"Injection error: {e}",
            )

    def cleanup(self, *, preserve_paused_backup: bool = False) -> InjectionResult:
        """
        Clean up / reverse the injected failure.

        Args:
            preserve_paused_backup: For pause-backup, skip unpausing when the workflow
                already intentionally paused the old primary's BackupSchedule.

        Returns:
            InjectionResult with cleanup status
        """
        if not self._injected:
            return InjectionResult(
                scenario=self.scenario.value,
                phase=self.inject_at_phase.value,
                success=True,
                message="No injection to clean up",
            )

        logger.info("Cleaning up injected failure: %s", self.scenario.value)

        try:
            if self.scenario == FailureScenario.PAUSE_BACKUP:
                return self._cleanup_pause_backup(preserve_paused_backup=preserve_paused_backup)
            elif self.scenario == FailureScenario.DELAY_RESTORE:
                return self._cleanup_delay_restore()
            elif self.scenario == FailureScenario.KILL_OBSERVABILITY_POD:
                # Pod will be recreated by controller; no explicit cleanup needed
                self._injected = False
                return InjectionResult(
                    scenario=self.scenario.value,
                    phase=self.inject_at_phase.value,
                    success=True,
                    message="Observability pod will be recreated by controller",
                )
            else:
                return InjectionResult(
                    scenario=self.scenario.value,
                    phase=self.inject_at_phase.value,
                    success=True,
                    message="No cleanup needed for this scenario",
                )
        except Exception as e:
            logger.error("Cleanup failed: %s", e)
            return InjectionResult(
                scenario=self.scenario.value,
                phase=self.inject_at_phase.value,
                success=False,
                message=f"Cleanup error: {e}",
            )

    def _inject_pause_backup(self) -> InjectionResult:
        """Pause the BackupSchedule to simulate backup interruption."""
        if self.dry_run:
            logger.info("[DRY-RUN] Would pause BackupSchedule in %s", BACKUP_NAMESPACE)
            self._paused_schedule_name = None
            self._original_schedule_paused = None
            self._injected = True
            return InjectionResult(
                scenario=self.scenario.value,
                phase=self.inject_at_phase.value,
                success=True,
                message="[DRY-RUN] Would pause BackupSchedule",
                details={"target_hub": self.target_hub},
            )

        # Find active BackupSchedule
        schedules = self.client.list_custom_resources(
            group=CLUSTER_BACKUP_API_GROUP,
            version=CLUSTER_BACKUP_API_VERSION,
            plural=BACKUP_SCHEDULE_PLURAL,
            namespace=BACKUP_NAMESPACE,
        )

        if not schedules:
            return InjectionResult(
                scenario=self.scenario.value,
                phase=self.inject_at_phase.value,
                success=False,
                message="No BackupSchedule found to pause",
            )

        # Prefer an active (unpaused) BackupSchedule; fail closed rather than no-op patching an already-paused schedule
        selected_schedule = next(
            (s for s in schedules if not bool((s.get("spec") or {}).get("paused", False))),
            None,
        )
        if selected_schedule is None:
            return InjectionResult(
                scenario=self.scenario.value,
                phase=self.inject_at_phase.value,
                success=False,
                message="No active (unpaused) BackupSchedule found to pause",
            )
        schedule_name = (selected_schedule.get("metadata") or {}).get("name")
        if not isinstance(schedule_name, str) or not schedule_name:
            return InjectionResult(
                scenario=self.scenario.value,
                phase=self.inject_at_phase.value,
                success=False,
                message="BackupSchedule found without a valid metadata.name",
            )

        original_paused = bool((selected_schedule.get("spec") or {}).get("paused", False))
        patch = {"spec": {"paused": True}}

        self.client.patch_custom_resource(
            group=CLUSTER_BACKUP_API_GROUP,
            version=CLUSTER_BACKUP_API_VERSION,
            plural=BACKUP_SCHEDULE_PLURAL,
            name=schedule_name,
            patch=patch,
            namespace=BACKUP_NAMESPACE,
        )

        self._paused_schedule_name = schedule_name
        self._original_schedule_paused = original_paused
        self._injected = True
        logger.warning("BackupSchedule %s paused (original paused=%s)", schedule_name, original_paused)

        return InjectionResult(
            scenario=self.scenario.value,
            phase=self.inject_at_phase.value,
            success=True,
            message=f"Paused BackupSchedule: {schedule_name}",
            details={
                "schedule_name": schedule_name,
                "original_paused": original_paused,
                "target_hub": self.target_hub,
            },
        )

    def _cleanup_pause_backup(self, *, preserve_paused_backup: bool = False) -> InjectionResult:
        """Restore the previously injected BackupSchedule unless switchover intentionally paused it."""
        if self.dry_run:
            self._injected = False
            self._paused_schedule_name = None
            self._original_schedule_paused = None
            return InjectionResult(
                scenario=self.scenario.value,
                phase=self.inject_at_phase.value,
                success=True,
                message="[DRY-RUN] Would unpause BackupSchedule",
            )

        if not self._paused_schedule_name or self._original_schedule_paused is None:
            return InjectionResult(
                scenario=self.scenario.value,
                phase=self.inject_at_phase.value,
                success=False,
                message="Cannot clean up pause-backup: missing recorded BackupSchedule identity or original state",
            )

        schedule_name = self._paused_schedule_name
        original_paused = self._original_schedule_paused
        if preserve_paused_backup:
            self._injected = False
            self._paused_schedule_name = None
            self._original_schedule_paused = None
            message = f"Left BackupSchedule {schedule_name} paused after primary preparation/activation"
            logger.info("%s", message)
            return InjectionResult(
                scenario=self.scenario.value,
                phase=self.inject_at_phase.value,
                success=True,
                message=message,
                details={
                    "schedule_name": schedule_name,
                    "restored_paused": True,
                    "preserved_paused": True,
                    "target_hub": self.target_hub,
                },
            )

        patch = {"spec": {"paused": original_paused}}

        self.client.patch_custom_resource(
            group=CLUSTER_BACKUP_API_GROUP,
            version=CLUSTER_BACKUP_API_VERSION,
            plural=BACKUP_SCHEDULE_PLURAL,
            name=schedule_name,
            patch=patch,
            namespace=BACKUP_NAMESPACE,
        )

        self._injected = False
        self._paused_schedule_name = None
        self._original_schedule_paused = None

        if original_paused:
            message = f"Restored BackupSchedule {schedule_name} to original paused=True state"
        else:
            message = f"Unpaused BackupSchedule: {schedule_name}"
        logger.info("%s", message)

        return InjectionResult(
            scenario=self.scenario.value,
            phase=self.inject_at_phase.value,
            success=True,
            message=message,
            details={
                "schedule_name": schedule_name,
                "restored_paused": original_paused,
                "target_hub": self.target_hub,
            },
        )

    def _inject_delay_restore(self) -> InjectionResult:
        """Scale Velero to 0 for the phase duration (until post-phase cleanup) to test restore stall/timeout handling."""
        if self.dry_run:
            logger.info("[DRY-RUN] Would scale down Velero deployment")
            self._injected = True
            return InjectionResult(
                scenario=self.scenario.value,
                phase=self.inject_at_phase.value,
                success=True,
                message="[DRY-RUN] Would scale Velero to 0 replicas",
            )

        # Get current replica count
        deployment = self.client.get_deployment(
            name=self.VELERO_DEPLOYMENT,
            namespace=self.VELERO_NAMESPACE,
        )

        if not deployment:
            return InjectionResult(
                scenario=self.scenario.value,
                phase=self.inject_at_phase.value,
                success=False,
                message="Velero deployment not found",
            )

        spec = deployment.get("spec")
        original_replicas = spec.get("replicas") if isinstance(spec, dict) else None
        if not isinstance(original_replicas, int) or isinstance(original_replicas, bool) or original_replicas <= 0:
            return InjectionResult(
                scenario=self.scenario.value,
                phase=self.inject_at_phase.value,
                success=False,
                message=(
                    f"Velero deployment '{self.VELERO_DEPLOYMENT}' has invalid or non-positive "
                    f"replica count ({original_replicas!r}); cannot inject delay-restore fault"
                ),
            )

        self._original_velero_replicas = original_replicas

        # Scale to 0
        self.client.scale_deployment(
            name=self.VELERO_DEPLOYMENT,
            namespace=self.VELERO_NAMESPACE,
            replicas=0,
        )

        self._injected = True
        logger.warning("Velero scaled to 0 (was %d replicas)", self._original_velero_replicas)

        return InjectionResult(
            scenario=self.scenario.value,
            phase=self.inject_at_phase.value,
            success=True,
            message=f"Scaled Velero to 0 (was {self._original_velero_replicas})",
            details={"original_replicas": self._original_velero_replicas, "target_hub": self.target_hub},
        )

    def _cleanup_delay_restore(self) -> InjectionResult:
        """Scale Velero back to original replica count."""
        if self.dry_run:
            self._injected = False
            self._original_velero_replicas = None
            return InjectionResult(
                scenario=self.scenario.value,
                phase=self.inject_at_phase.value,
                success=True,
                message="[DRY-RUN] Would scale Velero back up",
            )

        # Use explicit None check to preserve original replicas=0 if that was the state
        replicas = self._original_velero_replicas if self._original_velero_replicas is not None else 1

        self.client.scale_deployment(
            name=self.VELERO_DEPLOYMENT,
            namespace=self.VELERO_NAMESPACE,
            replicas=replicas,
        )

        self._injected = False
        self._original_velero_replicas = None
        logger.info("Velero scaled back to %d replicas", replicas)

        return InjectionResult(
            scenario=self.scenario.value,
            phase=self.inject_at_phase.value,
            success=True,
            message=f"Scaled Velero back to {replicas} replicas",
        )

    def _inject_kill_observability_pod(self) -> InjectionResult:
        """Kill the observability MCO pod to test recovery."""
        if self.dry_run:
            logger.info("[DRY-RUN] Would delete observability MCO pod")
            self._injected = True
            return InjectionResult(
                scenario=self.scenario.value,
                phase=self.inject_at_phase.value,
                success=True,
                message="[DRY-RUN] Would delete MCO pod",
            )

        # Find MCO pod
        pods = self.client.list_pods(
            namespace=OBSERVABILITY_NAMESPACE,
            label_selector=self.MCO_POD_LABEL,
        )

        if not pods:
            return InjectionResult(
                scenario=self.scenario.value,
                phase=self.inject_at_phase.value,
                success=False,
                message="No MCO pod found in observability namespace",
            )

        pod_name = pods[0].get("metadata", {}).get("name")

        # Delete the pod
        self.client.delete_pod(
            namespace=OBSERVABILITY_NAMESPACE,
            name=pod_name,
        )

        self._injected = True
        logger.warning("Deleted observability MCO pod: %s", pod_name)

        return InjectionResult(
            scenario=self.scenario.value,
            phase=self.inject_at_phase.value,
            success=True,
            message=f"Deleted MCO pod: {pod_name}",
            details={"pod_name": pod_name},
        )
