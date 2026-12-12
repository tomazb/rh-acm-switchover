"""Unit tests for preflight coordinator wiring."""

from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest
from kubernetes.client.rest import ApiException

from lib import argocd as argocd_lib
from lib.constants import BACKUP_NAMESPACE, OBSERVABILITY_API_GROUP, OBSERVABILITY_NAMESPACE
from lib.exceptions import ValidationError
from lib.strict_read import StrictReadOutcome
from modules.preflight import BackupValidator, ManagedClusterBackupValidator
from modules.preflight_coordinator import PreflightValidator
from tests.test_activation_evidence import LEGACY_INVENTORY
from tests.test_activation_evidence import backup as evidence_backup


@pytest.fixture(autouse=True)
def synthetic_spoke_kubeconfig(monkeypatch, tmp_path):
    """Keep these fake-inventory tests independent of the operator's kubeconfig."""
    config = tmp_path / "empty-spoke.kubeconfig"
    config.write_text("{}\n", encoding="utf-8")
    monkeypatch.setenv("KUBECONFIG", str(config))


def _build_validator(
    argocd_manage: bool = False,
    include_decommission: bool = False,
    skip_gitops_check: bool = False,
    restore_only: bool = False,
) -> PreflightValidator:
    """Create PreflightValidator with internal validators stubbed for focused RBAC tests."""
    primary = Mock()
    secondary = Mock()
    primary.namespace_exists.return_value = True
    secondary.namespace_exists.return_value = True
    primary.list_custom_resources.return_value = []
    primary.list_managed_clusters_strict.return_value = StrictReadOutcome.from_items([])

    validator = PreflightValidator(
        primary_client=primary,
        secondary_client=secondary,
        method="passive",
        skip_rbac_validation=False,
        include_decommission=include_decommission,
        argocd_manage=argocd_manage,
        skip_gitops_check=skip_gitops_check,
        restore_only=restore_only,
    )

    # Stub downstream validators so this test only exercises RBAC wiring.
    validator.kubeconfig_validator.run = Mock()
    validator.tooling_validator.run = Mock()
    validator.namespace_validator.run = Mock()
    validator.version_validator.run = Mock(return_value=("2.14.0", "2.14.0"))
    validator.hub_component_validator.run = Mock()
    validator.backup_validator.run = Mock()
    validator.backup_validator.check_activation_eligibility = Mock()
    validator.backup_schedule_validator.run = Mock()
    validator.backup_storage_location_validator.run = Mock()
    validator.cluster_deployment_validator.run = Mock()
    validator.managed_cluster_backup_validator.run = Mock()
    validator.passive_sync_validator.run = Mock()
    validator.observability_detector.detect = Mock(return_value=(False, False))
    validator.observability_prereq_validator.run = Mock()
    validator.reporter.print_summary = Mock()

    return validator


@pytest.mark.unit
def test_validate_all_restore_only_checks_backup_presence_on_secondary():
    """Restore-only preflight must still prove restorable backup artifacts exist."""
    validator = _build_validator(restore_only=True)

    discovery = argocd_lib.ArgocdDiscoveryResult(
        has_applications_crd=False,
        has_argocds_crd=False,
        install_type="none",
    )

    with patch("modules.preflight_coordinator.validate_rbac_permissions"), patch(
        "modules.preflight_coordinator.AutoImportStrategyValidator"
    ) as auto_import_validator, patch(
        "modules.preflight_coordinator.argocd_lib.detect_argocd_installation",
        return_value=discovery,
    ):
        auto_import_validator.return_value.run = Mock()
        passed, _config = validator.validate_all()

    assert passed is True
    validator.backup_validator.run.assert_called_once_with(validator.secondary)
    validator.backup_schedule_validator.run.assert_not_called()
    validator.managed_cluster_backup_validator.run.assert_not_called()
    validator.primary.list_managed_clusters_strict.assert_not_called()


@pytest.mark.unit
def test_validate_all_blocks_on_an_unreadable_secondary_backup_inventory():
    validator = _build_validator()
    validator.skip_rbac_validation = True
    validator.backup_validator = BackupValidator(validator.reporter)
    validator.backup_validator.run = Mock()
    validator.secondary.list_custom_resources_strict.return_value = StrictReadOutcome.error("list_denied")

    with patch("modules.preflight_coordinator.AutoImportStrategyValidator"):
        passed, _config = validator.validate_all()

    (result,) = [item for item in validator.reporter.results if item["check"] == "Activation backup eligibility"]
    assert result["passed"] is False
    assert result["critical"] is True
    assert passed is False
    validator.secondary.list_custom_resources_strict.assert_called_once_with(
        group="velero.io", version="v1", plural="backups", namespace=BACKUP_NAMESPACE
    )
    validator.primary.list_custom_resources_strict.assert_not_called()


@pytest.mark.unit
def test_activation_eligibility_judges_the_secondary_backups_synced_during_the_primary_wait():
    """#680: the destination inventory is read after the primary in-progress Backup wait."""
    later = "20240102130000"
    running = {
        "metadata": {"name": f"acm-managed-clusters-schedule-{later}", "creationTimestamp": "2024-01-02T13:00:00Z"},
        "status": {"phase": "InProgress"},
    }
    finished = deepcopy(running)
    finished["status"] = {"phase": "Completed", "completionTimestamp": "2024-01-02T13:05:00Z"}
    secondary_inventory = deepcopy(LEGACY_INVENTORY)
    synced = [
        evidence_backup(f"{token}-{later}", start="2024-01-02T13:00:00Z", phase=phase)
        for token, phase in (
            ("acm-managed-clusters-schedule", "Completed"),
            ("acm-credentials-schedule", "Completed"),
            ("acm-resources-schedule", "PartiallyFailed"),
            ("acm-resources-generic-schedule", "Completed"),
        )
    ]

    def wait_while_the_generation_syncs(_primary, in_progress):
        assert in_progress == [running["metadata"]["name"]]
        secondary_inventory.extend(synced)
        return []

    validator = _build_validator()
    validator.skip_rbac_validation = True
    validator.backup_validator = BackupValidator(validator.reporter)
    validator.backup_validator._wait_for_backups_complete = wait_while_the_generation_syncs
    validator.primary.list_custom_resources.side_effect = [[running], [finished]]
    validator.secondary.list_custom_resources_strict.side_effect = lambda **_kwargs: StrictReadOutcome.from_items(
        deepcopy(secondary_inventory)
    )

    with patch("modules.preflight_coordinator.AutoImportStrategyValidator"):
        passed, _config = validator.validate_all()

    results = {item["check"]: item for item in validator.reporter.results}
    assert results["Backup status"]["passed"] is True
    assert passed is False
    eligibility = results["Activation backup eligibility"]
    assert (eligibility["passed"], eligibility["critical"]) == (False, True)
    assert "backup_not_completed" in eligibility["message"]
    assert f"acm-resources-schedule-{later}" in eligibility["message"]


@pytest.mark.unit
@pytest.mark.parametrize(
    ("inventory", "code", "expected_names"),
    [
        pytest.param(StrictReadOutcome.crd_absent("kind_not_served"), "inventory_unreadable", [], id="api-not-served"),
        pytest.param(StrictReadOutcome.error("read_failed"), "inventory_unreadable", [], id="read-failed"),
        pytest.param(StrictReadOutcome.error("inventory_incomplete"), "inventory_unreadable", [], id="incomplete"),
        pytest.param(StrictReadOutcome.from_items([{"metadata": {}}]), "malformed_inventory", [], id="nameless"),
        pytest.param(
            StrictReadOutcome.from_items([{"metadata": {"name": "cluster-a"}, "status": {"conditions": {}}}]),
            "malformed_inventory",
            ["cluster-a"],
            id="malformed-conditions",
        ),
        pytest.param(StrictReadOutcome.from_items([]), None, [], id="confirmed-empty"),
    ],
)
def test_backup_checks_use_the_strict_primary_inventory(inventory, code, expected_names):
    validator = _build_validator()
    validator.skip_rbac_validation = True
    validator.managed_cluster_backup_validator = ManagedClusterBackupValidator(validator.reporter)
    validator.primary.list_managed_clusters_strict.return_value = inventory

    with patch("modules.preflight_coordinator.AutoImportStrategyValidator"):
        passed, config = validator.validate_all()

    results = {result["check"]: result for result in validator.reporter.results}
    assert passed is (code is None)
    assert config["expected_managed_cluster_names"] == expected_names
    if code is None:
        assert results["ManagedCluster inventory"]["passed"]
        assert results["ManagedClusters in backup"]["passed"]
    else:
        for check in ("ManagedClusters in backup", "Clusters imported after backup"):
            assert results[check]["passed"] is False
            assert results[check]["critical"] is True
            assert code in results[check]["message"]
            assert "re-run preflight" in results[check]["message"]
    validator.primary.list_managed_clusters_strict.assert_called_once_with()
    validator.primary.list_custom_resources.assert_not_called()


@pytest.mark.unit
@pytest.mark.parametrize(
    "argocd_manage,skip_gitops_check,expected_mode",
    [
        (False, False, "check"),
        (True, False, "manage"),
        (False, True, "none"),
        (True, True, "none"),  # skip takes precedence over manage
    ],
)
def test_validate_all_passes_expected_argocd_rbac_mode(argocd_manage, skip_gitops_check, expected_mode):
    """Preflight should pass the correct Argo CD RBAC mode to RBAC validation."""
    validator = _build_validator(argocd_manage=argocd_manage, skip_gitops_check=skip_gitops_check)

    discovery = argocd_lib.ArgocdDiscoveryResult(
        has_applications_crd=True,
        has_argocds_crd=False,
        install_type="vanilla",
    )

    with patch("modules.preflight_coordinator.validate_rbac_permissions") as validate_rbac, patch(
        "modules.preflight_coordinator.AutoImportStrategyValidator"
    ) as auto_import_validator, patch(
        "modules.preflight_coordinator.argocd_lib.detect_argocd_installation",
        return_value=discovery,
    ):
        auto_import_validator.return_value.run = Mock()
        passed, _config = validator.validate_all()

    assert passed is True
    validate_rbac.assert_called_once_with(
        primary_client=validator.primary,
        secondary_client=validator.secondary,
        include_decommission=False,
        include_old_hub_finalization=False,
        skip_observability=False,
        argocd_mode=expected_mode,
        argocd_install_type="vanilla" if expected_mode != "none" else "unknown",
        secondary_argocd_install_type="vanilla" if expected_mode != "none" else "unknown",
        secondary_skip_observability=False,
    )


@pytest.mark.unit
def test_validate_all_skips_argocd_rbac_when_applications_crd_missing():
    """Argo CD RBAC expansion should be skipped when Argo CD is not installed."""
    validator = _build_validator(argocd_manage=False)

    discovery = argocd_lib.ArgocdDiscoveryResult(
        has_applications_crd=False,
        has_argocds_crd=False,
        install_type="none",
    )

    with patch("modules.preflight_coordinator.validate_rbac_permissions") as validate_rbac, patch(
        "modules.preflight_coordinator.AutoImportStrategyValidator"
    ) as auto_import_validator, patch(
        "modules.preflight_coordinator.argocd_lib.detect_argocd_installation",
        return_value=discovery,
    ):
        auto_import_validator.return_value.run = Mock()
        passed, _config = validator.validate_all()

    assert passed is True
    validate_rbac.assert_called_once_with(
        primary_client=validator.primary,
        secondary_client=validator.secondary,
        include_decommission=False,
        include_old_hub_finalization=False,
        skip_observability=False,
        argocd_mode="none",
        argocd_install_type="unknown",
        secondary_argocd_install_type="unknown",
        secondary_skip_observability=False,
    )


@pytest.mark.unit
def test_validate_all_includes_decommission_permissions_when_requested():
    """Preflight should expand primary-hub RBAC validation for decommission switchovers."""
    validator = _build_validator(argocd_manage=False, include_decommission=True)

    discovery = argocd_lib.ArgocdDiscoveryResult(
        has_applications_crd=False,
        has_argocds_crd=False,
        install_type="none",
    )

    with patch("modules.preflight_coordinator.validate_rbac_permissions") as validate_rbac, patch(
        "modules.preflight_coordinator.AutoImportStrategyValidator"
    ) as auto_import_validator, patch(
        "modules.preflight_coordinator.argocd_lib.detect_argocd_installation",
        return_value=discovery,
    ):
        auto_import_validator.return_value.run = Mock()
        passed, _config = validator.validate_all()

    assert passed is True
    validate_rbac.assert_called_once_with(
        primary_client=validator.primary,
        secondary_client=validator.secondary,
        include_decommission=True,
        include_old_hub_finalization=False,
        skip_observability=False,
        argocd_mode="none",
        argocd_install_type="unknown",
        secondary_argocd_install_type="unknown",
        secondary_skip_observability=False,
    )


@pytest.mark.unit
def test_validate_all_records_validation_error_as_rbac_failure():
    """Expected RBAC validation failures should be reported, not raised."""
    validator = _build_validator(argocd_manage=False)

    discovery = argocd_lib.ArgocdDiscoveryResult(
        has_applications_crd=True,
        has_argocds_crd=False,
        install_type="vanilla",
    )

    with patch(
        "modules.preflight_coordinator.validate_rbac_permissions",
        side_effect=ValidationError("missing permissions"),
    ), patch("modules.preflight_coordinator.AutoImportStrategyValidator") as auto_import_validator, patch(
        "modules.preflight_coordinator.argocd_lib.detect_argocd_installation",
        return_value=discovery,
    ):
        auto_import_validator.return_value.run = Mock()
        passed, _config = validator.validate_all()

    assert passed is False
    rbac_results = [result for result in validator.reporter.results if result["check"] == "RBAC Permissions"]
    assert len(rbac_results) == 1
    assert rbac_results[0]["passed"] is False
    assert "missing permissions" in rbac_results[0]["message"]


@pytest.mark.unit
def test_validate_all_uses_requested_argocd_mode_when_discovery_is_forbidden():
    """Argo CD discovery auth failures should fall through to RBAC validation, not abort preflight."""
    validator = _build_validator(argocd_manage=False)

    with patch("modules.preflight_coordinator.validate_rbac_permissions") as validate_rbac, patch(
        "modules.preflight_coordinator.AutoImportStrategyValidator"
    ) as auto_import_validator, patch(
        "modules.preflight_coordinator.argocd_lib.detect_argocd_installation",
        side_effect=ApiException(status=403, reason="Forbidden"),
    ):
        auto_import_validator.return_value.run = Mock()
        passed, _config = validator.validate_all()

    assert passed is True
    validate_rbac.assert_called_once_with(
        primary_client=validator.primary,
        secondary_client=validator.secondary,
        include_decommission=False,
        include_old_hub_finalization=False,
        skip_observability=False,
        argocd_mode="check",
        argocd_install_type="unknown",
        secondary_argocd_install_type="unknown",
        secondary_skip_observability=False,
    )


@pytest.mark.unit
def test_validate_all_does_not_swallow_unexpected_rbac_errors():
    """Unexpected errors during RBAC validation should propagate."""
    validator = _build_validator(argocd_manage=False)

    discovery = argocd_lib.ArgocdDiscoveryResult(
        has_applications_crd=True,
        has_argocds_crd=False,
        install_type="vanilla",
    )

    with patch(
        "modules.preflight_coordinator.validate_rbac_permissions",
        side_effect=RuntimeError("bug"),
    ), patch("modules.preflight_coordinator.AutoImportStrategyValidator") as auto_import_validator, patch(
        "modules.preflight_coordinator.argocd_lib.detect_argocd_installation",
        return_value=discovery,
    ):
        auto_import_validator.return_value.run = Mock()
        with pytest.raises(RuntimeError, match="bug"):
            validator.validate_all()


@pytest.mark.unit
def test_validate_all_malformed_argocd_crd_read_becomes_validation_failure():
    """A malformed Applications CRD read is neither absence nor a crash: it is a structured,
    critical RBAC validation failure."""
    from lib.kube_client import _json_object

    validator = _build_validator(argocd_manage=False)
    # What KubeClient.get_custom_resource raises for a JSON `null` body.
    validator.primary.get_custom_resource.side_effect = lambda **_kwargs: _json_object(None)

    with patch("modules.preflight_coordinator.validate_rbac_permissions") as validate_rbac, patch(
        "modules.preflight_coordinator.AutoImportStrategyValidator"
    ) as auto_import_validator:
        auto_import_validator.return_value.run = Mock()
        passed, _config = validator.validate_all()

    assert passed is False
    validate_rbac.assert_not_called()
    rbac_results = [r for r in validator.reporter.results if r["check"] == "RBAC Permissions"]
    assert len(rbac_results) == 1
    assert rbac_results[0]["passed"] is False
    assert rbac_results[0]["critical"] is True
    assert "malformed" in rbac_results[0]["message"]


@pytest.mark.unit
def test_validate_all_api_error_in_namespace_exists_becomes_validation_failure():
    """API errors from namespace_exists() should become structured RBAC failures, not uncaught exceptions (F6)."""
    validator = _build_validator(argocd_manage=False)
    # Simulate namespace_exists() raising a 500 ApiException
    validator.primary.namespace_exists.side_effect = ApiException(status=500, reason="Internal Server Error")

    with patch("modules.preflight_coordinator.AutoImportStrategyValidator") as auto_import_validator:
        auto_import_validator.return_value.run = Mock()
        passed, _config = validator.validate_all()

    assert passed is False
    rbac_results = [r for r in validator.reporter.results if r["check"] == "RBAC Permissions"]
    assert len(rbac_results) == 1
    assert rbac_results[0]["passed"] is False
    assert "API error" in rbac_results[0]["message"]


@pytest.mark.unit
def test_validate_all_api_error_in_argocd_discovery_becomes_validation_failure():
    """Non-401/403 API errors from Argo CD discovery should become structured failures (F6)."""
    validator = _build_validator(argocd_manage=False)

    with patch(
        "modules.preflight_coordinator.argocd_lib.detect_argocd_installation",
        side_effect=ApiException(status=500, reason="Internal Server Error"),
    ), patch("modules.preflight_coordinator.AutoImportStrategyValidator") as auto_import_validator:
        auto_import_validator.return_value.run = Mock()
        passed, _config = validator.validate_all()

    assert passed is False
    rbac_results = [r for r in validator.reporter.results if r["check"] == "RBAC Permissions"]
    assert len(rbac_results) == 1
    assert rbac_results[0]["passed"] is False
    assert "API error" in rbac_results[0]["message"]


@pytest.mark.unit
def test_validate_all_skips_argocd_when_skip_gitops_check_set():
    """skip_gitops_check=True should produce mode 'none' with no CRD probing."""
    validator = _build_validator(argocd_manage=False, skip_gitops_check=True)

    with patch("modules.preflight_coordinator.validate_rbac_permissions") as validate_rbac, patch(
        "modules.preflight_coordinator.AutoImportStrategyValidator"
    ) as auto_import_validator, patch(
        "modules.preflight_coordinator.argocd_lib.detect_argocd_installation",
    ) as detect_argocd:
        auto_import_validator.return_value.run = Mock()
        passed, _config = validator.validate_all()

    assert passed is True
    detect_argocd.assert_not_called()
    validate_rbac.assert_called_once_with(
        primary_client=validator.primary,
        secondary_client=validator.secondary,
        include_decommission=False,
        include_old_hub_finalization=False,
        skip_observability=False,
        argocd_mode="none",
        argocd_install_type="unknown",
        secondary_argocd_install_type="unknown",
        secondary_skip_observability=False,
    )


@pytest.mark.unit
def test_validate_all_passes_per_hub_argocd_install_types():
    """Mixed Argo CD installs must validate each hub with its own install type."""
    validator = _build_validator(argocd_manage=False)

    discoveries = [
        argocd_lib.ArgocdDiscoveryResult(
            has_applications_crd=True,
            has_argocds_crd=True,
            install_type="operator",
        ),
        argocd_lib.ArgocdDiscoveryResult(
            has_applications_crd=True,
            has_argocds_crd=False,
            install_type="vanilla",
        ),
    ]

    with patch("modules.preflight_coordinator.validate_rbac_permissions") as validate_rbac, patch(
        "modules.preflight_coordinator.AutoImportStrategyValidator"
    ) as auto_import_validator, patch(
        "modules.preflight_coordinator.argocd_lib.detect_argocd_installation",
        side_effect=discoveries,
    ):
        auto_import_validator.return_value.run = Mock()
        passed, _config = validator.validate_all()

    assert passed is True
    validate_rbac.assert_called_once_with(
        primary_client=validator.primary,
        secondary_client=validator.secondary,
        include_decommission=False,
        include_old_hub_finalization=False,
        skip_observability=False,
        argocd_mode="check",
        argocd_install_type="operator",
        secondary_argocd_install_type="vanilla",
        secondary_skip_observability=False,
    )


def _build_restore_only_validator() -> PreflightValidator:
    """Create a PreflightValidator in restore-only mode (no primary)."""
    secondary = Mock()
    secondary.namespace_exists.return_value = True

    validator = PreflightValidator(
        primary_client=None,
        secondary_client=secondary,
        method="full",
        skip_rbac_validation=False,
        restore_only=True,
    )

    validator.kubeconfig_validator.run = Mock()
    validator.tooling_validator.run = Mock()
    validator.namespace_validator.run = Mock()
    validator.version_validator.run = Mock(return_value=("2.14.0", "2.14.0"))
    validator.hub_component_validator.run = Mock()
    validator.backup_validator.run = Mock()
    validator.backup_validator.check_activation_eligibility = Mock()
    validator.backup_schedule_validator.run = Mock()
    validator.backup_storage_location_validator.run = Mock()
    validator.cluster_deployment_validator.run = Mock()
    validator.managed_cluster_backup_validator.run = Mock()
    validator.passive_sync_validator.run = Mock()
    validator.observability_detector.detect = Mock(return_value=(False, False))
    validator.observability_prereq_validator.run = Mock()
    validator.reporter.print_summary = Mock()

    return validator


@pytest.mark.unit
def test_restore_only_validates_secondary_rbac():
    """Restore-only mode should validate RBAC on secondary hub (not skip entirely)."""
    validator = _build_restore_only_validator()

    with patch("modules.preflight_coordinator.validate_rbac_permissions") as validate_rbac, patch(
        "modules.preflight_coordinator.AutoImportStrategyValidator"
    ) as auto_import_validator, patch(
        "modules.preflight_coordinator.argocd_lib.detect_argocd_installation",
        return_value=argocd_lib.ArgocdDiscoveryResult(
            has_applications_crd=False,
            has_argocds_crd=False,
            install_type="none",
        ),
    ):
        auto_import_validator.return_value.run = Mock()
        passed, _config = validator.validate_all()

    assert passed is True
    validate_rbac.assert_called_once_with(
        primary_client=None,
        secondary_client=validator.secondary,
        include_decommission=False,
        include_old_hub_finalization=False,
        skip_observability=True,
        argocd_mode="none",
        argocd_install_type="unknown",
        secondary_argocd_install_type="unknown",
        secondary_skip_observability=False,
    )


@pytest.mark.unit
def test_restore_only_skips_observability_rbac_when_secondary_lacks_observability():
    """Restore-only mode must skip secondary observability RBAC checks when secondary lacks MCO."""
    validator = _build_restore_only_validator()
    validator.secondary.namespace_exists.return_value = False

    with patch("modules.preflight_coordinator.validate_rbac_permissions") as validate_rbac, patch(
        "modules.preflight_coordinator.AutoImportStrategyValidator"
    ) as auto_import_validator, patch(
        "modules.preflight_coordinator.argocd_lib.detect_argocd_installation",
        return_value=argocd_lib.ArgocdDiscoveryResult(
            has_applications_crd=False,
            has_argocds_crd=False,
            install_type="none",
        ),
    ):
        auto_import_validator.return_value.run = Mock()
        passed, _config = validator.validate_all()

    assert passed is True
    validate_rbac.assert_called_once_with(
        primary_client=None,
        secondary_client=validator.secondary,
        include_decommission=False,
        include_old_hub_finalization=False,
        skip_observability=True,
        argocd_mode="none",
        argocd_install_type="unknown",
        secondary_argocd_install_type="unknown",
        secondary_skip_observability=True,
    )


@pytest.mark.unit
@pytest.mark.parametrize(
    ("primary_has_obs", "secondary_has_obs", "include_decommission", "include_old_hub_finalization"),
    [
        (True, True, False, True),
        (True, False, False, True),
        (True, False, True, True),
        (False, True, False, True),
        (False, False, False, True),
    ],
)
def test_validate_all_passes_per_hub_observability_skip_flags(
    primary_has_obs,
    secondary_has_obs,
    include_decommission,
    include_old_hub_finalization,
):
    """Preflight must forward per-hub Observability RBAC skip flags independently."""
    validator = _build_validator(
        include_decommission=include_decommission,
        skip_gitops_check=True,
    )
    validator.include_old_hub_finalization = include_old_hub_finalization
    validator.primary.namespace_exists.side_effect = lambda ns: (
        primary_has_obs if ns == OBSERVABILITY_NAMESPACE else True
    )
    validator.secondary.namespace_exists.side_effect = lambda ns: (
        secondary_has_obs if ns == OBSERVABILITY_NAMESPACE else True
    )

    with patch("modules.preflight_coordinator.validate_rbac_permissions") as validate_rbac, patch(
        "modules.preflight_coordinator.AutoImportStrategyValidator"
    ) as auto_import_validator:
        auto_import_validator.return_value.run = Mock()
        passed, _config = validator.validate_all()

    assert passed is True
    validate_rbac.assert_called_once_with(
        primary_client=validator.primary,
        secondary_client=validator.secondary,
        include_decommission=include_decommission,
        include_old_hub_finalization=(include_old_hub_finalization and primary_has_obs and not include_decommission),
        skip_observability=not primary_has_obs,
        argocd_mode="none",
        argocd_install_type="unknown",
        secondary_argocd_install_type="unknown",
        secondary_skip_observability=not secondary_has_obs,
    )


@pytest.mark.unit
@pytest.mark.parametrize(
    ("obs_hub", "deny_obs_hub", "expect_pass"),
    [
        ("primary", False, True),
        ("secondary", False, True),
        ("primary", True, False),
        ("secondary", True, False),
    ],
)
def test_validate_all_asymmetric_observability_end_to_end_rbac(obs_hub, deny_obs_hub, expect_pass):
    """Unmocked validate_rbac_permissions must pass asymmetric Observability without namespace errors."""
    validator = _build_validator(
        include_decommission=(obs_hub == "primary"),
        skip_gitops_check=True,
    )
    validator.primary.context = "primary-hub"
    validator.primary.core_v1.api_client = "primary-api"
    validator.primary.namespace_exists.side_effect = lambda ns: (ns != OBSERVABILITY_NAMESPACE) or (
        obs_hub == "primary"
    )

    validator.secondary.context = "secondary-hub"
    validator.secondary.core_v1.api_client = "secondary-api"
    validator.secondary.namespace_exists.side_effect = lambda ns: (ns != OBSERVABILITY_NAMESPACE) or (
        obs_hub == "secondary"
    )

    def _make_auth_api(api_client):
        api = Mock()

        def _create_ssar(body):
            attrs = body.spec.resource_attributes
            is_obs_perm = attrs.namespace == OBSERVABILITY_NAMESPACE or attrs.group == OBSERVABILITY_API_GROUP
            if deny_obs_hub and api_client == f"{obs_hub}-api" and is_obs_perm:
                return SimpleNamespace(status=SimpleNamespace(allowed=False, reason="denied on obs hub"))
            if api_client != f"{obs_hub}-api" and is_obs_perm:
                return SimpleNamespace(status=SimpleNamespace(allowed=False, reason="unexpected obs check"))
            return SimpleNamespace(status=SimpleNamespace(allowed=True, reason=None))

        api.create_self_subject_access_review.side_effect = _create_ssar
        return api

    with patch("lib.rbac_validator.k8s_client") as mock_k8s_client, patch(
        "modules.preflight_coordinator.AutoImportStrategyValidator"
    ) as auto_import_validator:
        mock_k8s_client.V1ResourceAttributes.side_effect = lambda **kw: SimpleNamespace(**kw)
        mock_k8s_client.V1SelfSubjectAccessReviewSpec.side_effect = lambda **kw: SimpleNamespace(**kw)
        mock_k8s_client.V1SelfSubjectAccessReview.side_effect = lambda **kw: SimpleNamespace(**kw)
        mock_k8s_client.AuthorizationV1Api.side_effect = _make_auth_api
        auto_import_validator.return_value.run = Mock()

        passed, _config = validator.validate_all()

    assert passed is expect_pass
    (rbac_result,) = [r for r in validator.reporter.results if r["check"] == "RBAC Permissions"]
    assert rbac_result["passed"] is expect_pass
    if not expect_pass:
        assert f"{obs_hub} hub" in rbac_result["message"]


@pytest.mark.unit
def test_restore_only_rbac_failure_blocks_preflight():
    """RBAC failure on secondary in restore-only mode should fail preflight."""
    validator = _build_restore_only_validator()

    with patch(
        "modules.preflight_coordinator.validate_rbac_permissions",
        side_effect=ValidationError("Missing create restores permission"),
    ), patch("modules.preflight_coordinator.AutoImportStrategyValidator") as auto_import_validator, patch(
        "modules.preflight_coordinator.argocd_lib.detect_argocd_installation",
        return_value=argocd_lib.ArgocdDiscoveryResult(
            has_applications_crd=False,
            has_argocds_crd=False,
            install_type="none",
        ),
    ):
        auto_import_validator.return_value.run = Mock()
        passed, _config = validator.validate_all()

    assert passed is False
    rbac_results = [r for r in validator.reporter.results if r["check"] == "RBAC Permissions"]
    assert len(rbac_results) == 1
    assert rbac_results[0]["passed"] is False


@pytest.mark.parametrize("mode", ["execute", "dry-run", "validate-only"])
def test_spoke_rbac_follows_inventory_for_each_cli_mode(mode, tmp_path, monkeypatch):
    import logging
    from argparse import Namespace

    from acm_switchover import _run_phase_preflight
    from lib.utils import StateManager

    validator = _build_validator(skip_gitops_check=True)
    # This URL is not present in the synthetic kubeconfig, so the real spoke validator skips it.
    cluster = {
        "metadata": {"name": "spoke"},
        "spec": {"managedClusterClientConfigs": [{"url": "https://spoke.example:6443"}]},
    }
    validator.primary.list_managed_clusters_strict.return_value = StrictReadOutcome.from_items([cluster])
    kubeconfig = tmp_path / "empty.kubeconfig"
    kubeconfig.write_text("{}\n", encoding="utf-8")
    monkeypatch.setenv("KUBECONFIG", str(kubeconfig))
    args = Namespace(
        method="passive",
        skip_gitops_check=True,
        skip_rbac_validation=False,
        skip_observability_checks=True,
        dry_run=mode == "dry-run",
        validate_only=mode == "validate-only",
    )
    state = StateManager(str(tmp_path / "state.json"))

    with (
        patch("acm_switchover.PreflightValidator", return_value=validator),
        patch("modules.preflight_coordinator.validate_rbac_permissions"),
        patch("modules.preflight_coordinator.AutoImportStrategyValidator"),
    ):
        assert _run_phase_preflight(args, state, validator.primary, validator.secondary, logging.getLogger(__name__))

    validator.primary.list_managed_clusters_strict.assert_called_once_with()
    validator.managed_cluster_backup_validator.run.assert_called_once_with(validator.primary, [cluster])
    checks = [r["check"] for r in validator.reporter.results]
    assert checks[-3:] == ["ManagedCluster inventory", "Kubeconfig load", "RBAC Permissions (managed clusters)"]
    assert validator.reporter.results[-1]["message"] == (
        "validated on 0 managed cluster(s). Skipped (no kubeconfig context): spoke"
    )


@pytest.mark.parametrize(
    ("scenario", "expected_load", "expected_spoke"),
    [
        ("skip-rbac", None, None),
        ("inventory-failed", None, None),
        ("restore-only", None, "not run in restore-only (no_inventory)"),
        ("load-failed", False, None),
    ],
)
def test_spoke_rbac_preserves_the_load_and_inventory_gates(
    scenario, expected_load, expected_spoke, monkeypatch, tmp_path, caplog
):
    validator = _build_validator(restore_only=scenario == "restore-only", skip_gitops_check=True)
    validator.skip_rbac_validation = scenario == "skip-rbac"
    if scenario == "inventory-failed":
        validator.primary.list_managed_clusters_strict.return_value = StrictReadOutcome.error("read_failed")

    malformed = tmp_path / "malformed-test.kubeconfig"
    raw = "sentinel credential content in invalid YAML"
    malformed.write_text(f"users: [{raw}\n", encoding="utf-8")
    monkeypatch.setenv("KUBECONFIG", str(malformed))

    with (
        patch("modules.preflight_coordinator.validate_rbac_permissions"),
        patch("modules.preflight_coordinator.AutoImportStrategyValidator"),
    ):
        validator.validate_all()

    by_check = {r["check"]: r for r in validator.reporter.results}
    if expected_load is None:
        assert "Kubeconfig load" not in by_check
    else:
        load = by_check["Kubeconfig load"]
        assert load["passed"] is expected_load and load["critical"] is True
        assert load["message"].startswith("kubeconfig_load_failed (yaml_invalid): ")
        assert str(malformed) in load["message"]
        assert "malformed-test.kubeconfig" not in caplog.text
        assert raw not in load["message"] and raw not in caplog.text
    if expected_spoke is None:
        assert "RBAC Permissions (managed clusters)" not in by_check
    else:
        assert by_check["RBAC Permissions (managed clusters)"] == {
            "check": "RBAC Permissions (managed clusters)",
            "passed": True,
            "critical": False,
            "message": expected_spoke,
        }
