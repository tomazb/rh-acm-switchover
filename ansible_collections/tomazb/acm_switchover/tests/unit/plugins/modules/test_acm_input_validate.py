"""Tests for the acm_input_validate collection module."""

import json
import pathlib
from typing import Any

import pytest
import yaml

from ansible_collections.tomazb.acm_switchover.plugins.module_utils.constants import SETTINGS_DICTIONARY_KEYS
from ansible_collections.tomazb.acm_switchover.plugins.modules import acm_input_validate
from ansible_collections.tomazb.acm_switchover.plugins.modules.acm_input_validate import (
    build_input_validation_results,
    build_settings_validation_results,
    summarize_input_validation,
)


def test_missing_secondary_context_fails_execute_mode():
    results = build_input_validation_results(
        {
            "hubs": {
                "primary": {"context": "primary-hub", "kubeconfig": "./kubeconfigs/hub.kubeconfig"},
                "secondary": {"context": "", "kubeconfig": "./kubeconfigs/hub.kubeconfig"},
            },
            "operation": {"method": "passive", "activation_method": "patch"},
            "execution": {"mode": "execute", "checkpoint": {"path": ".state/run.json"}},
            "features": {"argocd": {"manage": False}},
        }
    )
    assert any(item["id"] == "preflight-input-secondary-context" for item in results)
    assert any(item["status"] == "fail" for item in results)


def test_missing_required_kubeconfigs_fail_execute_mode():
    results = build_input_validation_results(
        {
            "hubs": {
                "primary": {"context": "primary-hub", "kubeconfig": ""},
                "secondary": {"context": "secondary-hub", "kubeconfig": ""},
            },
            "operation": {"method": "passive", "activation_method": "patch"},
            "execution": {"mode": "execute", "checkpoint": {"path": ".state/run.json"}},
            "features": {"argocd": {"manage": False}},
        }
    )

    primary_result = next(item for item in results if item["id"] == "preflight-input-primary-kubeconfig")
    secondary_result = next(item for item in results if item["id"] == "preflight-input-secondary-kubeconfig")

    assert primary_result["status"] == "fail"
    assert primary_result["message"] == "primary kubeconfig is required for collection preflight and switchover runs"
    assert secondary_result["status"] == "fail"
    assert (
        secondary_result["message"] == "secondary kubeconfig is required for collection preflight and switchover runs"
    )


def test_restore_requires_passive_method():
    results = build_input_validation_results(
        {
            "hubs": {
                "primary": {"context": "primary-hub", "kubeconfig": "./kubeconfigs/hub.kubeconfig"},
                "secondary": {
                    "context": "secondary-hub",
                    "kubeconfig": "./kubeconfigs/hub.kubeconfig",
                },
            },
            "operation": {"method": "full", "activation_method": "restore"},
            "execution": {"mode": "execute", "checkpoint": {"path": ".state/run.json"}},
            "features": {"argocd": {"manage": False}},
        }
    )
    assert any(item["id"] == "preflight-input-operation" for item in results)
    assert any("requires method=passive" in item["message"] for item in results)


def test_safe_paths_and_valid_contexts_pass():
    results = build_input_validation_results(
        {
            "hubs": {
                "primary": {
                    "context": "admin/api.cluster.local:6443",
                    "kubeconfig": "./kubeconfigs/primary",
                },
                "secondary": {
                    "context": "secondary-hub",
                    "kubeconfig": "./kubeconfigs/secondary",
                },
            },
            "operation": {"method": "passive", "activation_method": "patch"},
            "execution": {"mode": "dry_run", "checkpoint": {"path": ".state/run.json"}},
            "features": {"argocd": {"manage": True}},
        }
    )
    assert all(item["status"] == "pass" for item in results)


def test_summary_marks_critical_failures():
    summary = summarize_input_validation(
        [
            {
                "id": "preflight-input-secondary-context",
                "severity": "critical",
                "status": "fail",
                "message": "secondary context is required",
                "details": {},
                "recommended_action": "Set acm_switchover_hubs.secondary.context",
            }
        ]
    )
    assert summary["passed"] is False
    assert summary["critical_failures"] == 1


def test_normal_two_hub_same_context_fails():
    """One context must not be accepted as both normal switchover hubs."""
    results = build_input_validation_results(
        {
            "hubs": {
                "primary": {"context": "shared-hub", "kubeconfig": "./kubeconfigs/primary"},
                "secondary": {"context": "shared-hub", "kubeconfig": "./kubeconfigs/secondary"},
            },
            "operation": {"method": "passive", "activation_method": "patch", "restore_only": False},
            "execution": {"mode": "execute", "checkpoint": {"path": ".state/run.json"}},
            "features": {"argocd": {"manage": False}},
        }
    )

    distinct_context_result = next(item for item in results if item["id"] == "preflight-input-distinct-hub-contexts")

    assert distinct_context_result["severity"] == "critical"
    assert distinct_context_result["status"] == "fail"
    assert (
        distinct_context_result["message"]
        == "Primary and secondary Kubernetes context names must differ for a normal two-hub switchover."
    )
    assert distinct_context_result["recommended_action"] == "Select two different Kubernetes hub contexts"
    assert "shared-hub" not in distinct_context_result["message"]
    assert "shared-hub" not in distinct_context_result["recommended_action"]

    summary = summarize_input_validation(results)
    assert summary["passed"] is False
    assert summary["critical_failures"] == 1


def test_restore_only_does_not_apply_distinct_context_rule():
    """Restore-only is secondary-only, so it has no cross-hub context requirement."""
    results = build_input_validation_results(_restore_only_params())

    assert not any(item["id"] == "preflight-input-distinct-hub-contexts" for item in results)
    assert summarize_input_validation(results)["passed"] is True


def test_different_hub_contexts_pass_distinct_context_rule():
    """Distinct normal hub contexts remain valid."""
    results = build_input_validation_results(
        {
            "hubs": {
                "primary": {"context": "primary-hub", "kubeconfig": "./kubeconfigs/primary"},
                "secondary": {"context": "secondary-hub", "kubeconfig": "./kubeconfigs/secondary"},
            },
            "operation": {"method": "passive", "activation_method": "patch", "restore_only": False},
            "execution": {"mode": "execute", "checkpoint": {"path": ".state/run.json"}},
            "features": {"argocd": {"manage": False}},
        }
    )

    assert not any(item["id"] == "preflight-input-distinct-hub-contexts" for item in results)
    assert summarize_input_validation(results)["passed"] is True


def test_missing_secondary_context_uses_actionable_message_for_nonstandard_modes():
    results = build_input_validation_results(
        {
            "hubs": {
                "primary": {"context": "primary-hub", "kubeconfig": "./kubeconfigs/hub.kubeconfig"},
                "secondary": {"context": "", "kubeconfig": "./kubeconfigs/hub.kubeconfig"},
            },
            "operation": {"method": "passive", "activation_method": "patch"},
            "execution": {
                "mode": "report_only",
                "checkpoint": {"path": ".state/run.json"},
            },
            "features": {"argocd": {"manage": False}},
        }
    )

    secondary_result = next(item for item in results if item["id"] == "preflight-input-secondary-context")
    assert secondary_result["status"] == "fail"
    assert secondary_result["message"] == "secondary context is required for collection preflight and switchover runs"
    assert secondary_result["recommended_action"] == "Set acm_switchover_hubs.secondary.context"


def test_non_mapping_argocd_features_fail_structured_validation():
    results = build_input_validation_results(
        {
            "hubs": {
                "primary": {"context": "primary-hub", "kubeconfig": "./kubeconfigs/hub.kubeconfig"},
                "secondary": {
                    "context": "secondary-hub",
                    "kubeconfig": "./kubeconfigs/hub.kubeconfig",
                },
            },
            "operation": {"method": "passive", "activation_method": "patch"},
            "execution": {"mode": "execute", "checkpoint": {"path": ".state/run.json"}},
            "features": {"argocd": True},
        }
    )

    op_result = next(item for item in results if item["id"] == "preflight-input-operation")
    assert op_result["status"] == "fail"
    assert op_result["message"] == "features.argocd must be a dictionary"


# ---------------------------------------------------------------------------
# restore_only validation
# ---------------------------------------------------------------------------


def _restore_only_params(**overrides: object) -> dict[str, Any]:
    """Build a minimal valid restore_only param set, with optional overrides."""
    params: dict[str, Any] = {
        "hubs": {
            "primary": {"context": "", "kubeconfig": ""},
            "secondary": {"context": "new-hub", "kubeconfig": "./kubeconfigs/hub.kubeconfig"},
        },
        "operation": {"restore_only": True, "activation_method": "patch"},
        "execution": {"mode": "execute", "checkpoint": {"path": ".state/run.json"}},
        "features": {"argocd": {"manage": False}},
    }
    for key, value in overrides.items():
        # support dotted paths like "hubs.primary.context"
        parts = key.split(".")
        target: dict[str, Any] = params
        for part in parts[:-1]:
            target = target[part]
        target[parts[-1]] = value
    return params


def test_restore_only_valid_inputs_pass():
    """Minimal valid restore-only scenario: empty primary, valid secondary."""
    results = build_input_validation_results(_restore_only_params())
    assert all(
        item["status"] == "pass" for item in results
    ), f"Expected all pass, got: {[r for r in results if r['status'] != 'pass']}"
    # Normalized operation values
    op_result = next(r for r in results if r["id"] == "preflight-input-operation")
    assert op_result["details"]["method"] == "full"
    assert op_result["details"]["old_hub_action"] == "none"
    assert op_result["details"]["restore_only"] is True


def test_restore_only_rejects_primary_context():
    """Primary context must be empty in restore-only mode."""
    results = build_input_validation_results(_restore_only_params(**{"hubs.primary.context": "old-hub"}))
    primary_result = next(r for r in results if r["id"] == "preflight-input-primary-context")
    assert primary_result["status"] == "fail"
    assert "restore_only" in primary_result["message"]


def test_restore_only_rejects_primary_kubeconfig():
    """Primary kubeconfig must be empty in restore-only mode."""
    results = build_input_validation_results(
        _restore_only_params(**{"hubs.primary.kubeconfig": "./kubeconfigs/primary"})
    )
    primary_result = next(r for r in results if r["id"] == "preflight-input-primary-kubeconfig")
    assert primary_result["status"] == "fail"
    assert "restore_only" in primary_result["message"]


def test_restore_only_rejects_missing_secondary_context():
    """Secondary context is required in restore-only mode."""
    results = build_input_validation_results(_restore_only_params(**{"hubs.secondary.context": ""}))
    secondary_result = next(r for r in results if r["id"] == "preflight-input-secondary-context")
    assert secondary_result["status"] == "fail"


def test_restore_only_rejects_method_passive():
    """Passive method requires a live primary — incompatible with restore-only."""
    results = build_input_validation_results(_restore_only_params(**{"operation.method": "passive"}))
    op_result = next(r for r in results if r["id"] == "preflight-input-operation")
    assert op_result["status"] == "fail"
    assert "method" in op_result["message"]


def test_restore_only_accepts_method_full_explicit():
    """Explicitly setting method=full is fine in restore-only mode."""
    results = build_input_validation_results(_restore_only_params(**{"operation.method": "full"}))
    op_result = next(r for r in results if r["id"] == "preflight-input-operation")
    assert op_result["status"] == "pass"
    assert op_result["details"]["method"] == "full"


def test_restore_only_rejects_old_hub_action_secondary():
    """old_hub_action must be none — no old hub to manage."""
    results = build_input_validation_results(_restore_only_params(**{"operation.old_hub_action": "secondary"}))
    op_result = next(r for r in results if r["id"] == "preflight-input-operation")
    assert op_result["status"] == "fail"
    assert "old_hub_action" in op_result["message"]


def test_restore_only_rejects_old_hub_action_decommission():
    """old_hub_action=decommission is also rejected in restore-only."""
    results = build_input_validation_results(_restore_only_params(**{"operation.old_hub_action": "decommission"}))
    op_result = next(r for r in results if r["id"] == "preflight-input-operation")
    assert op_result["status"] == "fail"
    assert "old_hub_action" in op_result["message"]


def test_restore_only_accepts_old_hub_action_none_explicit():
    """Explicitly setting old_hub_action=none is fine."""
    results = build_input_validation_results(_restore_only_params(**{"operation.old_hub_action": "none"}))
    op_result = next(r for r in results if r["id"] == "preflight-input-operation")
    assert op_result["status"] == "pass"
    assert op_result["details"]["old_hub_action"] == "none"


def test_restore_only_allows_argocd_manage():
    """ArgoCD pause on secondary is allowed — protects against auto-sync during restore."""
    results = build_input_validation_results(_restore_only_params(**{"features.argocd.manage": True}))
    op_result = next(r for r in results if r["id"] == "preflight-input-operation")
    assert op_result["status"] == "pass"
    assert op_result["details"]["argocd_manage"] is True


def test_argocd_resume_on_failure_requires_argocd_manage():
    """Collection validation must reject resume_on_failure without managed Argo CD pause."""
    results = build_input_validation_results(
        {
            "hubs": {
                "primary": {
                    "context": "primary-hub",
                    "kubeconfig": "./kubeconfigs/primary",
                },
                "secondary": {
                    "context": "secondary-hub",
                    "kubeconfig": "./kubeconfigs/secondary",
                },
            },
            "operation": {"method": "passive", "activation_method": "patch"},
            "execution": {"mode": "execute", "checkpoint": {"path": ".state/run.json"}},
            "features": {"argocd": {"manage": False, "resume_on_failure": True}},
        }
    )

    op_result = next(r for r in results if r["id"] == "preflight-input-operation")
    assert op_result["status"] == "fail"
    assert "argocd.resume_on_failure requires argocd.manage" in op_result["message"]


def test_argocd_resume_on_failure_rejects_validate_mode():
    """Resume-on-failure performs mutation and must not be valid in validate mode."""
    results = build_input_validation_results(
        {
            "hubs": {
                "primary": {
                    "context": "primary-hub",
                    "kubeconfig": "./kubeconfigs/primary",
                },
                "secondary": {
                    "context": "secondary-hub",
                    "kubeconfig": "./kubeconfigs/secondary",
                },
            },
            "operation": {"method": "passive", "activation_method": "patch"},
            "execution": {"mode": "validate", "checkpoint": {"path": ".state/run.json"}},
            "features": {"argocd": {"manage": True, "resume_on_failure": True}},
        }
    )

    op_result = next(r for r in results if r["id"] == "preflight-input-operation")
    assert op_result["status"] == "fail"
    assert "execution.mode=validate" in op_result["message"]


def test_disable_observability_on_secondary_requires_secondary_old_hub_action():
    """Observability teardown on the old hub only makes sense when the old hub becomes secondary."""
    results = build_input_validation_results(
        {
            "hubs": {
                "primary": {"context": "primary-hub", "kubeconfig": "./kubeconfigs/hub.kubeconfig"},
                "secondary": {
                    "context": "secondary-hub",
                    "kubeconfig": "./kubeconfigs/hub.kubeconfig",
                },
            },
            "operation": {
                "method": "passive",
                "activation_method": "patch",
                "old_hub_action": "decommission",
            },
            "execution": {
                "mode": "execute",
                "report_dir": "./artifacts",
                "checkpoint": {"path": ".state/run.json"},
            },
            "features": {
                "disable_observability_on_secondary": True,
                "argocd": {"manage": False},
            },
        }
    )

    op_result = next(r for r in results if r["id"] == "preflight-input-operation")
    assert op_result["status"] == "fail"
    assert "disable_observability_on_secondary" in op_result["message"]


def test_report_dir_must_be_a_safe_path():
    """Unsafe report_dir values must be rejected before execution starts."""
    results = build_input_validation_results(
        {
            "hubs": {
                "primary": {"context": "primary-hub", "kubeconfig": "./kubeconfigs/hub.kubeconfig"},
                "secondary": {
                    "context": "secondary-hub",
                    "kubeconfig": "./kubeconfigs/hub.kubeconfig",
                },
            },
            "operation": {"method": "passive", "activation_method": "patch"},
            "execution": {
                "mode": "execute",
                "report_dir": "../artifacts",
                "checkpoint": {"enabled": True, "path": ".state/run.json"},
            },
            "features": {"argocd": {"manage": False}},
        }
    )

    report_dir_result = next(r for r in results if r["id"] == "preflight-input-report-dir")
    assert report_dir_result["status"] == "fail"
    assert "Path traversal attempt" in report_dir_result["message"]


def test_report_dir_rejects_relative_symlink_escape(tmp_path, monkeypatch):
    """Report output must not follow relative symlinks outside the workspace."""
    workspace = tmp_path / "workspace"
    outside = tmp_path / "outside"
    workspace.mkdir()
    outside.mkdir()
    monkeypatch.chdir(workspace)
    (workspace / "artifacts").symlink_to(outside, target_is_directory=True)

    results = build_input_validation_results(
        {
            "hubs": {
                "primary": {"context": "primary-hub", "kubeconfig": "./kubeconfigs/hub.kubeconfig"},
                "secondary": {
                    "context": "secondary-hub",
                    "kubeconfig": "./kubeconfigs/hub.kubeconfig",
                },
            },
            "operation": {"method": "passive", "activation_method": "patch"},
            "execution": {
                "mode": "execute",
                "report_dir": "artifacts",
                "checkpoint": {"enabled": True, "path": ".state/run.json"},
            },
            "features": {"argocd": {"manage": False}},
        }
    )

    report_dir_result = next(r for r in results if r["id"] == "preflight-input-report-dir")
    assert report_dir_result["status"] == "fail"
    assert "symlink" in report_dir_result["message"]


def test_checkpoint_enabled_requires_a_checkpoint_path():
    """Enabled checkpointing without a path should fail early with an actionable error."""
    results = build_input_validation_results(
        {
            "hubs": {
                "primary": {"context": "primary-hub", "kubeconfig": "./kubeconfigs/hub.kubeconfig"},
                "secondary": {
                    "context": "secondary-hub",
                    "kubeconfig": "./kubeconfigs/hub.kubeconfig",
                },
            },
            "operation": {"method": "passive", "activation_method": "patch"},
            "execution": {
                "mode": "execute",
                "checkpoint": {"enabled": True, "path": ""},
            },
            "features": {"argocd": {"manage": False}},
        }
    )

    checkpoint_result = next(r for r in results if r["id"] == "preflight-input-checkpoint-path")
    assert checkpoint_result["status"] == "fail"
    assert "checkpoint.path is required" in checkpoint_result["message"]


# ---------------------------------------------------------------------------
# enum validation
# ---------------------------------------------------------------------------


def test_invalid_method_rejected():
    """A typo in method must be caught during validation, not in activation."""
    results = build_input_validation_results(
        {
            "hubs": {
                "primary": {"context": "primary-hub", "kubeconfig": "./kubeconfigs/hub.kubeconfig"},
                "secondary": {
                    "context": "secondary-hub",
                    "kubeconfig": "./kubeconfigs/hub.kubeconfig",
                },
            },
            "operation": {"method": "pasive", "activation_method": "patch"},
            "execution": {"mode": "execute", "checkpoint": {"path": ".state/run.json"}},
            "features": {"argocd": {"manage": False}},
        }
    )
    assert any(item["id"] == "preflight-input-operation" and item["status"] == "fail" for item in results)
    assert any("pasive" in item["message"] for item in results)


def test_invalid_old_hub_action_rejected():
    """A typo in old_hub_action must be caught during validation."""
    results = build_input_validation_results(
        {
            "hubs": {
                "primary": {"context": "primary-hub", "kubeconfig": "./kubeconfigs/hub.kubeconfig"},
                "secondary": {
                    "context": "secondary-hub",
                    "kubeconfig": "./kubeconfigs/hub.kubeconfig",
                },
            },
            "operation": {
                "method": "passive",
                "activation_method": "patch",
                "old_hub_action": "secodnary",
            },
            "execution": {"mode": "execute", "checkpoint": {"path": ".state/run.json"}},
            "features": {"argocd": {"manage": False}},
        }
    )
    assert any(item["id"] == "preflight-input-operation" and item["status"] == "fail" for item in results)
    assert any("secodnary" in item["message"] for item in results)


def test_invalid_activation_method_rejected():
    """A typo in activation_method must be caught during validation."""
    results = build_input_validation_results(
        {
            "hubs": {
                "primary": {"context": "primary-hub", "kubeconfig": "./kubeconfigs/hub.kubeconfig"},
                "secondary": {
                    "context": "secondary-hub",
                    "kubeconfig": "./kubeconfigs/hub.kubeconfig",
                },
            },
            "operation": {"method": "passive", "activation_method": "restor"},
            "execution": {"mode": "execute", "checkpoint": {"path": ".state/run.json"}},
            "features": {"argocd": {"manage": False}},
        }
    )
    assert any(item["id"] == "preflight-input-operation" and item["status"] == "fail" for item in results)
    assert any("restor" in item["message"] for item in results)


def test_invalid_execution_mode_rejected():
    """A typo in execution.mode must be caught before live tasks can run."""
    results = build_input_validation_results(
        {
            "hubs": {
                "primary": {"context": "primary-hub", "kubeconfig": "./kubeconfigs/hub.kubeconfig"},
                "secondary": {
                    "context": "secondary-hub",
                    "kubeconfig": "./kubeconfigs/hub.kubeconfig",
                },
            },
            "operation": {"method": "passive", "activation_method": "patch"},
            "execution": {"mode": "dry-run", "checkpoint": {"path": ".state/run.json"}},
            "features": {"argocd": {"manage": False}},
        }
    )
    op_result = next(item for item in results if item["id"] == "preflight-input-operation")
    assert op_result["status"] == "fail"
    assert "Invalid execution.mode 'dry-run'" in op_result["message"]


def _ack_case(**overrides: Any) -> dict:
    """One acm_input_validate params payload for the acknowledgement rule."""
    params: dict[str, Any] = {
        "hubs": {
            "primary": {"context": "primary-hub", "kubeconfig": "./kubeconfigs/hub.kubeconfig"},
            "secondary": {"context": "secondary-hub", "kubeconfig": "./kubeconfigs/hub.kubeconfig"},
        },
        "operation": {
            "restore_only": False,
            "method": "passive",
            "activation_method": "patch",
            "old_hub_action": "secondary",
        },
        "execution": {"mode": "execute", "checkpoint": {"path": ".state/run.json"}},
        "features": {"argocd": {"manage": False}},
        "decommission": {},
    }
    params.update(overrides)
    return params


def _operation_result(params: dict) -> dict:
    results = build_input_validation_results(params)
    return next(item for item in results if item["id"] == "preflight-input-operation")


def test_acknowledgement_is_read_from_the_decommission_variable():
    """The plan names the collection knob acm_switchover_decommission.*, so that is the key."""
    result = _operation_result(_ack_case(decommission={"acknowledge_observability_not_migrated": True}))

    assert result["status"] == "fail"
    assert "acknowledge_observability_not_migrated" in result["message"]


def test_acknowledgement_in_features_is_no_longer_a_validation_surface():
    """One key only: a stray features entry must not silently keep enforcing the rule."""
    result = _operation_result(_ack_case(features={"acknowledge_observability_not_migrated": True}))

    assert result["status"] == "pass"


def test_acknowledgement_accepted_for_an_integrated_decommission():
    params = _ack_case(decommission={"acknowledge_observability_not_migrated": True})
    params["operation"]["old_hub_action"] = "decommission"

    assert _operation_result(params)["status"] == "pass"


def test_decommission_params_must_be_a_dictionary():
    result = _operation_result(_ack_case(decommission="yes"))

    assert result["status"] == "fail"
    assert "decommission must be a dictionary" in result["message"]


def test_missing_decommission_key_is_accepted_as_empty():
    """A caller that passes no decommission dict validates as if the ack were unset."""
    params = _ack_case()
    params.pop("decommission")

    assert _operation_result(params)["status"] == "pass"


def test_input_validate_module_declares_the_decommission_option():
    """The module cannot pass through what its argument_spec refuses to accept."""
    module_path = pathlib.Path(acm_input_validate.__file__)
    source = module_path.read_text(encoding="utf-8")
    documentation = yaml.safe_load(acm_input_validate.DOCUMENTATION)

    assert '"decommission": {"type": "dict", "required": False, "default": {}}' in source
    assert "decommission" in documentation["options"]
    assert documentation["options"]["decommission"]["type"] == "dict"


def test_preflight_validation_task_passes_the_decommission_variable():
    """The role task is the only production caller; an unpassed dict validates nothing."""
    tasks = yaml.safe_load(
        (
            pathlib.Path(acm_input_validate.__file__).parents[2]
            / "roles"
            / "preflight"
            / "tasks"
            / "validate_inputs.yml"
        ).read_text(encoding="utf-8")
    )
    args = next(
        task["tomazb.acm_switchover.acm_input_validate"]
        for task in tasks
        if "tomazb.acm_switchover.acm_input_validate" in task
    )

    assert args["decommission"] == "{{ acm_switchover_decommission | default({}) }}"


_RUN_ID = "3f2c8e1a-0b4d-4c6e-9a7f-1d2e3f4a5b6c"
_OPERATION_ID = "9b8a7c6d-5e4f-4a3b-8c2d-1e0f9a8b7c6d"
_WAIVER = {
    "scope": "both",
    "actor": "operator@example.com",
    "reason": "the primary inventory is stale",
    "request_id": "CHG-1",
}
_REPAIR = {
    "actor": "operator@example.com",
    "reason": "the Restore was deleted by this run",
    "inspected_evidence": ["audit-log:restore-delete"],
    "run_id": _RUN_ID,
    "operation_id": _OPERATION_ID,
}


def _migration_input_result(operation: dict) -> dict:
    results = build_input_validation_results(
        {
            "hubs": {
                "primary": {"context": "primary-hub", "kubeconfig": "./kubeconfigs/hub.kubeconfig"},
                "secondary": {"context": "secondary-hub", "kubeconfig": "./kubeconfigs/hub.kubeconfig"},
            },
            "operation": {
                "method": "passive",
                "activation_method": "patch",
                "old_hub_action": "secondary",
                **operation,
            },
            "execution": {"mode": "execute"},
            "features": {"argocd": {"manage": False}},
        }
    )
    return next(item for item in results if item["id"] == "preflight-input-operation")


def test_validated_waiver_and_repair_are_exposed_as_effective_inputs():
    result = _migration_input_result(
        {
            "skip_managed_cluster_expectations": True,
            "managed_cluster_expectation_waiver": _WAIVER,
            "migration_cleanup_repair": _REPAIR,
        }
    )
    assert result["status"] == "pass"
    assert result["details"]["managed_cluster_expectation_waiver"] == _WAIVER
    assert result["details"]["migration_cleanup_repair"] == _REPAIR


def test_unrequested_waiver_and_repair_are_exposed_as_none():
    result = _migration_input_result(
        {
            "skip_managed_cluster_expectations": False,
            "managed_cluster_expectation_waiver": {"scope": None, "actor": "", "reason": "", "request_id": None},
            "migration_cleanup_repair": {
                "actor": "",
                "reason": "",
                "inspected_evidence": [],
                "run_id": "",
                "operation_id": "",
            },
        }
    )
    assert result["status"] == "pass"
    assert result["details"]["managed_cluster_expectation_waiver"] is None
    assert result["details"]["migration_cleanup_repair"] is None


def test_skip_flag_without_a_waiver_block_is_malformed():
    result = _migration_input_result({"skip_managed_cluster_expectations": True})
    assert result["status"] == "fail"
    assert result["message"].startswith("malformed_waiver:")


def test_waiver_block_with_an_undocumented_key_is_malformed():
    result = _migration_input_result(
        {
            "skip_managed_cluster_expectations": True,
            "managed_cluster_expectation_waiver": {**_WAIVER, "outcome": "waived"},
        }
    )
    assert result["message"].startswith("malformed_waiver:")


def test_repair_block_that_is_not_a_dict_is_malformed():
    result = _migration_input_result({"migration_cleanup_repair": "operator@example.com"})
    assert result["message"].startswith("malformed_repair:")


def test_repair_block_with_an_undocumented_key_is_a_malformed_request():
    result = _migration_input_result({"migration_cleanup_repair": {"acknowledged_at": ""}})
    assert result["message"].startswith("malformed_repair:")


def test_omitted_request_id_is_optional():
    """Review finding 1: request_id is optional, so omitting the key equals null."""
    waiver = {key: value for key, value in _WAIVER.items() if key != "request_id"}
    result = _migration_input_result(
        {"skip_managed_cluster_expectations": True, "managed_cluster_expectation_waiver": waiver}
    )
    assert result["status"] == "pass"
    assert result["details"]["managed_cluster_expectation_waiver"] == dict(waiver, request_id=None)


def test_omitted_request_id_does_not_mutate_the_operator_input():
    waiver = {key: value for key, value in _WAIVER.items() if key != "request_id"}
    _migration_input_result({"skip_managed_cluster_expectations": True, "managed_cluster_expectation_waiver": waiver})
    assert "request_id" not in waiver


@pytest.mark.parametrize("value", ["false", "true", "yes", 1, 0, None, []])
def test_skip_flag_must_be_a_real_boolean(value):
    """Review finding 3: only a real boolean enables or disables the waiver."""
    result = _migration_input_result(
        {"skip_managed_cluster_expectations": value, "managed_cluster_expectation_waiver": _WAIVER}
    )
    assert result["status"] == "fail"
    assert result["message"].startswith("malformed_waiver:")
    assert "must be a boolean" in result["message"]


@pytest.mark.parametrize(
    ("section", "field", "expected_field"),
    [
        ("operation", "restore_only", "operation.restore_only"),
        ("operation", "decommission", "operation.decommission"),
        ("operation", "allow_zero_managed_clusters", "operation.allow_zero_managed_clusters"),
        ("features", "disable_observability_on_secondary", "features.disable_observability_on_secondary"),
        ("features", "skip_rbac_validation", "features.skip_rbac_validation"),
        ("features", "skip_gitops_check", "features.skip_gitops_check"),
        ("features", "skip_observability_checks", "features.skip_observability_checks"),
        ("features", "manage_auto_import_strategy", "features.manage_auto_import_strategy"),
        (
            "decommission",
            "acknowledge_observability_not_migrated",
            "decommission.acknowledge_observability_not_migrated",
        ),
        ("decommission", "confirmed", "decommission.confirmed"),
    ],
)
@pytest.mark.parametrize("bad_value", ["false", "true", 1, 0, None])
def test_boolean_config_inputs_must_be_strict_booleans(section, field, expected_field, bad_value):
    """#463: Stringified or non-boolean flags fail structured input validation."""
    params: dict[str, Any] = {
        "hubs": {
            "primary": {"context": "primary-hub", "kubeconfig": "./kubeconfigs/primary"},
            "secondary": {"context": "secondary-hub", "kubeconfig": "./kubeconfigs/secondary"},
        },
        "operation": {"method": "passive", "activation_method": "patch", "old_hub_action": "secondary"},
        "execution": {"mode": "execute", "checkpoint": {"enabled": False, "path": ".state/run.json"}},
        "features": {"argocd": {"manage": False}},
        "decommission": {},
    }
    params[section][field] = bad_value

    results = build_input_validation_results(params)
    op_result = next(item for item in results if item["id"] == "preflight-input-operation")
    assert op_result["status"] == "fail"
    assert f"{expected_field} must be a boolean" == op_result["message"]
    # String "false" on restore_only must not emit spurious primary-hub errors
    assert all(
        item["status"] == "pass"
        for item in results
        if item["id"] in {"preflight-input-primary-context", "preflight-input-primary-kubeconfig"}
    )


@pytest.mark.parametrize(
    ("path_tuple", "expected_field"),
    [
        (("features", "argocd", "manage"), "features.argocd.manage"),
        (("features", "argocd", "resume_on_failure"), "features.argocd.resume_on_failure"),
        (("features", "argocd", "resume_only"), "features.argocd.resume_only"),
        (("execution", "checkpoint", "enabled"), "execution.checkpoint.enabled"),
        (("execution", "checkpoint", "reset"), "execution.checkpoint.reset"),
    ],
)
@pytest.mark.parametrize("bad_value", ["false", "true", 1, 0, None])
def test_nested_boolean_config_inputs_must_be_strict_booleans(path_tuple, expected_field, bad_value):
    """#463: Nested Argo CD and checkpoint boolean flags fail structured validation."""
    params: dict[str, Any] = {
        "hubs": {
            "primary": {"context": "primary-hub", "kubeconfig": "./kubeconfigs/primary"},
            "secondary": {"context": "secondary-hub", "kubeconfig": "./kubeconfigs/secondary"},
        },
        "operation": {"method": "passive", "activation_method": "patch", "old_hub_action": "secondary"},
        "execution": {"mode": "execute", "checkpoint": {"enabled": False, "path": ""}},
        "features": {"argocd": {"manage": False}},
        "decommission": {},
    }
    cursor = params
    for key in path_tuple[:-1]:
        cursor = cursor[key]
    cursor[path_tuple[-1]] = bad_value

    results = build_input_validation_results(params)
    op_result = next(item for item in results if item["id"] == "preflight-input-operation")
    assert op_result["status"] == "fail"
    assert f"{expected_field} must be a boolean" == op_result["message"]
    # String "false" on checkpoint.enabled must not emit bogus missing checkpoint.path error
    assert not any(item["id"] == "preflight-input-checkpoint-path" for item in results)


# --- #630: a partly supplied settings dictionary -------------------------------------

_SETTINGS_PARAMS = {
    "acm_switchover_operation": "operation",
    "acm_switchover_features": "features",
    "acm_switchover_execution": "execution",
    "acm_switchover_rbac_bootstrap": "rbac_bootstrap",
}


def _complete_settings() -> dict[str, dict]:
    """Every dictionary as the collection ships it: the example, plus the RBAC role default."""
    collection = pathlib.Path(acm_input_validate.__file__).parents[2]
    example = yaml.safe_load((collection / "examples/group_vars/all.yml").read_text(encoding="utf-8"))
    rbac = yaml.safe_load((collection / "roles/rbac_bootstrap/defaults/main.yml").read_text(encoding="utf-8"))
    return {
        "operation": example["acm_switchover_operation"],
        "features": example["acm_switchover_features"],
        "execution": example["acm_switchover_execution"],
        "rbac_bootstrap": rbac["acm_switchover_rbac_bootstrap"],
    }


def _without(value: dict, dotted: str) -> dict:
    copy = json.loads(json.dumps(value))
    cursor = copy
    *parents, leaf = dotted.split(".")
    for part in parents:
        cursor = cursor[part]
    del cursor[leaf]
    return copy


def _settings_failures(params: dict) -> list[dict]:
    return [item for item in build_settings_validation_results(params) if item["status"] == "fail"]


def _every_documented_key():
    for name, keys in SETTINGS_DICTIONARY_KEYS.items():
        for key in keys:
            yield pytest.param(name, key, id=f"{name}.{key}")


@pytest.mark.parametrize(("name", "key"), list(_every_documented_key()))
def test_a_dictionary_missing_one_documented_key_is_refused_naming_it(name, key):
    params = _complete_settings()
    param = _SETTINGS_PARAMS[name]
    params[param] = _without(params[param], key)

    failures = _settings_failures(params)

    assert [item["id"] for item in failures] == [f"preflight-input-settings-{param.replace('_', '-')}"]
    message = failures[0]["message"]
    assert message.startswith(f"{name} is missing {key}.")
    assert failures[0]["severity"] == "critical"


def test_the_shipped_dictionaries_pass_the_settings_check():
    results = build_settings_validation_results(_complete_settings())

    assert summarize_input_validation(results)["passed"]
    assert sorted(item["id"] for item in results) == [
        "preflight-input-settings-execution",
        "preflight-input-settings-features",
        "preflight-input-settings-operation",
        "preflight-input-settings-rbac-bootstrap",
    ]


def test_every_missing_key_of_every_dictionary_is_named():
    params = _complete_settings()
    params["execution"] = {"mode": "execute", "checkpoint": {"enabled": False, "path": ".state/run.json"}}
    params["features"] = _without(_without(params["features"], "token_expiry_warning_hours"), "argocd.manage")

    failures = {item["id"]: item["message"] for item in _settings_failures(params)}

    assert set(failures) == {"preflight-input-settings-execution", "preflight-input-settings-features"}
    assert failures["preflight-input-settings-features"].startswith(
        "acm_switchover_features is missing token_expiry_warning_hours, argocd.manage."
    )
    supplied = {"mode", "checkpoint.enabled", "checkpoint.path"}
    missing = [key for key in SETTINGS_DICTIONARY_KEYS["acm_switchover_execution"] if key not in supplied]
    assert failures["preflight-input-settings-execution"].startswith(
        f"acm_switchover_execution is missing {', '.join(missing)}."
    )


def test_the_refusal_explains_why_and_where_to_copy_from():
    params = _complete_settings()
    params["features"] = _without(params["features"], "token_expiry_warning_hours")

    message = _settings_failures(params)[0]["message"]

    assert "replaces the whole dictionary" in message
    assert "examples/group_vars/all.yml" in message


def test_an_omitted_dictionary_is_not_checked():
    results = build_settings_validation_results({"execution": _complete_settings()["execution"]})

    assert [item["id"] for item in results] == ["preflight-input-settings-execution"]
    assert summarize_input_validation(results)["passed"]


@pytest.mark.parametrize("bad_value", [[], "execute", 1])
def test_a_settings_value_that_is_not_a_dictionary_is_refused(bad_value):
    failures = _settings_failures({"execution": bad_value})

    assert [item["message"] for item in failures] == ["acm_switchover_execution must be a dictionary"]


def test_a_nested_section_that_is_not_a_dictionary_names_its_keys():
    params = {"execution": {**_complete_settings()["execution"], "timeouts": None}}

    message = _settings_failures(params)[0]["message"]

    assert message.startswith(
        "acm_switchover_execution is missing timeouts.klusterlet_request_seconds, "
        "timeouts.klusterlet_worker_seconds, timeouts.klusterlet_recheck_seconds, "
        "timeouts.klusterlet_recheck_interval_seconds."
    )


def test_extra_keys_are_not_refused():
    # operation.decommission (the standalone discriminator), allow_zero_managed_clusters and
    # execution.run_id are read but not table rows; only a missing key is refused.
    params = _complete_settings()
    params["operation"] = {**params["operation"], "decommission": True, "allow_zero_managed_clusters": False}
    params["execution"] = {**params["execution"], "run_id": "run-1"}

    assert not _settings_failures(params)


class _ModuleExit(SystemExit):
    def __init__(self, results):
        super().__init__(0)
        self.results = results


def _run_module(monkeypatch, args: dict) -> dict:
    from ansible.module_utils import basic
    from ansible.module_utils.basic import AnsibleModule as RealAnsibleModule

    class Capturing(RealAnsibleModule):
        def exit_json(self, **kwargs):
            raise _ModuleExit(kwargs)

        def fail_json(self, **kwargs):
            raise _ModuleExit({**kwargs, "failed": True})

    monkeypatch.setattr(acm_input_validate, "AnsibleModule", Capturing)
    monkeypatch.setattr(basic, "_ANSIBLE_ARGS", json.dumps({"ANSIBLE_MODULE_ARGS": args}).encode("utf-8"))
    if hasattr(basic, "_ANSIBLE_PROFILE"):
        monkeypatch.setattr(basic, "_ANSIBLE_PROFILE", "legacy")
    with pytest.raises(_ModuleExit) as exited:
        acm_input_validate.main()
    return exited.value.results


def test_the_settings_scope_needs_no_hub_or_operation(monkeypatch):
    params = _complete_settings()
    result = _run_module(
        monkeypatch,
        {"scope": "settings", "rbac_bootstrap": params["rbac_bootstrap"], "execution": params["execution"]},
    )

    assert result.get("failed") is not True
    assert result["passed"] is True and result["changed"] is False


def test_the_settings_scope_reports_a_partial_dictionary(monkeypatch):
    result = _run_module(monkeypatch, {"scope": "settings", "rbac_bootstrap": {"role": "operator"}})

    assert result["failed"] is True
    assert result["passed"] is False
    message = (
        "acm_switchover_rbac_bootstrap is missing include_decommission, include_import_secret_read, "
        "generate_kubeconfigs, validate_permissions, token_duration, output_dir."
    )
    assert result["results"][0]["message"].startswith(message)
    assert message in result["msg"]


def test_the_inputs_scope_still_requires_every_input(monkeypatch):
    result = _run_module(monkeypatch, {"execution": _complete_settings()["execution"]})

    assert result["failed"] is True
    assert "hubs" in result["msg"] and "operation" in result["msg"] and "features" in result["msg"]


def test_input_validate_module_declares_the_settings_options():
    documentation = yaml.safe_load(acm_input_validate.DOCUMENTATION)

    assert documentation["options"]["scope"]["choices"] == ["inputs", "settings"]
    assert documentation["options"]["scope"]["default"] == "inputs"
    assert documentation["options"]["rbac_bootstrap"]["type"] == "dict"
    for option in ("hubs", "operation", "execution", "features"):
        assert documentation["options"][option]["required"] is False
