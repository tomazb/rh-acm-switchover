# SPDX-License-Identifier: MIT

from __future__ import annotations

DOCUMENTATION = r"""
---
module: acm_input_validate
short_description: Validate switchover input variables
description:
  - Validates hub contexts, kubeconfig paths, and operation consistency before
    preflight or switchover execution. Returns a list of structured validation results.
  - With C(scope=settings) it instead fails unless each supplied settings dictionary carries
    every key docs/variable-reference.md documents for it. Every entry point
    runs this before it reads a settings dictionary.
author:
  - ACM Switchover Contributors (@tomazb)
options:
  scope:
    description:
      - C(inputs) validates the operator inputs of a two-hub or restore-only run and
        requires O(hubs), O(operation), O(execution) and O(features).
      - C(settings) checks each settings dictionary that is passed and ignores an omitted
        one, whose defaults stay in force. Ansible replaces a supplied dictionary wholesale,
        so a supplied one must carry every documented key, nested keys included.
    type: str
    choices: [inputs, settings]
    default: inputs
  hubs:
    description: Hub connection configuration with C(primary) and C(secondary) sub-keys.
    required: false
    type: dict
  operation:
    description:
      - Operation parameters including C(method) and C(activation_method).
      - C(skip_managed_cluster_expectations) with C(managed_cluster_expectation_waiver) and
        C(migration_cleanup_repair) are validated and returned in the operation result details.
      - Required when O(scope=inputs).
    required: false
    type: dict
  execution:
    description:
      - Execution mode and report directory configuration.
      - Required when O(scope=inputs).
    required: false
    type: dict
  features:
    description:
      - Feature flags including Argo CD mode and observability skip.
      - Required when O(scope=inputs).
    required: false
    type: dict
  rbac_bootstrap:
    description:
      - The C(acm_switchover_rbac_bootstrap) settings dictionary. Checked only when O(scope=settings).
    required: false
    type: dict
  decommission:
    description:
      - Decommission settings, including
        C(acknowledge_observability_not_migrated). Optional; an omitted or empty
        dict validates as if no acknowledgement were set.
    required: false
    type: dict
    default: {}
"""

EXAMPLES = r"""
- name: Validate switchover inputs
  tomazb.acm_switchover.acm_input_validate:
    hubs: "{{ acm_switchover_hubs }}"
    operation: "{{ acm_switchover_operation }}"
    execution: "{{ acm_switchover_execution }}"
    features: "{{ acm_switchover_features }}"
    decommission: "{{ acm_switchover_decommission | default({}) }}"
  register: validation_result

- name: Refuse a partly supplied settings dictionary before reading it
  tomazb.acm_switchover.acm_input_validate:
    scope: settings
    execution: "{{ acm_switchover_execution | default(omit) }}"
    rbac_bootstrap: "{{ acm_switchover_rbac_bootstrap | default(omit) }}"
"""

from collections.abc import Callable
from typing import Any

from ansible.module_utils.basic import AnsibleModule

from ansible_collections.tomazb.acm_switchover.plugins.module_utils.result import (
    ValidationResult,
)
from ansible_collections.tomazb.acm_switchover.plugins.module_utils.validation import (
    ValidationError,
    validate_context_name,
    validate_operation_inputs,
    validate_report_artifact_directory,
    validate_safe_path,
    validate_settings_dictionary,
)

# Module parameter -> the settings dictionary variable it carries (#630).
SETTINGS_PARAMETERS = {
    "operation": "acm_switchover_operation",
    "features": "acm_switchover_features",
    "execution": "acm_switchover_execution",
    "rbac_bootstrap": "acm_switchover_rbac_bootstrap",
}


def _pass_result(result_id: str, message: str, details: dict | None = None) -> dict:
    return ValidationResult(
        id=result_id,
        severity="info",
        status="pass",
        message=message,
        details=details or {},
    ).to_dict()


def _fail_result(result_id: str, message: str, recommended_action: str) -> dict:
    return ValidationResult(
        id=result_id,
        severity="critical",
        status="fail",
        message=message,
        recommended_action=recommended_action,
    ).to_dict()


def build_settings_validation_results(params: dict) -> list[dict]:
    """Check each supplied settings dictionary for every documented key (#630).

    An omitted (None) dictionary is not checked: its role defaults, or the reads' own
    defaults, stay in force.
    """
    results: list[dict] = []
    for param, name in SETTINGS_PARAMETERS.items():
        value = params.get(param)
        if value is None:
            continue
        result_id = f"preflight-input-settings-{param.replace('_', '-')}"
        try:
            validate_settings_dictionary(name, value)
            results.append(_pass_result(result_id, f"{name} carries every documented key"))
        except ValidationError as exc:
            results.append(
                _fail_result(
                    result_id,
                    str(exc),
                    f"Supply the complete {name}, or omit it to keep the collection defaults",
                )
            )
    return results


def build_input_validation_results(params: dict) -> list[dict]:
    hubs = params.get("hubs", {})
    operation = params.get("operation", {})
    execution = params.get("execution", {})
    features = params.get("features", {})
    decommission = params.get("decommission", {})

    results: list[dict] = []

    hubs_dict = hubs if isinstance(hubs, dict) else {}
    operation_dict = operation if isinstance(operation, dict) else {}
    execution_dict = execution if isinstance(execution, dict) else {}

    restore_only = operation_dict.get("restore_only", False) is True
    primary_hub = hubs_dict.get("primary") if isinstance(hubs_dict.get("primary"), dict) else {}
    secondary_hub = hubs_dict.get("secondary") if isinstance(hubs_dict.get("secondary"), dict) else {}
    primary_context = primary_hub.get("context", "")
    secondary_context = secondary_hub.get("context", "")
    primary_kubeconfig = primary_hub.get("kubeconfig", "")
    secondary_kubeconfig = secondary_hub.get("kubeconfig", "")
    checkpoint = execution_dict.get("checkpoint", {})
    checkpoint_dict = checkpoint if isinstance(checkpoint, dict) else {}
    checkpoint_path = checkpoint_dict.get("path")
    checkpoint_enabled = checkpoint_dict.get("enabled", False) is True
    report_dir = execution_dict.get("report_dir", "")

    # --- Primary context validation ---
    if restore_only:
        if primary_context:
            results.append(
                _fail_result(
                    "preflight-input-primary-context",
                    "restore_only mode does not use a primary hub; leave primary context empty",
                    "Remove acm_switchover_hubs.primary.context for restore-only",
                )
            )
        else:
            results.append(
                _pass_result(
                    "preflight-input-primary-context",
                    "primary context correctly empty for restore-only",
                )
            )

        if primary_kubeconfig:
            results.append(
                _fail_result(
                    "preflight-input-primary-kubeconfig",
                    "restore_only mode does not use a primary hub; leave primary kubeconfig empty",
                    "Remove acm_switchover_hubs.primary.kubeconfig for restore-only",
                )
            )
        else:
            results.append(
                _pass_result(
                    "preflight-input-primary-kubeconfig",
                    "primary kubeconfig correctly empty for restore-only",
                )
            )
    else:
        try:
            validate_context_name(primary_context)
            results.append(_pass_result("preflight-input-primary-context", "primary context is valid"))
        except ValidationError as exc:
            results.append(
                _fail_result(
                    "preflight-input-primary-context",
                    str(exc),
                    "Set a valid primary context",
                )
            )

    # --- Secondary context validation ---
    if not secondary_context:
        results.append(
            _fail_result(
                "preflight-input-secondary-context",
                "secondary context is required for collection preflight and switchover runs",
                "Set acm_switchover_hubs.secondary.context",
            )
        )
    else:
        try:
            validate_context_name(secondary_context)
            results.append(_pass_result("preflight-input-secondary-context", "secondary context is valid"))
        except ValidationError as exc:
            results.append(
                _fail_result(
                    "preflight-input-secondary-context",
                    str(exc),
                    "Set a valid secondary context",
                )
            )

    if not restore_only and primary_context and secondary_context and primary_context == secondary_context:
        results.append(
            _fail_result(
                "preflight-input-distinct-hub-contexts",
                "Primary and secondary Kubernetes context names must differ for a normal two-hub switchover.",
                "Select two different Kubernetes hub contexts",
            )
        )

    # --- Path validation (skip primary kubeconfig in restore-only) ---
    path_checks: list[tuple[str, str, Any, bool, Callable[[str], None]]] = [
        (
            "preflight-input-secondary-kubeconfig",
            "secondary",
            secondary_kubeconfig,
            True,
            validate_safe_path,
        )
    ]
    if not restore_only:
        path_checks.insert(
            0,
            (
                "preflight-input-primary-kubeconfig",
                "primary",
                primary_kubeconfig,
                True,
                validate_safe_path,
            ),
        )
    if report_dir:
        path_checks.append(
            ("preflight-input-report-dir", "report", report_dir, False, validate_report_artifact_directory)
        )
    if checkpoint_path:
        path_checks.append(
            ("preflight-input-checkpoint-path", "checkpoint", checkpoint_path, False, validate_safe_path)
        )

    for path_check in path_checks:
        result_id, path_label, path_value, required, validator = path_check
        if not path_value:
            if required:
                results.append(
                    _fail_result(
                        result_id,
                        f"{path_label} kubeconfig is required for collection preflight and switchover runs",
                        f"Set acm_switchover_hubs.{path_label}.kubeconfig",
                    )
                )
            continue
        try:
            validator(path_value)
            results.append(_pass_result(result_id, f"{result_id} is safe", {"path": path_value}))
        except ValidationError as exc:
            results.append(
                _fail_result(
                    result_id,
                    str(exc),
                    "Use a relative path without traversal or shell metacharacters",
                )
            )

    if checkpoint_enabled and not checkpoint_path:
        results.append(
            _fail_result(
                "preflight-input-checkpoint-path",
                "checkpoint.path is required when checkpoint.enabled=true",
                "Set acm_switchover_execution.checkpoint.path to a safe writable path",
            )
        )

    # --- Operation combination validation ---
    try:
        normalized_operation = validate_operation_inputs(
            operation=operation,
            features=features,
            execution=execution,
            decommission=decommission,
        )
        results.append(
            _pass_result(
                "preflight-input-operation",
                "operation inputs are internally consistent",
                normalized_operation,
            )
        )
    except ValidationError as exc:
        results.append(
            _fail_result(
                "preflight-input-operation",
                str(exc),
                "Adjust method, activation_method, execution mode, or Argo CD flags to a supported combination",
            )
        )

    return results


def summarize_input_validation(results: list[dict]) -> dict:
    critical_failures = [
        item for item in results if item["severity"] == "critical" and item["status"] in {"fail", "error"}
    ]
    return {
        "passed": len(critical_failures) == 0,
        "critical_failures": len(critical_failures),
        "results": results,
    }


def main() -> None:
    module = AnsibleModule(
        argument_spec={
            "scope": {"type": "str", "choices": ["inputs", "settings"], "default": "inputs"},
            "hubs": {"type": "dict", "required": False},
            "operation": {"type": "dict", "required": False},
            "execution": {"type": "dict", "required": False},
            "features": {"type": "dict", "required": False},
            "decommission": {"type": "dict", "required": False, "default": {}},
            "rbac_bootstrap": {"type": "dict", "required": False},
        },
        required_if=[("scope", "inputs", ("hubs", "operation", "execution", "features"))],
        supports_check_mode=True,
    )

    if module.params["scope"] == "settings":
        summary = summarize_input_validation(build_settings_validation_results(module.params))
        if not summary["passed"]:
            failures = " ".join(item["message"] for item in summary["results"] if item["status"] == "fail")
            module.fail_json(msg=f"Refusing the operator settings before reading them: {failures}", **summary)
    else:
        summary = summarize_input_validation(build_input_validation_results(module.params))
    module.exit_json(changed=False, **summary)


if __name__ == "__main__":
    main()
