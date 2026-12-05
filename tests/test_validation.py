#!/usr/bin/env python3
"""
Test cases for input validation in ACM switchover automation.

This module tests the comprehensive validation functionality to ensure
security, reliability, and proper error handling.
"""

import pytest

from lib import validation
from lib.exceptions import ConfigurationError
from lib.validation import (
    CONTEXT_NAME_MAX_LENGTH,
    InputValidator,
    SecurityValidationError,
    ValidationError,
)


class MockArgs:
    """Mock arguments object for testing."""

    def __init__(self, **kwargs):
        for key, value in kwargs.items():
            setattr(self, key, value)


class TestCLIArgumentValidation:
    """Test CLI argument validation."""

    def test_valid_context_names(self):
        """Test valid context names."""
        valid_names = [
            "primary-hub",
            "secondary_hub",
            "my-cluster-123",
            "prod.acm.example.com",
            "dev-hub-2024",
            # oc login style contexts with slashes and colons
            "admin/api-ci-aws",
            "default/api.example.com:6443/admin",
            "system:admin/api-ocp-cluster:6443",
            "user/api.cluster.local:6443/kube:admin",
            # Single character names
            "a",
            "Z",
            "9",
        ]

        for name in valid_names:
            InputValidator.validate_context_name(name)

    def test_invalid_context_names(self):
        """Test invalid context names."""
        invalid_names = [
            "",  # empty
            "my cluster",  # spaces
            "my cluster!",  # invalid character
            "/admin",  # starts with slash
            "admin/",  # ends with slash
            ":6443",  # starts with colon
            "cluster:",  # ends with colon
            "a" * 129,  # too long
        ]

        for name in invalid_names:
            with pytest.raises(ValidationError):
                InputValidator.validate_context_name(name)

    def test_validate_context_name_accepts_at_max_length(self):
        """A context name of exactly CONTEXT_NAME_MAX_LENGTH characters must pass (boundary: > not >=)."""
        name = "a" * CONTEXT_NAME_MAX_LENGTH
        InputValidator.validate_context_name(name)  # must not raise

    def test_valid_cli_methods(self):
        """Test valid CLI methods."""
        valid_methods = ["passive", "full"]

        for method in valid_methods:
            InputValidator.validate_cli_method(method)

    def test_invalid_cli_methods(self):
        """Test invalid CLI methods."""
        invalid_methods = ["invalid", "passive-sync", "", "PASSIVE"]

        for method in invalid_methods:
            with pytest.raises(ValidationError):
                InputValidator.validate_cli_method(method)

    def test_valid_activation_methods(self):
        """Test valid activation methods."""
        for method in ["patch", "restore"]:
            InputValidator.validate_cli_activation_method(method)

    def test_invalid_activation_methods(self):
        """Test invalid activation methods."""
        for method in ["invalid", "", "PATCH"]:
            with pytest.raises(ValidationError):
                InputValidator.validate_cli_activation_method(method)

    def test_valid_old_hub_actions(self):
        """Test valid old hub actions."""
        valid_actions = ["secondary", "decommission", "none"]

        for action in valid_actions:
            InputValidator.validate_cli_old_hub_action(action)

    def test_invalid_old_hub_actions(self):
        """Test invalid old hub actions."""
        invalid_actions = ["keep", "remove", "", "SECONDARY"]

        for action in invalid_actions:
            with pytest.raises(ValidationError):
                InputValidator.validate_cli_old_hub_action(action)

    def test_valid_log_formats(self):
        """Test valid log formats."""
        valid_formats = ["text", "json"]

        for fmt in valid_formats:
            InputValidator.validate_cli_log_format(fmt)

    def test_invalid_log_formats(self):
        """Test invalid log formats."""
        invalid_formats = ["xml", "html", "", "JSON"]

        for fmt in invalid_formats:
            with pytest.raises(ValidationError):
                InputValidator.validate_cli_log_format(fmt)

    def test_validate_all_cli_args_success(self):
        """Test successful validation of all CLI args."""
        args = MockArgs(
            primary_context="primary-hub",
            secondary_context="secondary-hub",
            method="passive",
            old_hub_action="secondary",
            log_format="text",
            state_file=".state/switchover-state.json",
            decommission=False,
        )

        # Should not raise any exceptions
        InputValidator.validate_all_cli_args(args)

    def test_normal_two_hub_rejects_same_context(self):
        """Normal two-hub invocation must reject identical context names."""
        args = MockArgs(
            primary_context="shared-hub",
            secondary_context="shared-hub",
            method="passive",
            old_hub_action="secondary",
            log_format="text",
            state_file=".state/switchover-state.json",
            decommission=False,
        )

        with pytest.raises(ValidationError) as exc_info:
            InputValidator.validate_all_cli_args(args)

        assert str(exc_info.value) == (
            "Primary and secondary Kubernetes context names must differ for a normal two-hub switchover."
        )

    @pytest.mark.parametrize(
        "args",
        [
            MockArgs(
                primary_context=None,
                secondary_context="shared-hub",
                method="full",
                old_hub_action=None,
                restore_only=True,
                decommission=False,
            ),
            MockArgs(
                primary_context="shared-hub",
                secondary_context="shared-hub",
                setup=True,
                admin_kubeconfig=".state/admin.kubeconfig",
                role="operator",
            ),
            MockArgs(
                primary_context="shared-hub",
                secondary_context="shared-hub",
                method="passive",
                old_hub_action="secondary",
                decommission=True,
            ),
            MockArgs(
                primary_context="shared-hub",
                secondary_context="shared-hub",
                method="passive",
                old_hub_action="secondary",
                decommission=False,
                argocd_resume_only=True,
            ),
        ],
        ids=["restore-only", "setup", "decommission", "argocd-resume-only"],
    )
    def test_same_context_guard_excludes_single_hub_modes(self, args):
        """The normal two-hub context guard must not apply to excluded modes."""
        InputValidator.validate_all_cli_args(args)

    def test_same_context_guard_is_not_bypassed_by_force_or_reset_arguments(self):
        """Force and checkpoint-reset arguments cannot bypass the normal-flow input guard."""
        args = MockArgs(
            primary_context="shared-hub",
            secondary_context="shared-hub",
            method="passive",
            old_hub_action="secondary",
            decommission=False,
            force=True,
            reset_from="preflight",
        )

        with pytest.raises(ValidationError) as exc_info:
            InputValidator.validate_all_cli_args(args)

        assert str(exc_info.value) == (
            "Primary and secondary Kubernetes context names must differ for a normal two-hub switchover."
        )

    def test_validate_all_cli_args_accepts_safe_report_dir(self):
        """--report-dir should accept safe relative artifact directories."""
        args = MockArgs(
            primary_context="primary-hub",
            secondary_context="secondary-hub",
            method="passive",
            old_hub_action="secondary",
            log_format="text",
            state_file=".state/switchover-state.json",
            report_dir="./artifacts/run-1",
            decommission=False,
        )

        InputValidator.validate_all_cli_args(args)

    def test_validate_all_cli_args_rejects_unsafe_report_dir(self):
        """--report-dir should reject unsafe filesystem paths through CLI validation."""
        args = MockArgs(
            primary_context="primary-hub",
            secondary_context="secondary-hub",
            method="passive",
            old_hub_action="secondary",
            log_format="text",
            state_file=".state/switchover-state.json",
            report_dir="../artifacts",
            decommission=False,
        )

        with pytest.raises(SecurityValidationError):
            InputValidator.validate_all_cli_args(args)

    def test_validate_all_cli_args_ignores_empty_report_dir(self):
        """Empty --report-dir values should behave as if report output was not requested."""
        args = MockArgs(
            primary_context="primary-hub",
            secondary_context="secondary-hub",
            method="passive",
            old_hub_action="secondary",
            log_format="text",
            state_file=".state/switchover-state.json",
            report_dir="",
            decommission=False,
        )

        InputValidator.validate_all_cli_args(args)

    def test_validate_all_cli_args_invalid_context(self):
        """Test validation failure with invalid context."""
        args = MockArgs(
            primary_context="invalid context!",
            secondary_context="secondary-hub",
            method="passive",
            old_hub_action="secondary",
            log_format="text",
            state_file=".state/switchover-state.json",
            decommission=False,
        )

        with pytest.raises(ValidationError):
            InputValidator.validate_all_cli_args(args)

    def test_validate_all_cli_args_missing_secondary(self):
        """Test validation failure with missing secondary context."""
        args = MockArgs(
            primary_context="primary-hub",
            secondary_context=None,
            method="passive",
            old_hub_action="secondary",
            log_format="text",
            state_file=".state/switchover-state.json",
            decommission=False,
        )

        with pytest.raises(ValidationError):
            InputValidator.validate_all_cli_args(args)

    def test_validate_activation_method_restore_requires_passive(self):
        """--activation-method=restore should only be valid with passive."""
        args = MockArgs(
            primary_context="primary-hub",
            secondary_context="secondary-hub",
            method="full",
            activation_method="restore",
            old_hub_action="secondary",
            log_format="text",
            state_file=".state/switchover-state.json",
            decommission=False,
        )

        with pytest.raises(ValidationError):
            InputValidator.validate_all_cli_args(args)

    def test_disable_observability_requires_secondary_action(self):
        """--disable-observability-on-secondary requires old_hub_action=secondary."""
        args = MockArgs(
            primary_context="primary-hub",
            secondary_context="secondary-hub",
            method="passive",
            activation_method="patch",
            old_hub_action="none",
            disable_observability_on_secondary=True,
            log_format="text",
            state_file=".state/switchover-state.json",
            decommission=False,
        )

        with pytest.raises(ValidationError):
            InputValidator.validate_all_cli_args(args)

    def test_min_managed_clusters_rejects_negative(self):
        """--min-managed-clusters must be zero or greater."""
        args = MockArgs(
            primary_context="primary-hub",
            secondary_context="secondary-hub",
            method="passive",
            old_hub_action="secondary",
            log_format="text",
            state_file=".state/switchover-state.json",
            decommission=False,
            min_managed_clusters=-1,
        )

        with pytest.raises(ValidationError) as exc_info:
            InputValidator.validate_all_cli_args(args)
        assert "min-managed-clusters" in str(exc_info.value)
        assert "non-negative" in str(exc_info.value)

    def test_min_managed_clusters_zero_passes_validation(self):
        """--min-managed-clusters=0 remains the informational default."""
        args = MockArgs(
            primary_context="primary-hub",
            secondary_context="secondary-hub",
            method="passive",
            old_hub_action="secondary",
            log_format="text",
            state_file=".state/switchover-state.json",
            decommission=False,
            min_managed_clusters=0,
        )

        InputValidator.validate_all_cli_args(args)

    def test_min_managed_clusters_positive_passes_validation(self):
        """Positive managed cluster thresholds remain valid."""
        args = MockArgs(
            primary_context="primary-hub",
            secondary_context="secondary-hub",
            method="passive",
            old_hub_action="secondary",
            log_format="text",
            state_file=".state/switchover-state.json",
            decommission=False,
            min_managed_clusters=2,
        )

        InputValidator.validate_all_cli_args(args)

    def test_argocd_resume_only_requires_secondary_context(self):
        """--argocd-resume-only requires --secondary-context to resolve state file."""
        args = MockArgs(
            primary_context="primary-hub",
            secondary_context=None,
            method="passive",
            old_hub_action="secondary",
            log_format="text",
            decommission=False,
            argocd_resume_only=True,
        )

        with pytest.raises(ValidationError) as exc_info:
            InputValidator.validate_all_cli_args(args)
        assert "argocd-resume-only" in str(exc_info.value).lower()
        assert "secondary-context" in str(exc_info.value).lower()
        assert "switchover operations" not in str(exc_info.value).lower()

    def test_argocd_resume_only_with_secondary_context_passes(self):
        """--argocd-resume-only with --secondary-context passes validation."""
        args = MockArgs(
            primary_context="primary-hub",
            secondary_context="secondary-hub",
            method="passive",
            old_hub_action="secondary",
            log_format="text",
            state_file=".state/switchover-state.json",
            decommission=False,
            argocd_resume_only=True,
        )

        InputValidator.validate_all_cli_args(args)

    def test_argocd_resume_only_rejects_validate_only(self):
        """--argocd-resume-only cannot be combined with --validate-only."""
        args = MockArgs(
            primary_context="primary-hub",
            secondary_context="secondary-hub",
            method="passive",
            old_hub_action="secondary",
            log_format="text",
            state_file=".state/switchover-state.json",
            decommission=False,
            argocd_resume_only=True,
            validate_only=True,
        )

        with pytest.raises(ValidationError) as exc_info:
            InputValidator.validate_all_cli_args(args)
        assert "argocd-resume-only" in str(exc_info.value).lower()
        assert "validate-only" in str(exc_info.value).lower()

    def test_argocd_resume_only_rejects_decommission(self):
        """--argocd-resume-only cannot be combined with --decommission."""
        args = MockArgs(
            primary_context="primary-hub",
            secondary_context="secondary-hub",
            method="passive",
            old_hub_action="secondary",
            log_format="text",
            state_file=".state/switchover-state.json",
            decommission=True,
            argocd_resume_only=True,
        )

        with pytest.raises(ValidationError) as exc_info:
            InputValidator.validate_all_cli_args(args)
        assert "argocd-resume-only" in str(exc_info.value).lower()
        assert "decommission" in str(exc_info.value).lower()

    def test_argocd_resume_only_rejects_setup(self):
        """--argocd-resume-only cannot be combined with --setup."""
        args = MockArgs(
            primary_context="primary-hub",
            secondary_context="secondary-hub",
            method="passive",
            old_hub_action="secondary",
            log_format="text",
            state_file=".state/switchover-state.json",
            decommission=False,
            setup=True,
            admin_kubeconfig=".state/admin.kubeconfig",
            argocd_resume_only=True,
        )

        with pytest.raises(ValidationError) as exc_info:
            InputValidator.validate_all_cli_args(args)
        assert "argocd-resume-only" in str(exc_info.value).lower()
        assert "setup" in str(exc_info.value).lower()

    def test_argocd_manage_validate_only_is_allowed(self):
        """--argocd-manage with --validate-only is accepted and handled as no-op later."""
        args = MockArgs(
            primary_context="primary-hub",
            secondary_context="secondary-hub",
            method="passive",
            old_hub_action="secondary",
            log_format="text",
            state_file=".state/switchover-state.json",
            decommission=False,
            argocd_manage=True,
            validate_only=True,
        )

        InputValidator.validate_all_cli_args(args)

    def test_argocd_resume_on_failure_requires_argocd_manage(self):
        """--argocd-resume-on-failure requires --argocd-manage."""
        args = MockArgs(
            primary_context="primary-hub",
            secondary_context="secondary-hub",
            method="passive",
            old_hub_action="secondary",
            log_format="text",
            decommission=False,
            argocd_resume_on_failure=True,
        )

        with pytest.raises(ValidationError) as exc_info:
            InputValidator.validate_all_cli_args(args)
        assert "argocd-resume-on-failure" in str(exc_info.value).lower()
        assert "argocd-manage" in str(exc_info.value).lower()

    def test_argocd_resume_on_failure_rejects_resume_only(self):
        """--argocd-resume-on-failure cannot be combined with --argocd-resume-only."""
        args = MockArgs(
            primary_context="primary-hub",
            secondary_context="secondary-hub",
            method="passive",
            old_hub_action="secondary",
            log_format="text",
            decommission=False,
            argocd_manage=True,
            argocd_resume_on_failure=True,
            argocd_resume_only=True,
        )

        with pytest.raises(ValidationError) as exc_info:
            InputValidator.validate_all_cli_args(args)
        # Either the argocd-manage vs resume-only check or the
        # resume-on-failure vs resume-only check catches this.
        assert "argocd-resume-only" in str(exc_info.value).lower()

    def test_argocd_resume_on_failure_rejects_validate_only(self):
        """--argocd-resume-on-failure cannot be combined with --validate-only."""
        args = MockArgs(
            primary_context="primary-hub",
            secondary_context="secondary-hub",
            method="passive",
            old_hub_action="secondary",
            log_format="text",
            decommission=False,
            argocd_manage=True,
            argocd_resume_on_failure=True,
            validate_only=True,
        )

        with pytest.raises(ValidationError) as exc_info:
            InputValidator.validate_all_cli_args(args)
        assert "argocd-resume-on-failure" in str(exc_info.value).lower()
        assert "validate-only" in str(exc_info.value).lower()

    def test_argocd_resume_on_failure_with_argocd_manage_passes(self):
        """--argocd-resume-on-failure with --argocd-manage passes validation."""
        args = MockArgs(
            primary_context="primary-hub",
            secondary_context="secondary-hub",
            method="passive",
            old_hub_action="secondary",
            log_format="text",
            state_file=".state/switchover-state.json",
            decommission=False,
            argocd_manage=True,
            argocd_resume_on_failure=True,
        )

        InputValidator.validate_all_cli_args(args)

    def test_setup_include_decommission_rejects_validator_role(self):
        """--include-decommission is only valid for operator-capable setup roles."""
        args = MockArgs(
            primary_context="primary-hub",
            log_format="text",
            setup=True,
            admin_kubeconfig=".state/admin.kubeconfig",
            role="validator",
            include_decommission=True,
        )

        with pytest.raises(ValidationError) as exc_info:
            InputValidator.validate_all_cli_args(args)
        assert "include-decommission" in str(exc_info.value).lower()
        assert "role" in str(exc_info.value).lower()

    def test_include_decommission_requires_setup(self):
        """--include-decommission should be rejected outside setup mode."""
        args = MockArgs(
            primary_context="primary-hub",
            secondary_context="secondary-hub",
            method="passive",
            old_hub_action="secondary",
            log_format="text",
            include_decommission=True,
        )

        with pytest.raises(ValidationError) as exc_info:
            InputValidator.validate_all_cli_args(args)
        assert "include-decommission" in str(exc_info.value).lower()
        assert "setup" in str(exc_info.value).lower()

    def test_setup_include_decommission_allows_operator_role(self):
        """Operator-capable setup should accept --include-decommission."""
        args = MockArgs(
            primary_context="primary-hub",
            log_format="text",
            setup=True,
            admin_kubeconfig=".state/admin.kubeconfig",
            role="operator",
            include_decommission=True,
        )

        InputValidator.validate_all_cli_args(args)

    def test_setup_without_switchover_only_args_is_allowed(self):
        """Setup validation should not require method or old_hub_action."""
        args = MockArgs(
            primary_context="primary-hub",
            log_format="text",
            setup=True,
            admin_kubeconfig=".state/admin.kubeconfig",
            role="operator",
        )

        InputValidator.validate_all_cli_args(args)

    def test_argocd_manage_rejects_resume_only(self):
        """--argocd-manage cannot be combined with --argocd-resume-only."""
        args = MockArgs(
            primary_context="primary-hub",
            secondary_context="secondary-hub",
            method="passive",
            old_hub_action="secondary",
            log_format="text",
            state_file=".state/switchover-state.json",
            decommission=False,
            argocd_manage=True,
            argocd_resume_only=True,
        )

        with pytest.raises(ValidationError) as exc_info:
            InputValidator.validate_all_cli_args(args)
        assert "argocd-manage" in str(exc_info.value).lower()
        assert "argocd-resume-only" in str(exc_info.value).lower()

    # --- restore-only validation tests ---

    def test_restore_only_valid_args(self):
        """Test --restore-only with valid arguments passes validation."""
        args = MockArgs(
            primary_context=None,
            secondary_context="new-hub",
            method="full",
            old_hub_action=None,
            decommission=False,
            restore_only=True,
            log_format="text",
            state_file=None,
        )
        InputValidator.validate_all_cli_args(args)

    def test_restore_only_requires_secondary_context(self):
        """Test --restore-only requires --secondary-context."""
        args = MockArgs(
            primary_context=None,
            secondary_context=None,
            method="full",
            old_hub_action=None,
            decommission=False,
            restore_only=True,
        )
        with pytest.raises(ValidationError) as exc_info:
            InputValidator.validate_all_cli_args(args)
        assert "secondary-context" in str(exc_info.value).lower()

    def test_restore_only_forbids_primary_context(self):
        """Test --restore-only forbids --primary-context."""
        args = MockArgs(
            primary_context="old-hub",
            secondary_context="new-hub",
            method="full",
            old_hub_action=None,
            decommission=False,
            restore_only=True,
        )
        with pytest.raises(ValidationError) as exc_info:
            InputValidator.validate_all_cli_args(args)
        assert "primary-context" in str(exc_info.value).lower()

    def test_restore_only_forbids_passive_method(self):
        """Test --restore-only forbids --method passive."""
        args = MockArgs(
            primary_context=None,
            secondary_context="new-hub",
            method="passive",
            old_hub_action=None,
            decommission=False,
            restore_only=True,
        )
        with pytest.raises(ValidationError) as exc_info:
            InputValidator.validate_all_cli_args(args)
        assert "method" in str(exc_info.value).lower()

    def test_restore_only_forbids_old_hub_action(self):
        """Test --restore-only forbids --old-hub-action."""
        args = MockArgs(
            primary_context=None,
            secondary_context="new-hub",
            method="full",
            old_hub_action="secondary",
            decommission=False,
            restore_only=True,
        )
        with pytest.raises(ValidationError) as exc_info:
            InputValidator.validate_all_cli_args(args)
        assert "old-hub-action" in str(exc_info.value).lower()

    def test_restore_only_forbids_decommission(self):
        """Test --restore-only forbids --decommission."""
        args = MockArgs(
            primary_context=None,
            secondary_context="new-hub",
            method="full",
            old_hub_action=None,
            decommission=True,
            restore_only=True,
        )
        with pytest.raises(ValidationError) as exc_info:
            InputValidator.validate_all_cli_args(args)
        assert "decommission" in str(exc_info.value).lower()

    def test_restore_only_allows_validate_only(self):
        """Test --restore-only allows --validate-only."""
        args = MockArgs(
            primary_context=None,
            secondary_context="new-hub",
            method="full",
            old_hub_action=None,
            decommission=False,
            restore_only=True,
            validate_only=True,
            log_format="text",
            state_file=None,
        )
        InputValidator.validate_all_cli_args(args)

    def test_restore_only_allows_dry_run(self):
        """Test --restore-only allows --dry-run."""
        args = MockArgs(
            primary_context=None,
            secondary_context="new-hub",
            method="full",
            old_hub_action=None,
            decommission=False,
            restore_only=True,
            dry_run=True,
            log_format="text",
            state_file=None,
        )
        InputValidator.validate_all_cli_args(args)

    def test_restore_only_defaults_method_to_full(self):
        """Test --restore-only with no method defaults to full (None is acceptable)."""
        args = MockArgs(
            primary_context=None,
            secondary_context="new-hub",
            method=None,
            old_hub_action=None,
            decommission=False,
            restore_only=True,
            log_format="text",
            state_file=None,
        )
        InputValidator.validate_all_cli_args(args)

    def test_restore_only_method_full_explicit(self):
        """Test --restore-only accepts explicit --method full."""
        args = MockArgs(
            primary_context=None,
            secondary_context="new-hub",
            method="full",
            old_hub_action=None,
            decommission=False,
            restore_only=True,
            log_format="text",
            state_file=None,
        )
        InputValidator.validate_all_cli_args(args)

    def test_restore_only_forbids_setup(self):
        """Test --restore-only forbids --setup."""
        args = MockArgs(
            primary_context=None,
            secondary_context="new-hub",
            method="full",
            old_hub_action=None,
            decommission=False,
            restore_only=True,
            setup=True,
        )
        with pytest.raises(ValidationError):
            InputValidator.validate_all_cli_args(args)

    def test_restore_only_forbids_argocd_resume_only(self):
        """Test --restore-only forbids --argocd-resume-only."""
        args = MockArgs(
            primary_context=None,
            secondary_context="new-hub",
            method="full",
            old_hub_action=None,
            decommission=False,
            restore_only=True,
            argocd_resume_only=True,
        )
        with pytest.raises(ValidationError):
            InputValidator.validate_all_cli_args(args)

    def test_restore_only_allows_argocd_manage(self):
        """Test --restore-only allows --argocd-manage (pause on secondary before restore)."""
        args = MockArgs(
            primary_context=None,
            secondary_context="new-hub",
            method="full",
            old_hub_action=None,
            decommission=False,
            restore_only=True,
            argocd_manage=True,
        )
        InputValidator.validate_all_cli_args(args)  # Should not raise

    def test_validate_all_cli_args_rejects_invalid_secondary_context(self):
        """validate_all_cli_args must apply context validation to secondary_context."""
        args = MockArgs(
            primary_context="primary-hub",
            secondary_context="invalid context!",
            method="passive",
            old_hub_action="secondary",
            log_format="text",
            decommission=False,
        )
        with pytest.raises(ValidationError):
            InputValidator.validate_all_cli_args(args)

    def test_validate_all_cli_args_rejects_invalid_method_via_integration(self):
        """validate_all_cli_args must call validate_cli_method for invalid method values."""
        args = MockArgs(
            primary_context="primary-hub",
            secondary_context="secondary-hub",
            method="invalid-method",
            old_hub_action="secondary",
            log_format="text",
            decommission=False,
        )
        with pytest.raises(ValidationError):
            InputValidator.validate_all_cli_args(args)

    def test_validate_all_cli_args_rejects_invalid_activation_method_via_integration(self):
        """validate_all_cli_args must call validate_cli_activation_method for invalid values."""
        args = MockArgs(
            primary_context="primary-hub",
            secondary_context="secondary-hub",
            method="passive",
            activation_method="bogus-activation",
            old_hub_action="secondary",
            log_format="text",
            decommission=False,
        )
        with pytest.raises(ValidationError):
            InputValidator.validate_all_cli_args(args)

    def test_validate_all_cli_args_rejects_invalid_old_hub_action_via_integration(self):
        """validate_all_cli_args must call validate_cli_old_hub_action for invalid values."""
        args = MockArgs(
            primary_context="primary-hub",
            secondary_context="secondary-hub",
            method="passive",
            old_hub_action="bogus-action",
            log_format="text",
            decommission=False,
        )
        with pytest.raises(ValidationError):
            InputValidator.validate_all_cli_args(args)

    def test_validate_all_cli_args_rejects_invalid_log_format_via_integration(self):
        """validate_all_cli_args must call validate_cli_log_format for invalid values."""
        args = MockArgs(
            primary_context="primary-hub",
            secondary_context="secondary-hub",
            method="passive",
            old_hub_action="secondary",
            log_format="bogus-format",
            decommission=False,
        )
        with pytest.raises(ValidationError):
            InputValidator.validate_all_cli_args(args)

    def test_validate_all_cli_args_rejects_unsafe_state_file_via_integration(self):
        """validate_all_cli_args must call validate_safe_filesystem_path for state_file."""
        args = MockArgs(
            primary_context="primary-hub",
            secondary_context="secondary-hub",
            method="passive",
            old_hub_action="secondary",
            log_format="text",
            state_file="../../../etc/passwd",
            decommission=False,
        )
        with pytest.raises(SecurityValidationError):
            InputValidator.validate_all_cli_args(args)

    def test_validate_all_cli_args_allows_restore_activation_with_passive_method(self):
        """passive + restore is a valid activation combination and must not raise."""
        args = MockArgs(
            primary_context="primary-hub",
            secondary_context="secondary-hub",
            method="passive",
            activation_method="restore",
            old_hub_action="secondary",
            log_format="text",
            decommission=False,
        )
        InputValidator.validate_all_cli_args(args)

    def test_validate_all_cli_args_allows_disable_observability_with_secondary_old_hub_action(self):
        """disable_observability_on_secondary with old_hub_action=secondary must not raise."""
        args = MockArgs(
            primary_context="primary-hub",
            secondary_context="secondary-hub",
            method="passive",
            old_hub_action="secondary",
            disable_observability_on_secondary=True,
            log_format="text",
            decommission=False,
        )
        InputValidator.validate_all_cli_args(args)

    def test_validate_all_cli_args_allows_valid_token_duration_in_setup_mode(self):
        """A correctly formatted token-duration must not raise in setup mode."""
        args = MockArgs(
            setup=True,
            admin_kubeconfig="./config/kubeconfig",
            token_duration="48h",
        )
        InputValidator.validate_all_cli_args(args)

    def test_validate_all_cli_args_rejects_non_interactive_without_decommission(self):
        """--non-interactive is only valid with --decommission; without it must raise."""
        args = MockArgs(
            primary_context="primary-hub",
            secondary_context="secondary-hub",
            method="passive",
            old_hub_action="secondary",
            non_interactive=True,
            decommission=False,
        )
        with pytest.raises(ValidationError):
            InputValidator.validate_all_cli_args(args)

    def test_validate_all_cli_args_setup_rejects_falsy_admin_kubeconfig(self):
        """--setup mode must raise when admin_kubeconfig is falsy (None or empty).
        The error must come from the required-field guard, not from path validation."""
        args = MockArgs(
            setup=True,
            admin_kubeconfig=None,
        )
        with pytest.raises(ValidationError, match="admin-kubeconfig is required"):
            InputValidator.validate_all_cli_args(args)

    def test_validate_all_cli_args_setup_rejects_invalid_role(self):
        """--setup mode must raise when --role is not one of operator, validator, both."""
        args = MockArgs(
            setup=True,
            admin_kubeconfig="./config/kubeconfig",
            role="invalid-role",
        )
        with pytest.raises(ValidationError):
            InputValidator.validate_all_cli_args(args)

    def test_validate_all_cli_args_setup_without_include_decommission_and_validator_role_passes(self):
        """setup mode with role=validator but no include_decommission attr must not raise the
        include-decommission error (getattr default must be False, not True)."""
        args = MockArgs(
            setup=True,
            admin_kubeconfig="./config/kubeconfig",
            role="validator",
        )
        InputValidator.validate_all_cli_args(args)  # must not raise

    def test_validate_all_cli_args_setup_rejects_invalid_token_duration(self):
        """--setup mode must raise when --token-duration format is invalid."""
        args = MockArgs(
            setup=True,
            admin_kubeconfig="./config/kubeconfig",
            token_duration="bad-format",
        )
        with pytest.raises(ValidationError):
            InputValidator.validate_all_cli_args(args)

    def test_validate_all_cli_args_setup_rejects_unsafe_output_dir(self):
        """--setup mode must raise SecurityValidationError when --output-dir traverses outside cwd."""
        args = MockArgs(
            setup=True,
            admin_kubeconfig="./config/kubeconfig",
            output_dir="../../../tmp/output",
        )
        with pytest.raises(SecurityValidationError):
            InputValidator.validate_all_cli_args(args)


class TestDistinctHubIdentityValidation:
    """Test the pure normal-flow physical hub identity decision."""

    @pytest.mark.parametrize(
        ("hub_identities", "message"),
        [
            (
                None,
                "Unable to verify the primary hub physical identity from the live kube-system Namespace UID. "
                "Refusing the normal two-hub switchover.",
            ),
            (
                {"primary": "not-a-mapping", "secondary": {"cluster_uid": "secondary-uid"}},
                "Unable to verify the primary hub physical identity from the live kube-system Namespace UID. "
                "Refusing the normal two-hub switchover.",
            ),
            (
                {"primary": {"cluster_uid": "primary-uid"}, "secondary": "not-a-mapping"},
                "Unable to verify the secondary hub physical identity from the live kube-system Namespace UID. "
                "Refusing the normal two-hub switchover.",
            ),
            (
                {"primary": {}, "secondary": {"cluster_uid": "secondary-uid"}},
                "Unable to verify the primary hub physical identity from the live kube-system Namespace UID. "
                "Refusing the normal two-hub switchover.",
            ),
            (
                {"primary": {"cluster_uid": "primary-uid"}, "secondary": {}},
                "Unable to verify the secondary hub physical identity from the live kube-system Namespace UID. "
                "Refusing the normal two-hub switchover.",
            ),
            (
                {"primary": {"cluster_uid": 1}, "secondary": {"cluster_uid": "secondary-uid"}},
                "Unable to verify the primary hub physical identity from the live kube-system Namespace UID. "
                "Refusing the normal two-hub switchover.",
            ),
            (
                {"primary": {"cluster_uid": "primary-uid"}, "secondary": {"cluster_uid": 2}},
                "Unable to verify the secondary hub physical identity from the live kube-system Namespace UID. "
                "Refusing the normal two-hub switchover.",
            ),
            (
                {"primary": {"cluster_uid": ""}, "secondary": {"cluster_uid": "secondary-uid"}},
                "Unable to verify the primary hub physical identity from the live kube-system Namespace UID. "
                "Refusing the normal two-hub switchover.",
            ),
            (
                {"primary": {"cluster_uid": "primary-uid"}, "secondary": {"cluster_uid": ""}},
                "Unable to verify the secondary hub physical identity from the live kube-system Namespace UID. "
                "Refusing the normal two-hub switchover.",
            ),
            (
                {"primary": {"cluster_uid": " \t"}, "secondary": {"cluster_uid": "secondary-uid"}},
                "Unable to verify the primary hub physical identity from the live kube-system Namespace UID. "
                "Refusing the normal two-hub switchover.",
            ),
            (
                {"primary": {"cluster_uid": "primary-uid"}, "secondary": {"cluster_uid": "\n"}},
                "Unable to verify the secondary hub physical identity from the live kube-system Namespace UID. "
                "Refusing the normal two-hub switchover.",
            ),
        ],
    )
    def test_validate_distinct_hub_identities_rejects_unverifiable_role(self, hub_identities, message):
        """Each missing or malformed role UID must fail with its stable role-specific message."""
        with pytest.raises(ValidationError) as exc_info:
            validation.validate_distinct_hub_identities(hub_identities)

        assert str(exc_info.value) == message

    def test_validate_distinct_hub_identities_rejects_same_uid(self):
        """Trimmed matching physical identities must be refused."""
        with pytest.raises(ValidationError) as exc_info:
            validation.validate_distinct_hub_identities(
                {
                    "primary": {"cluster_uid": "physical-uid"},
                    "secondary": {"cluster_uid": " physical-uid\t"},
                }
            )

        assert str(exc_info.value) == (
            "Primary and secondary hubs resolve to the same physical Kubernetes cluster. "
            "Refusing the normal two-hub switchover."
        )

    def test_validate_distinct_hub_identities_rejects_same_uid_despite_force_or_reset_controls(self):
        """Unrelated force or reset controls cannot bypass the physical identity predicate."""
        with pytest.raises(ValidationError) as exc_info:
            validation.validate_distinct_hub_identities(
                {
                    "primary": {"cluster_uid": "physical-uid"},
                    "secondary": {"cluster_uid": "physical-uid"},
                    "force": True,
                    "reset_from": "preflight",
                }
            )

        assert str(exc_info.value) == (
            "Primary and secondary hubs resolve to the same physical Kubernetes cluster. "
            "Refusing the normal two-hub switchover."
        )

    def test_validate_distinct_hub_identities_accepts_distinct_uids(self):
        """Distinct non-empty UIDs pass after surrounding whitespace is removed."""
        assert (
            validation.validate_distinct_hub_identities(
                {
                    "primary": {"cluster_uid": " primary-uid "},
                    "secondary": {"cluster_uid": "secondary-uid\n"},
                }
            )
            is None
        )


class TestKubernetesResourceValidation:
    """Test Kubernetes resource name validation."""

    def test_valid_kubernetes_names(self):
        """Test valid Kubernetes resource names."""
        valid_names = [
            "my-pod",
            "my-pod-123",
            "my.pod.name",
            "my-pod-name",
            "a",  # single letter
            "1",  # single digit (valid per DNS-1123 subdomain)
            "123pod",  # starts with digit (valid per DNS-1123 subdomain)
            "a" + "b" * 252,  # max length (253 chars, starts with letter)
        ]

        for name in valid_names:
            InputValidator.validate_kubernetes_name(name)

    def test_invalid_kubernetes_names(self):
        """Test invalid Kubernetes resource names."""
        invalid_names = [
            "",  # empty
            "My-Pod",  # uppercase
            "my pod",  # space
            "my@pod",  # invalid character
            # Note: "123pod" is valid per DNS-1123 subdomain rules (can start with alphanumeric)
            "my-pod-",  # ends with hyphen
            "a" * 254,  # too long
            "my..pod",  # consecutive dots
            "-my-pod",  # starts with hyphen
        ]

        for name in invalid_names:
            with pytest.raises(ValidationError):
                InputValidator.validate_kubernetes_name(name)

    def test_valid_namespaces(self):
        """Test valid Kubernetes namespace names."""
        valid_namespaces = [
            "default",
            "kube-system",
            "my-namespace",
            "my-namespace-123",
            "123namespace",  # starts with digit (DNS-1123 label)
            "9-team",
            "0",
            "1a",
            "a",  # single letter
            "a" + "b" * 62,  # max length (63 chars, starts with letter)
            "9" + "0" * 62,  # max length (63 chars, starts with digit)
        ]

        for namespace in valid_namespaces:
            InputValidator.validate_kubernetes_namespace(namespace)

    def test_invalid_namespaces(self):
        """Test invalid Kubernetes namespace names."""
        invalid_namespaces = [
            "",  # empty
            "My-Namespace",  # uppercase
            "my namespace",  # space
            "my@namespace",  # invalid character
            "my-namespace-",  # ends with hyphen
            "a" * 64,  # too long
            "my..namespace",  # consecutive dots
            "bad.ns",  # contains dot
            "-my-namespace",  # starts with hyphen
            "9-team\n",  # trailing newline
            "a-team\n",  # trailing newline
        ]

        for namespace in invalid_namespaces:
            with pytest.raises(ValidationError):
                InputValidator.validate_kubernetes_namespace(namespace)

    def test_valid_label_keys(self):
        """Test valid Kubernetes label keys."""
        valid_keys = [
            "app",
            "app.kubernetes.io/name",
            "my-label",
            "my-label-123",
            "a",  # single letter
            "a" + "b" * 62,  # max length (63 chars, starts with letter)
            # Per K8s spec, uppercase and starting with digits ARE valid
            "My-Label",
            "MY_LABEL",
            "123label",
            "1",
        ]

        for key in valid_keys:
            InputValidator.validate_kubernetes_label_key(key)

    def test_invalid_label_keys(self):
        """Test invalid Kubernetes label keys."""
        # Note: Per K8s spec, label keys CAN contain uppercase and CAN start with digits
        # Only the following are truly invalid:
        invalid_keys = [
            "",  # empty
            "my label",  # space
            "my@label",  # invalid character
            "my-label-",  # ends with hyphen
            "a" * 64,  # too long
            "-my-label",  # starts with hyphen
            "_my-label",  # starts with underscore
            "my-label_",  # ends with underscore
            ".my-label",  # starts with dot
            "my-label.",  # ends with dot
        ]

        for key in invalid_keys:
            with pytest.raises(ValidationError):
                InputValidator.validate_kubernetes_label_key(key)

    def test_valid_label_values(self):
        """Test valid Kubernetes label values."""
        valid_values = [
            "",  # empty string is valid per K8s spec
            "value",
            "my-value",
            "my-value-123",
            "a",  # single character
            "a" + "b" * 62,  # max length (63 chars)
            # Per K8s spec, uppercase and starting with digits ARE valid
            "My-Value",
            "MY_VALUE",
            "123value",
            "1",
        ]

        for value in valid_values:
            InputValidator.validate_kubernetes_label_value(value)

    def test_invalid_label_values(self):
        """Test invalid Kubernetes label values."""
        # Note: Per K8s spec, label values CAN contain uppercase
        # Only the following are truly invalid:
        invalid_values = [
            "my value",  # space
            "my@value",  # invalid character
            "-my-value",  # starts with hyphen
            "my-value-",  # ends with hyphen
            "a" * 64,  # too long
            "_my-value",  # starts with underscore
            "my-value_",  # ends with underscore
            ".my-value",  # starts with dot
            "my-value.",  # ends with dot
        ]

        for value in invalid_values:
            with pytest.raises(ValidationError):
                InputValidator.validate_kubernetes_label_value(value)

    def test_label_value_none_raises(self):
        """Test that None label value raises ValidationError."""
        with pytest.raises(ValidationError):
            InputValidator.validate_kubernetes_label_value(None)


class TestFilesystemValidation:
    """Test filesystem path validation."""

    def test_valid_filesystem_paths(self):
        """Test valid filesystem paths."""
        valid_paths = [
            "state-file.json",
            ".state/switchover-state.json",
            "relative/path/to/file",
            "/tmp",
            "/tmp/valid-file",
            "/var",
            "/var/log/app.log",
            "my_file_123.txt",
        ]

        for path in valid_paths:
            InputValidator.validate_safe_filesystem_path(path, "test")

    def test_invalid_filesystem_paths(self):
        """Test invalid filesystem paths."""
        invalid_paths = [
            ("../malicious", "path traversal"),
            ("~/home/user", "home directory"),
            ("$HOME/file", "environment variable"),
            ("{malicious}", "curly braces"),
            ("file|command", "pipe"),
            ("file&command", "ampersand"),
            ("file;command", "semicolon"),
            ("<script>", "angle bracket"),
            ("`command`", "backtick"),
            ("/etc/passwd", "absolute path outside allowed"),
            ("/root/.ssh", "absolute path outside allowed"),
        ]

        for path, reason in invalid_paths:
            with pytest.raises(SecurityValidationError):
                InputValidator.validate_safe_filesystem_path(path, "test")

    def test_empty_filesystem_path(self):
        """Test empty filesystem path."""
        with pytest.raises(ValidationError):
            InputValidator.validate_safe_filesystem_path("", "test")

    def test_rejects_missing_path_under_existing_file(self, tmp_path):
        """Test missing absolute paths cannot use an existing file as an anchor."""
        file_anchor = tmp_path / "state-file"
        file_anchor.write_text("not a directory", encoding="utf-8")

        with pytest.raises(SecurityValidationError, match="non-directory ancestor"):
            InputValidator.validate_safe_filesystem_path(str(file_anchor / "missing" / "state.json"), "test")


class TestStringValidation:
    """Test string validation utilities."""

    def test_valid_non_empty_strings(self):
        """Test valid non-empty strings."""
        valid_strings = [
            "valid",
            "valid string",
            "123",
            "a" * 100,
        ]

        for string in valid_strings:
            InputValidator.validate_non_empty_string(string, "test")

    def test_invalid_non_empty_strings(self):
        """Test invalid non-empty strings."""
        invalid_strings = [
            "",
            "   ",
            "\t",
            "\n",
            " \t\n ",
        ]

        for string in invalid_strings:
            with pytest.raises(ValidationError):
                InputValidator.validate_non_empty_string(string, "test")


class TestSanitization:
    """Test sanitization utilities."""

    def test_sanitize_context_identifier(self):
        """Test context identifier sanitization."""
        test_cases = [
            ("normal-context", "normal-context"),
            ("my.context-123", "my.context-123"),
            ("my context with spaces", "my_context_with_spaces"),
            ("my@context!with@special!chars", "my_context_with_special_chars"),
            ("", "unknown"),
            ("My-Context", "My-Context"),
            ("context/with/slashes", "context_with_slashes"),
        ]

        for input_str, expected in test_cases:
            result = InputValidator.sanitize_context_identifier(input_str)
            assert result == expected, f"Expected '{expected}', got '{result}' for input '{input_str}'"


class TestErrorHandling:
    """Test error handling and exception types."""

    def test_validation_error_inheritance(self):
        """Test that ValidationError inherits from ConfigurationError."""
        assert issubclass(ValidationError, ConfigurationError)
        assert issubclass(SecurityValidationError, ValidationError)
        assert issubclass(SecurityValidationError, ConfigurationError)

    def test_validation_error_messages(self):
        """Test that validation errors have descriptive messages."""
        try:
            InputValidator.validate_context_name("invalid context!")
        except ValidationError as e:
            assert "invalid context!" in str(e).lower()
            assert "alphanumeric" in str(e).lower()

        try:
            InputValidator.validate_safe_filesystem_path("../malicious", "state-file")
        except SecurityValidationError as e:
            assert "security" in str(e).lower()
            assert "path traversal" in str(e).lower()


if __name__ == "__main__":
    pytest.main([__file__, "-v", "--tb=short"])


class TestAcknowledgeObservabilityNotMigratedFlag:
    """C5: the acknowledgement is only meaningful where a destination hub exists
    and the old hub is actually being torn down."""

    @staticmethod
    def _args(**overrides):
        base = dict(
            primary_context="primary-hub",
            secondary_context="secondary-hub",
            method="passive",
            activation_method="patch",
            old_hub_action="decommission",
            log_format="text",
            state_file=".state/switchover-state.json",
            decommission=False,
            setup=False,
            restore_only=False,
            validate_only=False,
            acknowledge_observability_not_migrated=True,
        )
        base.update(overrides)
        return MockArgs(**base)

    def test_accepted_for_an_integrated_decommission(self):
        InputValidator.validate_all_cli_args(self._args())

    @pytest.mark.parametrize("old_hub_action", ["secondary", "none"])
    def test_rejected_for_any_other_old_hub_action(self, old_hub_action):
        with pytest.raises(ValidationError) as excinfo:
            InputValidator.validate_all_cli_args(self._args(old_hub_action=old_hub_action))
        assert "--acknowledge-observability-not-migrated" in str(excinfo.value)
        assert "--old-hub-action decommission" in str(excinfo.value)

    def test_rejected_for_standalone_decommission_which_has_no_destination(self):
        with pytest.raises(ValidationError) as excinfo:
            InputValidator.validate_all_cli_args(self._args(decommission=True))
        assert "--decommission" in str(excinfo.value)

    def test_rejected_in_validate_only_mode(self):
        with pytest.raises(ValidationError) as excinfo:
            InputValidator.validate_all_cli_args(self._args(validate_only=True))
        assert "--validate-only" in str(excinfo.value)

    def test_rejected_with_setup(self):
        """``--setup`` bootstraps prerequisites and never evaluates the gate."""
        with pytest.raises(ValidationError) as excinfo:
            InputValidator.validate_all_cli_args(self._args(setup=True))
        assert "--acknowledge-observability-not-migrated" in str(excinfo.value)
        assert "--setup" in str(excinfo.value)

    def test_rejected_with_argocd_resume_only(self):
        """``--argocd-resume-only`` resumes Argo CD and tears nothing down."""
        with pytest.raises(ValidationError) as excinfo:
            InputValidator.validate_all_cli_args(self._args(argocd_resume_only=True))
        assert "--acknowledge-observability-not-migrated" in str(excinfo.value)
        assert "--argocd-resume-only" in str(excinfo.value)

    def test_rejected_with_restore_only(self):
        with pytest.raises(ValidationError) as excinfo:
            InputValidator.validate_all_cli_args(
                self._args(restore_only=True, primary_context=None, method="full", old_hub_action=None)
            )
        assert "--acknowledge-observability-not-migrated" in str(excinfo.value)

    def test_absent_flag_constrains_nothing(self):
        InputValidator.validate_all_cli_args(
            self._args(acknowledge_observability_not_migrated=False, old_hub_action="secondary")
        )


_RUN_ID = "3f2c8e1a-0b4d-4c6e-9a7f-1d2e3f4a5b6c"
_OPERATION_ID = "9b8a7c6d-5e4f-4a3b-8c2d-1e0f9a8b7c6d"


def _switchover_args(**overrides):
    base = dict(
        primary_context="primary-hub",
        secondary_context="secondary-hub",
        method="passive",
        activation_method="patch",
        old_hub_action="secondary",
        log_format="text",
        state_file=".state/switchover-state.json",
        decommission=False,
        setup=False,
        restore_only=False,
        validate_only=False,
        argocd_resume_only=False,
    )
    base.update(overrides)
    return MockArgs(**base)


class TestManagedClusterExpectationWaiverInputs:
    """Plan Task 6: the waiver needs the flag, a scope and a non-empty actor and reason."""

    @staticmethod
    def _args(**overrides):
        waiver = dict(
            skip_managed_cluster_expectations=True,
            managed_cluster_expectation_waiver_scope="activation",
            managed_cluster_expectation_waiver_actor="operator@example.com",
            managed_cluster_expectation_waiver_reason="the primary inventory is stale",
            managed_cluster_expectation_waiver_request_id=None,
        )
        waiver.update(overrides)
        return _switchover_args(**waiver)

    def _reject(self, args):
        with pytest.raises(ValidationError) as excinfo:
            InputValidator.validate_all_cli_args(args)
        return str(excinfo.value)

    @pytest.mark.parametrize("scope", ["activation", "post_activation", "both"])
    def test_complete_waiver_is_accepted_and_exposed(self, scope):
        args = self._args(managed_cluster_expectation_waiver_scope=scope)
        InputValidator.validate_all_cli_args(args)
        assert validation.managed_cluster_expectation_waiver_request(args) == {
            "scope": scope,
            "actor": "operator@example.com",
            "reason": "the primary inventory is stale",
            "request_id": None,
        }

    def test_request_id_is_optional_and_carried(self):
        args = self._args(managed_cluster_expectation_waiver_request_id="CHG-42")
        InputValidator.validate_all_cli_args(args)
        assert validation.managed_cluster_expectation_waiver_request(args)["request_id"] == "CHG-42"

    def test_absent_waiver_is_not_requested(self):
        args = _switchover_args()
        InputValidator.validate_all_cli_args(args)
        assert validation.managed_cluster_expectation_waiver_request(args) is None

    @pytest.mark.parametrize(
        "overrides",
        [
            {"managed_cluster_expectation_waiver_scope": None},
            {"managed_cluster_expectation_waiver_scope": "teardown"},
            {"managed_cluster_expectation_waiver_actor": None},
            {"managed_cluster_expectation_waiver_actor": ""},
            {"managed_cluster_expectation_waiver_reason": None},
            {"managed_cluster_expectation_waiver_reason": ""},
            {"managed_cluster_expectation_waiver_request_id": ""},
        ],
    )
    def test_incomplete_waiver_is_malformed(self, overrides):
        message = self._reject(self._args(**overrides))
        assert message.startswith("malformed_waiver:")
        assert "--skip-managed-cluster-expectations" in message

    @pytest.mark.parametrize(
        "field, value",
        [
            ("managed_cluster_expectation_waiver_scope", "both"),
            ("managed_cluster_expectation_waiver_actor", "operator@example.com"),
            ("managed_cluster_expectation_waiver_reason", "stale"),
            ("managed_cluster_expectation_waiver_request_id", "CHG-1"),
        ],
    )
    def test_waiver_details_without_the_flag_are_rejected(self, field, value):
        message = self._reject(_switchover_args(**{field: value}))
        assert message.startswith("malformed_waiver:")
        assert "require --skip-managed-cluster-expectations" in message

    @pytest.mark.parametrize(
        "overrides, mode",
        [
            ({"decommission": True, "secondary_context": None}, "--decommission"),
            ({"setup": True, "admin_kubeconfig": "./admin.kubeconfig"}, "--setup"),
            ({"argocd_resume_only": True}, "--argocd-resume-only"),
            ({"validate_only": True}, "--validate-only"),
        ],
    )
    def test_waiver_is_rejected_where_no_expectation_is_evaluated(self, overrides, mode):
        message = self._reject(self._args(**overrides))
        assert message.startswith("waiver_not_applicable:")
        assert mode in message

    @pytest.mark.parametrize("scope", ["activation", "post_activation", "both"])
    def test_restore_only_has_no_names_to_waive(self, scope):
        args = self._args(
            restore_only=True,
            primary_context=None,
            method="full",
            old_hub_action=None,
            managed_cluster_expectation_waiver_scope=scope,
        )
        message = self._reject(args)
        assert message.startswith("waiver_expected_names_empty:")

    @pytest.mark.parametrize("value", ["false", "true", 1, None])
    def test_skip_flag_must_be_a_real_boolean(self, value):
        """Review finding 3: a non-boolean enabling field is malformed, never truthy or falsy."""
        message = self._reject(self._args(skip_managed_cluster_expectations=value))
        assert message.startswith("malformed_waiver:")
        assert "must be a boolean" in message

    def test_waiver_is_independent_of_an_explicit_minimum(self):
        InputValidator.validate_all_cli_args(self._args(min_managed_clusters=0))


class TestMigrationCleanupRepairInputs:
    """Plan Task 6: cleanup repair is accepted only as a complete acknowledgement request."""

    @staticmethod
    def _args(**overrides):
        repair = dict(
            repair_migration_cleanup=True,
            cleanup_repair_actor="operator@example.com",
            cleanup_repair_reason="the Restore was deleted by this run",
            cleanup_repair_evidence=["audit-log:restore-delete"],
            cleanup_repair_run_id=_RUN_ID,
            cleanup_repair_operation_id=_OPERATION_ID,
        )
        repair.update(overrides)
        return _switchover_args(**repair)

    def _reject(self, args):
        with pytest.raises(ValidationError) as excinfo:
            InputValidator.validate_all_cli_args(args)
        return str(excinfo.value)

    def test_complete_repair_is_accepted_and_exposed(self):
        args = self._args(cleanup_repair_evidence=["audit-log:restore-delete", "oc get restore"])
        InputValidator.validate_all_cli_args(args)
        assert validation.migration_cleanup_repair_request(args) == {
            "actor": "operator@example.com",
            "reason": "the Restore was deleted by this run",
            "run_id": _RUN_ID,
            "operation_id": _OPERATION_ID,
            "inspected_evidence": ["audit-log:restore-delete", "oc get restore"],
        }

    def test_repair_is_accepted_for_restore_only(self):
        InputValidator.validate_all_cli_args(
            self._args(restore_only=True, primary_context=None, method="full", old_hub_action=None)
        )

    def test_absent_repair_is_not_requested(self):
        args = _switchover_args()
        InputValidator.validate_all_cli_args(args)
        assert validation.migration_cleanup_repair_request(args) is None

    @pytest.mark.parametrize(
        "overrides",
        [
            {"cleanup_repair_actor": None},
            {"cleanup_repair_actor": ""},
            {"cleanup_repair_reason": None},
            {"cleanup_repair_evidence": None},
            {"cleanup_repair_evidence": []},
            {"cleanup_repair_evidence": ["audit-log", ""]},
            {"cleanup_repair_run_id": None},
            {"cleanup_repair_run_id": "run-1"},
            {"cleanup_repair_operation_id": None},
            {"cleanup_repair_operation_id": "not-a-uuid"},
        ],
    )
    def test_incomplete_repair_is_malformed(self, overrides):
        message = self._reject(self._args(**overrides))
        assert message.startswith("malformed_repair:")
        assert "--repair-migration-cleanup" in message

    @pytest.mark.parametrize("value", ["false", "true", 1, None])
    def test_repair_flag_must_be_a_real_boolean(self, value):
        message = self._reject(self._args(repair_migration_cleanup=value))
        assert message.startswith("malformed_repair:")
        assert "must be a boolean" in message

    def test_flag_alone_is_malformed(self):
        args = _switchover_args(repair_migration_cleanup=True)
        assert self._reject(args).startswith("malformed_repair:")

    @pytest.mark.parametrize(
        "field, value",
        [
            ("cleanup_repair_actor", "operator@example.com"),
            ("cleanup_repair_reason", "deleted"),
            ("cleanup_repair_evidence", ["audit-log"]),
            ("cleanup_repair_run_id", _RUN_ID),
            ("cleanup_repair_operation_id", _OPERATION_ID),
        ],
    )
    def test_repair_details_without_the_flag_are_rejected(self, field, value):
        message = self._reject(_switchover_args(**{field: value}))
        assert message.startswith("malformed_repair:")
        assert "require --repair-migration-cleanup" in message

    @pytest.mark.parametrize(
        "overrides, mode",
        [
            ({"decommission": True, "secondary_context": None}, "--decommission"),
            ({"setup": True, "admin_kubeconfig": "./admin.kubeconfig"}, "--setup"),
            ({"argocd_resume_only": True}, "--argocd-resume-only"),
            ({"validate_only": True}, "--validate-only"),
        ],
    )
    def test_repair_is_rejected_where_no_cleanup_runs(self, overrides, mode):
        message = self._reject(self._args(**overrides))
        assert message.startswith("repair_not_applicable:")
        assert mode in message


class TestStateAndReportCollisionValidation:
    """Tests for #453 state-file vs report-dir collision rejection across CLI modes."""

    @pytest.mark.parametrize(
        ("mode_overrides", "filename"),
        [
            ({}, "switchover-report.json"),
            ({"dry_run": True}, "switchover-report.json"),
            ({"validate_only": True}, "preflight-report.json"),
            ({"decommission": True, "secondary_context": None}, "decommission-report.json"),
            ({"restore_only": True, "primary_context": None, "method": "full"}, "restore-only-report.json"),
        ],
        ids=["execute", "dry-run", "validate-only", "decommission", "restore-only"],
    )
    @pytest.mark.parametrize("alias", ["same-path", "hardlink", "symlink", "ancestor"])
    def test_validate_all_cli_args_rejects_report_checkpoint_collisions(
        self, tmp_path, mode_overrides, filename, alias
    ):
        report_dir = tmp_path / "reports"
        report_dir.mkdir()
        target = report_dir / filename
        if alias == "same-path":
            state_file = target
        elif alias == "hardlink":
            state_file = tmp_path / "state.json"
            state_file.write_text("{}", encoding="utf-8")
            target.hardlink_to(state_file)
        elif alias == "symlink":
            state_file = tmp_path / "state.json"
            state_file.write_text("{}", encoding="utf-8")
            target.symlink_to(state_file)
        else:
            state_file = tmp_path / "state.json"
            report_dir = state_file / "reports"

        args = MockArgs(
            primary_context="primary-hub",
            secondary_context="secondary-hub",
            method="passive",
            old_hub_action="secondary",
            log_format="text",
            state_file=str(state_file),
            report_dir=str(report_dir),
            decommission=False,
            validate_only=False,
            restore_only=False,
            dry_run=False,
        )
        for key, value in mode_overrides.items():
            setattr(args, key, value)

        with pytest.raises(ValidationError, match="conflicts with the state file"):
            InputValidator.validate_all_cli_args(args)

    def test_validate_all_cli_args_allows_distinct_state_file_inside_report_dir(self, tmp_path):
        report_dir = tmp_path / "reports"
        report_dir.mkdir()
        args = MockArgs(
            primary_context="primary-hub",
            secondary_context="secondary-hub",
            method="passive",
            old_hub_action="secondary",
            log_format="text",
            state_file=str(report_dir / "state.json"),
            report_dir=str(report_dir),
            decommission=False,
        )
        InputValidator.validate_all_cli_args(args)

    def test_validate_all_cli_args_ignores_unselected_report_filename_collision(self, tmp_path):
        """Mode-scoped check rejects only the active operation's selected report filename."""
        report_dir = tmp_path / "reports"
        report_dir.mkdir()
        state_file = tmp_path / "state.json"
        state_file.write_text("{}", encoding="utf-8")
        (report_dir / "switchover-report.json").hardlink_to(state_file)

        args = MockArgs(
            primary_context="primary-hub",
            secondary_context="secondary-hub",
            method="passive",
            old_hub_action="secondary",
            log_format="text",
            state_file=str(state_file),
            report_dir=str(report_dir),
            validate_only=True,
            decommission=False,
            restore_only=False,
        )
        InputValidator.validate_all_cli_args(args)

        (report_dir / "preflight-report.json").hardlink_to(state_file)
        with pytest.raises(ValidationError, match="conflicts with the state file"):
            InputValidator.validate_all_cli_args(args)

    def test_validate_all_cli_args_skips_report_collision_for_setup_mode(self, tmp_path):
        """--setup writes no report artifact and must allow a colliding switchover-report.json."""
        report_dir = tmp_path / "reports"
        report_dir.mkdir()
        state_file = tmp_path / "state.json"
        state_file.write_text("{}", encoding="utf-8")
        (report_dir / "switchover-report.json").hardlink_to(state_file)

        args = MockArgs(
            setup=True,
            primary_context="primary-hub",
            secondary_context=None,
            admin_kubeconfig="/tmp/kubeconfig",
            role="operator",
            token_duration="24h",
            log_format="text",
            state_file=str(state_file),
            report_dir=str(report_dir),
            validate_only=False,
            decommission=False,
            restore_only=False,
            dry_run=False,
        )
        InputValidator.validate_all_cli_args(args)
