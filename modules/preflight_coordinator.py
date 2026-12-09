"""Pre-flight validation module for ACM switchover."""

# Runbook: Step 0 (pre-flight validation)

import logging
import os
from typing import Any, Dict, List, Optional, Tuple, TypedDict

from kubernetes.client.rest import ApiException

from lib import argocd as argocd_lib
from lib.constants import OBSERVABILITY_NAMESPACE
from lib.exceptions import MalformedResponseError, SwitchoverError, ValidationError
from lib.kube_client import KubeClient
from lib.kubeconfig_merge import load_spoke_kubeconfig
from lib.migration_child_evidence import activation_mutation_kind
from lib.migration_evidence import MigrationEvidenceError
from lib.migration_post_activation import expected_managed_cluster_names
from lib.rbac_validator import validate_rbac_permissions

from .preflight import (
    AutoImportStrategyValidator,
    BackupScheduleValidator,
    BackupStorageLocationValidator,
    BackupValidator,
    ClusterDeploymentValidator,
    HubComponentValidator,
    ImportSecretReadValidator,
    KubeconfigValidator,
    ManagedClusterBackupValidator,
    ManagedClusterRbacValidator,
    NamespaceValidator,
    ObservabilityDetector,
    ObservabilityPrereqValidator,
    PassiveSyncValidator,
    ToolingValidator,
    ValidationReporter,
    VersionValidator,
)

logger = logging.getLogger("acm_switchover")


class PreflightConfig(TypedDict):
    primary_version: str
    secondary_version: str
    primary_observability_detected: bool
    secondary_observability_detected: bool
    has_observability: bool
    expected_managed_cluster_names: List[str]
    expected_managed_cluster_count: int


class PreflightValidator:
    """Coordinates modular pre-flight validation checks."""

    def __init__(
        self,
        primary_client: Optional[KubeClient],
        secondary_client: KubeClient,
        method: str = "passive",
        skip_rbac_validation: bool = False,
        include_decommission: bool = False,
        include_old_hub_finalization: bool = False,
        argocd_manage: bool = False,
        skip_gitops_check: bool = False,
        restore_only: bool = False,
        activation_method: str = "patch",
    ) -> None:
        self.primary = primary_client
        self.secondary = secondary_client
        self.method = method
        self.skip_rbac_validation = skip_rbac_validation
        self.include_decommission = include_decommission
        self.include_old_hub_finalization = include_old_hub_finalization
        self.argocd_manage = argocd_manage
        self.skip_gitops_check = skip_gitops_check
        self.restore_only = restore_only
        self.activation_method = activation_method
        self._managed_cluster_inventory: Optional[List[Dict[str, Any]]] = None

        self.reporter = ValidationReporter()
        self.kubeconfig_validator = KubeconfigValidator(self.reporter)
        self.namespace_validator = NamespaceValidator(self.reporter)
        self.version_validator = VersionValidator(self.reporter)
        self.hub_component_validator = HubComponentValidator(self.reporter)
        self.backup_validator = BackupValidator(self.reporter)
        self.backup_schedule_validator = BackupScheduleValidator(self.reporter)
        self.backup_storage_location_validator = BackupStorageLocationValidator(self.reporter)
        self.cluster_deployment_validator = ClusterDeploymentValidator(self.reporter)
        self.managed_cluster_backup_validator = ManagedClusterBackupValidator(self.reporter)
        self.managed_cluster_rbac_validator = ManagedClusterRbacValidator(self.reporter)
        self.import_secret_read_validator = ImportSecretReadValidator(self.reporter)
        self.passive_sync_validator = PassiveSyncValidator(self.reporter)
        self.observability_detector = ObservabilityDetector(self.reporter)
        self.observability_prereq_validator = ObservabilityPrereqValidator(self.reporter)
        self.tooling_validator = ToolingValidator(self.reporter)

    def _get_argocd_rbac_mode(self) -> str:
        """Get Argo CD RBAC validation mode. Auto-enables 'check' when not skipped.

        Priority: skip_gitops_check ('none') > argocd_manage ('manage') > default ('check').
        """
        if self.skip_gitops_check:
            return "none"
        if self.argocd_manage:
            return "manage"
        return "check"

    def _get_effective_argocd_rbac_mode(self) -> Tuple[str, str, str]:
        """Determine Argo CD RBAC mode and per-hub install types."""
        requested_mode = self._get_argocd_rbac_mode()
        if requested_mode == "none":
            return "none", "unknown", "unknown"

        install_types = {"primary": "unknown", "secondary": "unknown"}
        applications_present = False
        discovery_unknown = False

        for client, hub_label in (
            (self.primary, "primary"),
            (self.secondary, "secondary"),
        ):
            if client is None:
                continue
            try:
                discovery = argocd_lib.detect_argocd_installation(client)
            except ApiException as exc:
                if exc.status == 403:
                    logger.info(
                        "Unable to inspect Argo CD CRDs on %s hub; deferring to RBAC validation.",
                        hub_label,
                    )
                    discovery_unknown = True
                    install_types[hub_label] = "unknown"
                    continue
                if exc.status == 401:
                    raise ValidationError(
                        f"authorization denied while inspecting Argo CD CRDs on {hub_label} hub: {exc.status} {exc.reason}"
                    ) from exc
                raise
            if discovery.has_applications_crd:
                applications_present = True
                install_types[hub_label] = discovery.install_type
            else:
                install_types[hub_label] = "none"
                logger.info("Argo CD Applications CRD not found on %s hub", hub_label)

        if applications_present or discovery_unknown:
            return requested_mode, install_types["primary"], install_types["secondary"]

        logger.info("Argo CD Applications CRD not found on either hub, skipping Argo CD RBAC permission checks")
        return "none", "unknown", "unknown"

    def validate_all(self) -> Tuple[bool, PreflightConfig]:
        """Run all validation checks and return pass/fail with detected config."""

        logger.info("Starting pre-flight validation...")

        # RBAC validation (unless explicitly skipped)
        if not self.skip_rbac_validation:
            if self.restore_only:
                logger.info("Restore-only mode: validating RBAC on secondary hub only")
            else:
                logger.info("Validating RBAC permissions...")
            try:
                # F6 fix: Wrap the entire RBAC block so routine API failures
                # (from namespace_exists, Argo CD discovery, or RBAC checks)
                # are converted into structured validation results instead of
                # escaping as uncaught exceptions.
                # Check if observability namespace exists on each hub independently
                # If not installed on a hub, skip observability permission checks for that hub
                primary_has_obs = self.primary.namespace_exists(OBSERVABILITY_NAMESPACE) if self.primary else False
                secondary_has_obs = (
                    self.secondary.namespace_exists(OBSERVABILITY_NAMESPACE) if self.secondary else False
                )
                skip_primary_obs = not primary_has_obs
                skip_secondary_obs = not secondary_has_obs
                if self.primary is None:
                    if skip_secondary_obs:
                        logger.info(
                            "Observability namespace not found on secondary hub, "
                            "skipping observability permission checks"
                        )
                elif skip_primary_obs and skip_secondary_obs:
                    logger.info(
                        "Observability namespace not found on either hub, " "skipping observability permission checks"
                    )
                elif skip_primary_obs:
                    logger.info(
                        "Observability namespace not found on primary hub, "
                        "skipping primary observability permission checks"
                    )
                elif skip_secondary_obs:
                    logger.info(
                        "Observability namespace not found on secondary hub, "
                        "skipping secondary observability permission checks"
                    )

                (
                    effective_argocd_mode,
                    primary_argocd_install_type,
                    secondary_argocd_install_type,
                ) = self._get_effective_argocd_rbac_mode()
                validate_rbac_permissions(
                    primary_client=self.primary,
                    secondary_client=self.secondary,
                    include_decommission=self.include_decommission,
                    include_old_hub_finalization=(
                        self.include_old_hub_finalization and primary_has_obs and not self.include_decommission
                    ),
                    skip_observability=skip_primary_obs,
                    argocd_mode=effective_argocd_mode,
                    argocd_install_type=primary_argocd_install_type,
                    secondary_argocd_install_type=secondary_argocd_install_type,
                    secondary_skip_observability=skip_secondary_obs,
                )
            except ValidationError as e:
                self.reporter.add_result(
                    "RBAC Permissions",
                    False,
                    f"RBAC validation failed: {str(e)}",
                    critical=True,
                )
                logger.warning(
                    "RBAC validation failed. You can skip this check with --skip-rbac-validation "
                    "if you're confident you have the required permissions."
                )
            except ApiException as e:
                self.reporter.add_result(
                    "RBAC Permissions",
                    False,
                    f"RBAC validation failed due to API error: {e.status} {e.reason}",
                    critical=True,
                )
                logger.warning(
                    "RBAC validation could not complete due to an API error. "
                    "You can skip this check with --skip-rbac-validation."
                )
            except MalformedResponseError as e:
                self.reporter.add_result(
                    "RBAC Permissions",
                    False,
                    f"RBAC validation failed due to a malformed API response: {e}",
                    critical=True,
                )
                logger.warning(
                    "RBAC validation could not complete due to a malformed API response. "
                    "You can skip this check with --skip-rbac-validation."
                )
            else:
                self.reporter.add_result(
                    "RBAC Permissions",
                    True,
                    "All required RBAC permissions validated",
                    critical=True,
                )
        else:
            logger.info("RBAC validation skipped (--skip-rbac-validation specified)")

        # Kubeconfig structure and token validation
        self.kubeconfig_validator.run(self.primary, self.secondary, method=self.method)

        self.tooling_validator.run()
        self.namespace_validator.run(self.primary, self.secondary)
        primary_version, secondary_version = self.version_validator.run(
            self.primary,
            self.secondary,
        )

        # Auto-import strategy (detect-only, ACM 2.14+)
        AutoImportStrategyValidator(self.reporter).run(
            self.primary,
            self.secondary,
            primary_version,
            secondary_version,
        )

        if self.restore_only:
            # Restore-only: only validate secondary hub components
            self.hub_component_validator.run(self.secondary, "secondary")
        else:
            for label, client in (("primary", self.primary), ("secondary", self.secondary)):
                self.hub_component_validator.run(client, label)

        if self.restore_only:
            # Restore-only still needs proof that backup artifacts exist on the
            # destination hub before activation asks ACM to restore "latest".
            self.backup_validator.run(self.secondary)
        else:
            # Primary-only validators: skip entirely in restore-only mode
            self.backup_validator.run(self.primary)
            self.backup_schedule_validator.run(self.primary)
            self.backup_storage_location_validator.run(self.primary, "primary")
            self.cluster_deployment_validator.run(self.primary)

        self.backup_validator.check_activation_eligibility(
            self.secondary, secondary_version, activation_mutation_kind(self.method, self.activation_method)
        )

        # BSL on secondary is always checked (required for restore)
        self.backup_storage_location_validator.run(self.secondary, "secondary")

        if self.method == "passive" and not self.restore_only:
            self.passive_sync_validator.run(self.secondary)

        primary_observability, secondary_observability = self.observability_detector.detect(
            self.primary,
            self.secondary,
        )

        if secondary_observability:
            self.observability_prereq_validator.run(self.secondary)

        expected_managed_cluster_names = self._validate_primary_managed_cluster_inventory()
        self._validate_managed_cluster_rbac()

        self.reporter.print_summary()

        config: PreflightConfig = {
            "primary_version": primary_version,
            "secondary_version": secondary_version,
            "primary_observability_detected": primary_observability,
            "secondary_observability_detected": secondary_observability,
            "has_observability": primary_observability or secondary_observability,
            "expected_managed_cluster_names": expected_managed_cluster_names,
            "expected_managed_cluster_count": len(expected_managed_cluster_names),
        }

        critical_failures = self.reporter.critical_failures()
        return len(critical_failures) == 0, config

    def _validate_primary_managed_cluster_inventory(self) -> List[str]:
        """Derive expected names and validate backup coverage from one strict primary inventory.

        Only a positively complete strict read derives an expectation (#340 E1); any other
        outcome is a critical preflight failure, never an expectation of zero clusters.
        """
        self._managed_cluster_inventory = None
        if self.restore_only:
            return []
        try:
            if self.primary is None:
                raise MigrationEvidenceError(
                    "inventory_unreadable", "no primary hub client is available to read the ManagedCluster inventory"
                )
            outcome = self.primary.list_managed_clusters_strict()
            if not outcome.is_success:
                detail = f"{outcome.status.value}: {outcome.reason}" if outcome.reason else outcome.status.value
                raise MigrationEvidenceError(
                    "inventory_unreadable",
                    f"the primary ManagedCluster inventory is not positively complete ({detail})",
                )
            names = expected_managed_cluster_names(outcome.items)
        except MigrationEvidenceError as exc:
            self.reporter.add_result(
                "ManagedCluster inventory",
                False,
                f"Cannot derive the expected ManagedClusters from the primary hub ({exc})",
                critical=True,
            )
            self.managed_cluster_backup_validator.record_inventory_error(exc)
            logger.warning("Unable to derive the expected ManagedClusters from the primary hub inventory.")
            return []
        self.reporter.add_result(
            "ManagedCluster inventory",
            True,
            f"primary hub inventory expects {len(names)} non-local ManagedCluster(s)",
            critical=True,
        )
        self._managed_cluster_inventory = outcome.items
        self.managed_cluster_backup_validator.run(self.primary, outcome.items)
        return names

    def _validate_managed_cluster_rbac(self) -> None:
        if self.restore_only:
            self.managed_cluster_rbac_validator.record_restore_only()
            return
        if self.skip_rbac_validation or self._managed_cluster_inventory is None:
            return
        try:
            merged, sources = load_spoke_kubeconfig(os.environ.get("KUBECONFIG"))
        except SwitchoverError as exc:
            self.reporter.add_result("Kubeconfig load", False, str(exc), critical=True)
            return
        self.reporter.add_result("Kubeconfig load", True, "validated the spoke kubeconfig merge", critical=True)
        self.managed_cluster_rbac_validator.run(merged, sources, self._managed_cluster_inventory)
        # #628: post-activation reads <cluster>-import on the new hub for each mapped cluster.
        self.import_secret_read_validator.run(self.secondary, merged, self._managed_cluster_inventory)
