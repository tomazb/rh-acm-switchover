#!/usr/bin/env python3
"""
Input validation utilities for ACM switchover automation.

This module provides comprehensive validation for CLI arguments, Kubernetes
resource names, context names, and other external inputs to improve security
and reliability.

Features:
- Kubernetes resource name validation (DNS-1123 subdomain rules)
- Kubernetes namespace validation (DNS-1123 label rules)
- Kubernetes label validation
- Context name validation
- CLI argument validation
- Filesystem path validation
- Comprehensive error handling with descriptive messages
"""

import logging
import os
import re
from collections.abc import Mapping
from typing import Optional, Pattern, Sequence

from lib import path_safety
from lib.constants import (
    ARGOCD_RESUME_ON_FAILURE_CONFLICTS_RESUME_ONLY_MESSAGE,
    ARGOCD_RESUME_ON_FAILURE_CONFLICTS_VALIDATE_ONLY_MESSAGE,
    ARGOCD_RESUME_ON_FAILURE_REQUIRES_MANAGE_MESSAGE,
    TOKEN_DURATION_DEFAULT,
    VALIDATION_ACTIVATION_METHOD_CHOICES,
    VALIDATION_LOG_FORMAT_CHOICES,
    VALIDATION_METHOD_CHOICES,
    VALIDATION_OLD_HUB_ACTION_CHOICES,
    VALIDATION_SETUP_ROLE_CHOICES,
)
from lib.exceptions import SecurityValidationError, ValidationError
from lib.migration_evidence import MigrationEvidenceError
from lib.migration_journal import validate_repair_request, validate_waiver_request

logger = logging.getLogger("acm_switchover")

__all__ = [
    "InputValidator",
    "SecurityValidationError",
    "ValidationError",
    "managed_cluster_expectation_waiver_request",
    "migration_cleanup_repair_request",
    "validate_distinct_hub_identities",
]

# Kubernetes resource name validation patterns
# Based on Kubernetes naming conventions: https://kubernetes.io/docs/concepts/overview/working-with-objects/names/
# DNS-1123 subdomain format: contains only lowercase alphanumeric characters, '-' or '.',
# starts with an alphanumeric character, ends with an alphanumeric character
K8S_NAME_PATTERN: Pattern[str] = re.compile(r"^[a-z0-9]([-a-z0-9]*[a-z0-9])?(\.[a-z0-9]([-a-z0-9]*[a-z0-9])?)*$")
K8S_NAME_MAX_LENGTH = 253

# Kubernetes namespace validation pattern
# RFC 1123 / DNS-1123 label format: contains only lowercase alphanumeric characters or '-',
# starting and ending with a lowercase alphanumeric character (digits permitted).
K8S_NAMESPACE_PATTERN: Pattern[str] = re.compile(r"^[a-z0-9]([-a-z0-9]*[a-z0-9])?$")
K8S_NAMESPACE_MAX_LENGTH = 63

# Kubernetes label validation patterns
# Label keys: optional prefix and name, separated by a slash (/),
# where prefix must be a DNS subdomain and name must be a DNS label
K8S_LABEL_KEY_PATTERN: Pattern[str] = re.compile(
    r"^[a-zA-Z0-9]([a-zA-Z0-9-_.]*[a-zA-Z0-9])?$"
    r"|^[a-zA-Z0-9]([a-zA-Z0-9-_.]*[a-zA-Z0-9])?/[a-zA-Z0-9]([a-zA-Z0-9-_.]*[a-zA-Z0-9])?$"
)
K8S_LABEL_VALUE_PATTERN: Pattern[str] = re.compile(r"^[a-zA-Z0-9]([a-zA-Z0-9-_.]*[a-zA-Z0-9])?$")
K8S_LABEL_MAX_LENGTH = 63

# Context name validation pattern (more permissive than K8s names)
# Allows alphanumeric, hyphens, underscores, dots, forward slashes, and colons
# This accommodates default oc login contexts like 'admin/api-ci-aws' or 'default/api.example.com:6443/admin'
CONTEXT_NAME_PATTERN: Pattern[str] = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:\-/@]*[A-Za-z0-9]$|^[A-Za-z0-9]$")
CONTEXT_NAME_MAX_LENGTH = 128

_SAME_CONTEXT_MESSAGE = "Primary and secondary Kubernetes context names must differ for a normal two-hub switchover."
_SAME_PHYSICAL_HUB_MESSAGE = (
    "Primary and secondary hubs resolve to the same physical Kubernetes cluster. "
    "Refusing the normal two-hub switchover."
)
_UNVERIFIABLE_HUB_IDENTITY_MESSAGES = {
    "primary": (
        "Unable to verify the primary hub physical identity from the live kube-system Namespace UID. "
        "Refusing the normal two-hub switchover."
    ),
    "secondary": (
        "Unable to verify the secondary hub physical identity from the live kube-system Namespace UID. "
        "Refusing the normal two-hub switchover."
    ),
}


def validate_distinct_hub_identities(hub_identities: Mapping[str, object]) -> None:
    """Require distinct, non-empty physical cluster UIDs for both normal-flow hub roles."""
    if not isinstance(hub_identities, Mapping):
        raise ValidationError(_UNVERIFIABLE_HUB_IDENTITY_MESSAGES["primary"])

    cluster_uids: dict[str, str] = {}
    for role in ("primary", "secondary"):
        identity = hub_identities.get(role)
        if not isinstance(identity, Mapping):
            raise ValidationError(_UNVERIFIABLE_HUB_IDENTITY_MESSAGES[role])

        cluster_uid = identity.get("cluster_uid")
        if not isinstance(cluster_uid, str) or not (trimmed_cluster_uid := cluster_uid.strip()):
            raise ValidationError(_UNVERIFIABLE_HUB_IDENTITY_MESSAGES[role])

        cluster_uids[role] = trimmed_cluster_uid

    if cluster_uids["primary"] == cluster_uids["secondary"]:
        raise ValidationError(_SAME_PHYSICAL_HUB_MESSAGE)


# R4-04 plan Task 6: the operator inputs, as (request field, argparse destination).
_WAIVER_ARGS = (
    ("scope", "managed_cluster_expectation_waiver_scope"),
    ("actor", "managed_cluster_expectation_waiver_actor"),
    ("reason", "managed_cluster_expectation_waiver_reason"),
    ("request_id", "managed_cluster_expectation_waiver_request_id"),
)
_REPAIR_ARGS = (
    ("actor", "cleanup_repair_actor"),
    ("reason", "cleanup_repair_reason"),
    ("inspected_evidence", "cleanup_repair_evidence"),
    ("run_id", "cleanup_repair_run_id"),
    ("operation_id", "cleanup_repair_operation_id"),
)
_UNSET_INPUTS: tuple[object, ...] = (None, "", [])
_MALFORMED_WAIVER_MESSAGE = (
    "malformed_waiver: --skip-managed-cluster-expectations requires --managed-cluster-expectation-waiver-scope "
    "(activation, post_activation or both) and a non-empty --managed-cluster-expectation-waiver-actor and "
    "--managed-cluster-expectation-waiver-reason; --managed-cluster-expectation-waiver-request-id is optional "
    "but cannot be empty"
)
_MALFORMED_REPAIR_MESSAGE = (
    "malformed_repair: --repair-migration-cleanup requires a non-empty --cleanup-repair-actor and "
    "--cleanup-repair-reason, at least one --cleanup-repair-evidence reference (none empty), and a UUID "
    "--cleanup-repair-run-id and --cleanup-repair-operation-id"
)


def managed_cluster_expectation_waiver_request(args: object) -> Optional[dict]:
    """Return the validated expected-ManagedCluster waiver request, or None when none is requested.

    The request only asks for the name predicate to be waived; it never changes the
    recorded expectation and proves nothing until a phase journals it.
    """
    request = {field: getattr(args, dest, None) for field, dest in _WAIVER_ARGS}
    enabled = getattr(args, "skip_managed_cluster_expectations", False)
    if not isinstance(enabled, bool):
        raise ValidationError("malformed_waiver: --skip-managed-cluster-expectations must be a boolean")
    if not enabled:
        if any(value not in _UNSET_INPUTS for value in request.values()):
            raise ValidationError(
                "malformed_waiver: --managed-cluster-expectation-waiver-* options require "
                "--skip-managed-cluster-expectations"
            )
        return None
    try:
        return validate_waiver_request(request)
    except MigrationEvidenceError:
        raise ValidationError(_MALFORMED_WAIVER_MESSAGE) from None


def migration_cleanup_repair_request(args: object) -> Optional[dict]:
    """Return the validated cleanup-repair acknowledgement request, or None when none is requested.

    The request is accepted only as a complete set and is not evidence that any
    delete succeeded; the cleanup gate checks it against the journal and live state.
    """
    request = {field: getattr(args, dest, None) for field, dest in _REPAIR_ARGS}
    enabled = getattr(args, "repair_migration_cleanup", False)
    if not isinstance(enabled, bool):
        raise ValidationError("malformed_repair: --repair-migration-cleanup must be a boolean")
    if not enabled:
        if any(value not in _UNSET_INPUTS for value in request.values()):
            raise ValidationError("malformed_repair: --cleanup-repair-* options require --repair-migration-cleanup")
        return None
    try:
        return validate_repair_request(request)
    except MigrationEvidenceError:
        raise ValidationError(_MALFORMED_REPAIR_MESSAGE) from None


class InputValidator:
    """Comprehensive input validation for ACM switchover."""

    @staticmethod
    def validate_kubernetes_name(name: str, resource_type: str = "resource") -> None:
        """
        Validate Kubernetes resource name according to DNS-1123 subdomain rules.

        Args:
            name: The name to validate
            resource_type: Type of resource for error messages

        Raises:
            ValidationError: If name is invalid
        """
        if not name:
            raise ValidationError(f"{resource_type} name cannot be empty")

        if len(name) > K8S_NAME_MAX_LENGTH:
            raise ValidationError(
                f"{resource_type} name '{name}' exceeds maximum length of {K8S_NAME_MAX_LENGTH} characters"
            )

        if not K8S_NAME_PATTERN.match(name):
            raise ValidationError(
                f"Invalid {resource_type} name '{name}'. "
                f"Must consist of lowercase alphanumeric characters, '-', or '.', "
                f"must start and end with an alphanumeric character (DNS-1123 subdomain)"
            )

    @staticmethod
    def validate_kubernetes_namespace(namespace: str) -> None:
        """
        Validate Kubernetes namespace name according to DNS-1123 label rules.

        Args:
            namespace: The namespace to validate

        Raises:
            ValidationError: If namespace is invalid
        """
        if not isinstance(namespace, str) or not namespace:
            raise ValidationError("Namespace cannot be empty")

        if len(namespace) > K8S_NAMESPACE_MAX_LENGTH:
            raise ValidationError(
                f"Namespace '{namespace}' exceeds maximum length of {K8S_NAMESPACE_MAX_LENGTH} characters"
            )

        if not K8S_NAMESPACE_PATTERN.fullmatch(namespace):
            raise ValidationError(
                f"Invalid namespace '{namespace}'. "
                f"Must consist of lowercase alphanumeric characters or '-', "
                f"must start and end with an alphanumeric character (DNS-1123 label)"
            )

    @staticmethod
    def validate_kubernetes_label_key(key: str) -> None:
        """
        Validate Kubernetes label key.

        Args:
            key: The label key to validate

        Raises:
            ValidationError: If label key is invalid
        """
        if not key:
            raise ValidationError("Label key cannot be empty")

        if len(key) > K8S_LABEL_MAX_LENGTH:
            raise ValidationError(f"Label key '{key}' exceeds maximum length of {K8S_LABEL_MAX_LENGTH} characters")

        if not K8S_LABEL_KEY_PATTERN.match(key):
            raise ValidationError(
                f"Invalid label key '{key}'. "
                f"Must be an optional prefix and name, separated by a slash (/), "
                f"where prefix must be a DNS subdomain and name must be a DNS label"
            )

    @staticmethod
    def validate_kubernetes_label_value(value: str) -> None:
        """
        Validate Kubernetes label value.

        Args:
            value: The label value to validate

        Raises:
            ValidationError: If label value is invalid
        """
        # None is not allowed, but empty string is valid per K8s spec
        if value is None:
            raise ValidationError("Label value cannot be None")

        if len(value) > K8S_LABEL_MAX_LENGTH:
            raise ValidationError(f"Label value '{value}' exceeds maximum length of {K8S_LABEL_MAX_LENGTH} characters")

        # Empty string is valid, only check pattern for non-empty values
        if value and not K8S_LABEL_VALUE_PATTERN.match(value):
            raise ValidationError(
                f"Invalid label value '{value}'. "
                f"Must be 63 characters or less and must be empty or begin and end with an alphanumeric character"
            )

    @staticmethod
    def validate_context_name(context: str) -> None:
        """
        Validate Kubernetes context name.

        Args:
            context: The context name to validate

        Raises:
            ValidationError: If context name is invalid
        """
        if not context:
            raise ValidationError("Context name cannot be empty")

        if len(context) > CONTEXT_NAME_MAX_LENGTH:
            raise ValidationError(
                f"Context name '{context}' exceeds maximum length of {CONTEXT_NAME_MAX_LENGTH} characters"
            )

        if not CONTEXT_NAME_PATTERN.match(context):
            raise ValidationError(
                f"Invalid context name '{context}'. "
                f"Must consist of alphanumeric characters, '-', '_', '.', ':', '/', or '@', "
                f"and must start and end with an alphanumeric character"
            )

    @staticmethod
    def _validate_choice(value: str, valid_choices: Sequence[str], field_name: str) -> None:
        """Validate that a value is one of the allowed choices.

        Args:
            value: The value to validate
            valid_choices: List of valid choices
            field_name: Name of the field for error messages

        Raises:
            ValidationError: If value is not in valid_choices
        """
        if value not in valid_choices:
            raise ValidationError(f"Invalid {field_name} '{value}'. Must be one of: {', '.join(valid_choices)}")

    @staticmethod
    def validate_cli_method(method: str) -> None:
        """Validate CLI method argument."""
        InputValidator._validate_choice(method, VALIDATION_METHOD_CHOICES, "method")

    @staticmethod
    def validate_cli_old_hub_action(action: str) -> None:
        """Validate CLI old-hub-action argument."""
        InputValidator._validate_choice(action, VALIDATION_OLD_HUB_ACTION_CHOICES, "old-hub-action")

    @staticmethod
    def validate_cli_activation_method(method: str) -> None:
        """Validate CLI activation-method argument."""
        InputValidator._validate_choice(method, VALIDATION_ACTIVATION_METHOD_CHOICES, "activation-method")

    @staticmethod
    def validate_cli_log_format(log_format: str) -> None:
        """Validate CLI log format argument."""
        InputValidator._validate_choice(log_format, VALIDATION_LOG_FORMAT_CHOICES, "log format")

    @staticmethod
    def validate_non_empty_string(value: str, field_name: str) -> None:
        """
        Validate that a string is not empty or whitespace-only.

        Args:
            value: The string to validate
            field_name: Name of the field for error messages

        Raises:
            ValidationError: If string is empty or whitespace-only
        """
        if not value or not value.strip():
            raise ValidationError(f"{field_name} cannot be empty or whitespace-only")

    @staticmethod
    def validate_safe_filesystem_path(path: str, field_name: str) -> None:
        """
        Validate that a path is safe for filesystem operations.

        Args:
            path: The path to validate
            field_name: Name of the field for error messages

        Raises:
            SecurityValidationError: If path contains unsafe characters or patterns
            ValidationError: If path is empty
        """
        path_safety.validate_safe_filesystem_path(path, field_name)

    @staticmethod
    def sanitize_context_identifier(value: str) -> str:
        """
        Sanitize context string to be filesystem friendly.

        Args:
            value: The context string to sanitize

        Returns:
            Sanitized string safe for filesystem use
        """
        if not value:
            return "unknown"

        # Replace any character that's not alphanumeric, dot, underscore, or dash with underscore
        return re.sub(r"[^A-Za-z0-9._-]", "_", value)

    @staticmethod
    def validate_all_cli_args(args: object) -> None:  # noqa: C901
        """
        Validate all CLI arguments comprehensively.

        Args:
            args: Parsed CLI arguments object

        Raises:
            ValidationError: If any argument validation fails

        Note:
            TODO: This function still has high cyclomatic complexity.
            Consider refactoring into smaller validation functions grouped by
            argument type (contexts, methods, file paths, etc.) in a future PR
            focused on maintainability improvements.
        """
        # Validate required context arguments
        if hasattr(args, "primary_context") and args.primary_context:
            InputValidator.validate_context_name(args.primary_context)
            InputValidator.validate_non_empty_string(args.primary_context, "primary-context")

        if hasattr(args, "secondary_context") and args.secondary_context:
            InputValidator.validate_context_name(args.secondary_context)
            InputValidator.validate_non_empty_string(args.secondary_context, "secondary-context")

        # Validate method
        if hasattr(args, "method") and args.method:
            InputValidator.validate_cli_method(args.method)

        # Validate activation method
        if hasattr(args, "activation_method") and args.activation_method:
            InputValidator.validate_cli_activation_method(args.activation_method)

        # Validate old-hub-action
        if hasattr(args, "old_hub_action") and args.old_hub_action:
            InputValidator.validate_cli_old_hub_action(args.old_hub_action)

        # Validate log format
        if hasattr(args, "log_format") and args.log_format:
            InputValidator.validate_cli_log_format(args.log_format)

        # Validate state file path if provided
        if hasattr(args, "state_file") and args.state_file:
            InputValidator.validate_safe_filesystem_path(args.state_file, "state-file")

        # Validate report directory path if provided
        if hasattr(args, "report_dir") and args.report_dir:
            InputValidator.validate_safe_filesystem_path(args.report_dir, "report-dir")

        selected_report = path_safety.selected_report_filename(args)
        if (
            hasattr(args, "state_file")
            and args.state_file
            and hasattr(args, "report_dir")
            and args.report_dir
            and selected_report is not None
            and path_safety.report_destination_conflicts_with_state_file(
                os.path.join(args.report_dir, selected_report),
                args.state_file,
            )
        ):
            raise ValidationError(path_safety.REPORT_STATE_CONFLICT_MESSAGE)

        # Validate minimum managed cluster threshold
        if hasattr(args, "min_managed_clusters") and args.min_managed_clusters is not None:
            if not isinstance(args.min_managed_clusters, int):
                raise ValidationError("--min-managed-clusters must be an integer")
            if args.min_managed_clusters < 0:
                raise ValidationError("--min-managed-clusters must be a non-negative integer")

        is_decommission = hasattr(args, "decommission") and args.decommission
        is_setup = hasattr(args, "setup") and args.setup
        is_restore_only = hasattr(args, "restore_only") and args.restore_only
        has_argocd_manage = hasattr(args, "argocd_manage") and args.argocd_manage
        has_argocd_resume_only = hasattr(args, "argocd_resume_only") and args.argocd_resume_only
        has_validate_only = hasattr(args, "validate_only") and args.validate_only
        primary_context = getattr(args, "primary_context", None)
        secondary_context = getattr(args, "secondary_context", None)

        if (
            not is_decommission
            and not is_setup
            and not is_restore_only
            and not has_argocd_resume_only
            and primary_context
            and secondary_context
            and primary_context == secondary_context
        ):
            raise ValidationError(_SAME_CONTEXT_MESSAGE)

        # --restore-only validation rules
        if is_restore_only:
            if hasattr(args, "primary_context") and args.primary_context:
                raise ValidationError("--restore-only cannot be used with --primary-context (no primary hub needed)")
            if not (hasattr(args, "secondary_context") and args.secondary_context):
                raise ValidationError("--restore-only requires --secondary-context (the restore target hub)")
            if hasattr(args, "method") and args.method and args.method != "full":
                raise ValidationError("--restore-only requires --method full (passive sync needs a live primary)")
            if hasattr(args, "old_hub_action") and args.old_hub_action:
                raise ValidationError("--restore-only cannot be used with --old-hub-action (no old hub)")
            if is_decommission:
                raise ValidationError("--restore-only cannot be used with --decommission")
            if is_setup:
                raise ValidationError("--restore-only cannot be used with --setup")
            if has_argocd_resume_only:
                raise ValidationError("--restore-only cannot be used with --argocd-resume-only")

        # Validate that secondary context is provided when not in decommission or setup mode
        if not is_decommission and not is_setup and not has_argocd_resume_only and not is_restore_only:
            if hasattr(args, "secondary_context") and not args.secondary_context:
                raise ValidationError("secondary-context is required for switchover operations")

        # Validate activation-method combinations
        # - It is only meaningful for passive method
        # - --activation-method=restore must not be used with --method full
        if hasattr(args, "method") and hasattr(args, "activation_method") and args.activation_method:
            if args.method != "passive" and args.activation_method == "restore":
                raise ValidationError("--activation-method=restore can only be used with --method passive")

        # Validate that --non-interactive only makes sense with --decommission
        if hasattr(args, "non_interactive") and args.non_interactive:
            if not is_decommission:
                raise ValidationError("--non-interactive can only be used with --decommission")

        # Validate disable-observability-on-secondary flag
        if hasattr(args, "disable_observability_on_secondary") and args.disable_observability_on_secondary:
            if is_decommission:
                raise ValidationError("--disable-observability-on-secondary cannot be used with --decommission")
            if hasattr(args, "old_hub_action") and args.old_hub_action != "secondary":
                raise ValidationError("--disable-observability-on-secondary requires --old-hub-action secondary")

        # Validate the destination-observability acknowledgement (July section 4).
        # The gate it overrides runs only where an integrated switchover is tearing the
        # old hub down, so accepting the flag anywhere else would let an operator carry
        # a stale acknowledgement into a run that never evaluates it.
        if getattr(args, "acknowledge_observability_not_migrated", False):
            if is_decommission:
                raise ValidationError(
                    "--acknowledge-observability-not-migrated cannot be used with --decommission: "
                    "standalone decommission has no destination hub to acknowledge"
                )
            if has_validate_only:
                raise ValidationError(
                    "--acknowledge-observability-not-migrated cannot be used with --validate-only: "
                    "validation performs no teardown to acknowledge"
                )
            if is_restore_only:
                raise ValidationError(
                    "--acknowledge-observability-not-migrated cannot be used with --restore-only: "
                    "there is no old hub to tear down"
                )
            if is_setup:
                raise ValidationError(
                    "--acknowledge-observability-not-migrated cannot be used with --setup: "
                    "setup bootstraps prerequisites and tears nothing down"
                )
            if has_argocd_resume_only:
                raise ValidationError(
                    "--acknowledge-observability-not-migrated cannot be used with --argocd-resume-only: "
                    "resuming Argo CD tears nothing down"
                )
            if getattr(args, "old_hub_action", None) != "decommission":
                raise ValidationError("--acknowledge-observability-not-migrated requires --old-hub-action decommission")

        # R4-04 migration-evidence operator inputs (July design sections 2 and 4a). Each
        # is refused where nothing evaluates it rather than silently ignored.
        excluded_modes = [
            (is_decommission, "--decommission"),
            (is_setup, "--setup"),
            (has_argocd_resume_only, "--argocd-resume-only"),
            (has_validate_only, "--validate-only"),
        ]
        excluded_mode = next((flag for active, flag in excluded_modes if active), None)
        waiver = managed_cluster_expectation_waiver_request(args)
        if waiver is not None:
            if excluded_mode:
                raise ValidationError(
                    f"waiver_not_applicable: --skip-managed-cluster-expectations cannot be used with "
                    f"{excluded_mode}: no ManagedCluster expectation is evaluated"
                )
            if is_restore_only:
                raise ValidationError(
                    "waiver_expected_names_empty: --restore-only records no expected ManagedCluster name, so a "
                    "waiver of any scope has nothing to waive"
                )
        if migration_cleanup_repair_request(args) is not None and excluded_mode:
            raise ValidationError(
                f"repair_not_applicable: --repair-migration-cleanup cannot be used with {excluded_mode}: "
                "no migration Restore cleanup runs"
            )

        # Validate Argo CD argument combinations

        has_argocd_resume_on_failure = hasattr(args, "argocd_resume_on_failure") and args.argocd_resume_on_failure

        if has_argocd_manage:
            if has_argocd_resume_only:
                raise ValidationError("--argocd-manage cannot be used with --argocd-resume-only")

        # --argocd-resume-on-failure requires --argocd-manage and conflicts with resume-only/validate-only
        if has_argocd_resume_on_failure:
            if not has_argocd_manage:
                raise ValidationError(ARGOCD_RESUME_ON_FAILURE_REQUIRES_MANAGE_MESSAGE)
            if has_argocd_resume_only:
                raise ValidationError(ARGOCD_RESUME_ON_FAILURE_CONFLICTS_RESUME_ONLY_MESSAGE)
            if has_validate_only:
                raise ValidationError(ARGOCD_RESUME_ON_FAILURE_CONFLICTS_VALIDATE_ONLY_MESSAGE)

        # --argocd-resume-only needs state file (primary + secondary context) to restore from
        if has_argocd_resume_only:
            if getattr(args, "reset_state", False):
                raise ValidationError("--argocd-resume-only cannot be used with --reset-state")
            if has_validate_only:
                raise ValidationError("--argocd-resume-only cannot be used with --validate-only")
            if is_decommission:
                raise ValidationError("--argocd-resume-only cannot be used with --decommission")
            if is_setup:
                raise ValidationError("--argocd-resume-only cannot be used with --setup")
            if not (hasattr(args, "secondary_context") and args.secondary_context):
                raise ValidationError("--argocd-resume-only requires --secondary-context to resolve state file")

        # Validate setup-specific arguments
        if getattr(args, "include_decommission", False) and not is_setup:
            raise ValidationError("--include-decommission can only be used with --setup")

        if is_setup:
            # --admin-kubeconfig is required for setup
            if not (hasattr(args, "admin_kubeconfig") and args.admin_kubeconfig):
                raise ValidationError("--admin-kubeconfig is required for --setup mode")
            # Validate admin-kubeconfig path
            InputValidator.validate_safe_filesystem_path(args.admin_kubeconfig, "admin-kubeconfig")
            # Validate role if provided
            if hasattr(args, "role") and args.role:
                if args.role not in VALIDATION_SETUP_ROLE_CHOICES:
                    raise ValidationError("--role must be one of: operator, validator, both")
            if getattr(args, "include_decommission", False) and getattr(args, "role", "operator") == "validator":
                raise ValidationError("--include-decommission requires --role operator or --role both")
            # Validate token-duration format (basic check for number + unit)
            if hasattr(args, "token_duration") and args.token_duration:
                if not re.match(r"^\d+[hms]$", args.token_duration):
                    raise ValidationError(
                        f"--token-duration must be in format like '{TOKEN_DURATION_DEFAULT}', '30m', or '3600s'"
                    )
            # Validate output-dir if provided
            if hasattr(args, "output_dir") and args.output_dir:
                InputValidator.validate_safe_filesystem_path(args.output_dir, "output-dir")
