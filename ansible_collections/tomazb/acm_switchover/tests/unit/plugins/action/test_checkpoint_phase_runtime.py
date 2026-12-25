# SPDX-License-Identifier: MIT
"""Tests for checkpoint_phase and artifact runtime helpers."""

import errno
import json
import os
import pathlib
import sys
import types
from datetime import datetime, timezone
from typing import Any
from unittest.mock import MagicMock, call, mock_open, patch

import pytest
import yaml
from ansible.errors import AnsibleActionFail
from ansible.parsing.dataloader import DataLoader
from ansible.template import Templar

from ansible_collections.tomazb.acm_switchover.plugins.action import checkpoint_phase
from ansible_collections.tomazb.acm_switchover.plugins.action.checkpoint_phase import (
    ActionModule,
    build_phase_transition,
)
from ansible_collections.tomazb.acm_switchover.plugins.module_utils.artifacts import (
    build_report_ref,
)
from ansible_collections.tomazb.acm_switchover.plugins.module_utils.checkpoint import (
    build_operation_identity,
    checkpoint_facts,
    teardown_key,
)
from ansible_collections.tomazb.acm_switchover.plugins.module_utils.validation import (
    validate_operation_inputs,
)
from ansible_collections.tomazb.acm_switchover.plugins.plugin_utils.protected_inputs import (
    REFUSAL_CONFIRMATION,
    REFUSAL_RESERVED_INPUT,
    REFUSAL_RESULT_KEY,
)
from ansible_collections.tomazb.acm_switchover.tests.unit.plugins.action.argocd_replay_helpers import (
    complete_replay,
    in_recovery_file,
)

try:
    from ansible.template import trust_as_template

    OMIT: dict[str, str] = {}  # the templar knows the real omit, and drops a key that renders to it
except ImportError:  # ansible-core < 2.19
    # Every task gets omit as this text, and a key that renders to it is dropped from module arguments only.
    OMIT = {"omit": "__omit_place_holder__0123456789abcdef"}

    def trust_as_template(value):
        return value


# The version the running collection declares. Read here, not from the plugin under test.
_COLLECTION_VERSION = yaml.safe_load(
    (pathlib.Path(checkpoint_phase.__file__).resolve().parents[2] / "galaxy.yml").read_text(encoding="utf-8")
)["version"]


def _controller_module_task_vars(task_vars: dict | None = None) -> dict:
    """Match ActionModule._task_vars_for_controller_module for auto interpreters."""
    effective = dict(task_vars or {})
    effective["ansible_python_interpreter"] = sys.executable
    return effective


def _templated(mode: str) -> str:
    """A mode supplied as a template, as extra vars hold it: the action gets this text, not the value."""
    return trust_as_template("{{ rendered_%s }}" % mode)


_OMITTED = trust_as_template("{{ nowhere_defined | default(omit) }}")
# The whole mapping as one template: an alias, and a mapping the template builds.
_OMITTED_IN_WHOLE = [
    trust_as_template("{{ execution_omitted }}"),
    trust_as_template("{{ execution_without_mode | combine({'mode': nowhere_defined | default(omit)}) }}"),
]


def _mode_templar(**supplied) -> Templar:
    """Ansible's own templar, knowing the variables the templated modes of this file name."""
    modes = ("execute", "dry_run", "validate")
    return Templar(
        loader=DataLoader(),
        variables={
            **{f"rendered_{mode}": mode for mode in modes},
            **{f"execution_{mode}": {"mode": _templated(mode)} for mode in modes},
            "rendered_typo": "Execute",
            "rendered_empty": "",
            "rendered_null": None,
            "rendered_list": ["dry_run"],
            "execution_omitted": {"mode": _OMITTED},
            "execution_without_mode": {"report_dir": "./artifacts"},
            **OMIT,
            **supplied,
        },
    )


@pytest.fixture(autouse=True)
def _module_environment_checked_elsewhere(monkeypatch):
    """#669: the K8S_AUTH_* module-environment check before each live identity read has its own
    tests (test_checkpoint_phase_k8s_auth_env.py); the tests here pin the read itself."""
    monkeypatch.setattr(
        checkpoint_phase.ActionModule,
        "_refuse_k8s_auth_in_module_environment",
        lambda self, role, module_task_vars, tmp: None,
    )


def _make_checkpoint_action(task_args):
    from unittest.mock import MagicMock

    from ansible_collections.tomazb.acm_switchover.plugins.action.checkpoint_phase import (
        ActionModule,
    )

    task = MagicMock()
    task.async_val = 0
    task.args = task_args
    play_context = MagicMock()
    play_context.check_mode = False
    return ActionModule(
        task=task,
        connection=MagicMock(),
        play_context=play_context,
        loader=MagicMock(),
        templar=_mode_templar(),
        shared_loader_obj=MagicMock(),
    )


def _task_vars_for_mode(mode):
    return {"acm_switchover_execution": {"mode": mode}}


def _task_vars_with_operation_identity(mode="execute", collection_version=None):
    task_vars = {
        "acm_switchover_execution": {"mode": mode},
        "acm_switchover_hubs": {
            "primary": {
                "context": "primary-hub",
                "kubeconfig": "./kubeconfigs/primary",
                "cluster_uid": "uid-primary",
            },
            "secondary": {
                "context": "secondary-hub",
                "kubeconfig": "./kubeconfigs/secondary",
                "cluster_uid": "uid-secondary",
            },
        },
        "acm_switchover_operation": {
            "method": "passive",
            "activation_method": "patch",
            "restore_only": False,
            "old_hub_action": "secondary",
        },
        "acm_switchover_hub_identities": {
            "primary": {"cluster_uid": "uid-primary"},
            "secondary": {"cluster_uid": "uid-secondary"},
        },
    }
    if collection_version is not None:
        task_vars["acm_switchover_collection_version"] = collection_version
    return task_vars


def _canonical_normal_operation_identity():
    task_vars = _task_vars_with_operation_identity(collection_version=_COLLECTION_VERSION)
    return build_operation_identity(
        hubs=task_vars["acm_switchover_hubs"],
        operation=task_vars["acm_switchover_operation"],
        collection_version=task_vars["acm_switchover_collection_version"],
        hub_identities=task_vars["acm_switchover_hub_identities"],
    )


_MCO_KEY = teardown_key(
    "observability.open-cluster-management.io/v1beta2",
    "MultiClusterObservability",
    None,
    "observability",
)


def _checkpoint_with_lifecycle(*, operational_data=None) -> dict:
    return {
        "schema_version": "2.0",
        "phase": "finalization",
        "phase_status": "enter",
        "completed_phases": [
            "preflight",
            "primary_prep",
            "activation",
            "post_activation",
        ],
        "operational_data": dict(operational_data or {"existing": "keep"}),
        "operation_identity": _canonical_normal_operation_identity(),
        "errors": [],
        "report_refs": [],
        "created_at": "2026-01-01T00:00:00+00:00",
        "updated_at": "2026-01-01T00:00:00+00:00",
    }


def _write_checkpoint_with_lifecycle(tmp_path, *, operational_data=None):
    path = tmp_path / "checkpoint.json"
    checkpoint = _checkpoint_with_lifecycle(operational_data=operational_data)
    path.write_text(json.dumps(checkpoint), encoding="utf-8")
    return path, checkpoint


def _namespace_result(uid):
    return {
        "changed": False,
        "resources": [
            {
                "apiVersion": "v1",
                "kind": "Namespace",
                "metadata": {"name": "kube-system", "uid": uid},
            }
        ],
    }


def _identity_barrier_args(tmp_path, *, mode="execute", enabled=True, restore_only=False):
    hubs = {
        "secondary": {
            "context": "secondary-hub",
            "kubeconfig": "./kubeconfigs/secondary",
            "cluster_uid": "INJECTED-HUB-SECONDARY",
            "unrelated": "INJECTED-ARBITRARY-SECONDARY",
        }
    }
    if not restore_only:
        hubs["primary"] = {
            "context": "primary-hub",
            "kubeconfig": "./kubeconfigs/primary",
            "cluster_uid": "INJECTED-HUB-PRIMARY",
            "unrelated": "INJECTED-ARBITRARY-PRIMARY",
        }
    return {
        "identity_barrier": True,
        "phase": "preflight",
        "status": "enter",
        "checkpoint": {
            "enabled": enabled,
            "backend": "file",
            "path": str(tmp_path / "checkpoint.json"),
        },
        "hubs": hubs,
        "operation": {
            "method": "full" if restore_only else "passive",
            "activation_method": "patch",
            "restore_only": restore_only,
            "old_hub_action": "none" if restore_only else "secondary",
        },
        "execution": {"mode": mode},
        "test_overrides": {},
    }


def _run_barrier_with_live_uids(action, task_vars, primary_uid="LIVE-PRIMARY", secondary_uid="LIVE-SECONDARY"):
    action._execute_module = MagicMock(side_effect=[_namespace_result(primary_uid), _namespace_result(secondary_uid)])
    return action.run(task_vars=task_vars)


def _run_full_reset_at_the_barrier(tmp_path):
    """checkpoint.reset: true where it applies: the executing preflight barrier (#681 round 10)."""
    args = _identity_barrier_args(tmp_path)
    args["checkpoint"]["reset"] = True
    return _run_barrier_with_live_uids(_make_checkpoint_action(args), _task_vars_for_mode("execute"))


def test_data_only_read_returns_validated_teardown_records_without_changing_lifecycle(
    tmp_path,
):
    record = {"expected_uid": "mco-uid-1", "phase": "delete_started"}
    path, before = _write_checkpoint_with_lifecycle(
        tmp_path,
        operational_data={"decommission_teardown_records": {_MCO_KEY: record}},
    )
    action = _make_checkpoint_action(
        {
            "checkpoint": {"enabled": True, "backend": "file", "path": str(path)},
            "read_facts": True,
        }
    )

    result = action.run(task_vars=_task_vars_for_mode("execute"))

    assert result["changed"] is False
    assert result["facts"]["teardown_records"] == {_MCO_KEY: record}
    assert json.loads(path.read_text(encoding="utf-8")) == before


@pytest.mark.parametrize("malformed", [None, "bogus"])
def test_data_only_authoritative_read_rejects_malformed_operational_data_without_writing(tmp_path, malformed):
    path, before = _write_checkpoint_with_lifecycle(tmp_path)
    before["operational_data"] = malformed
    path.write_text(json.dumps(before), encoding="utf-8")
    action = _make_checkpoint_action(
        {
            "checkpoint": {"enabled": True, "backend": "file", "path": str(path)},
            "read_facts": True,
        }
    )

    result = action.run(task_vars=_task_vars_for_mode("execute"))

    assert result["failed"] is True
    assert result.get("changed", False) is False
    assert json.loads(path.read_text(encoding="utf-8")) == before


def test_data_only_teardown_write_preserves_phase_status_completion_and_identity(
    tmp_path,
):
    path, before = _write_checkpoint_with_lifecycle(tmp_path)
    action = _make_checkpoint_action(
        {
            "checkpoint": {"enabled": True, "backend": "file", "path": str(path)},
            "teardown_record": {
                "key": _MCO_KEY,
                "expected_uid": "mco-uid-1",
                "phase": "delete_started",
            },
        }
    )

    result = action.run(task_vars=_task_vars_for_mode("execute"))
    saved = json.loads(path.read_text(encoding="utf-8"))

    assert result["changed"] is True
    assert saved["operational_data"]["decommission_teardown_records"][_MCO_KEY] == {
        "expected_uid": "mco-uid-1",
        "phase": "delete_started",
    }
    for field in ("phase", "phase_status", "completed_phases", "operation_identity"):
        assert saved[field] == before[field]


@pytest.mark.parametrize("mode,check_mode", [("dry_run", False), ("execute", True)])
def test_data_only_teardown_write_is_non_mutating_in_preview_modes(tmp_path, mode, check_mode):
    path, before = _write_checkpoint_with_lifecycle(tmp_path)
    action = _make_checkpoint_action(
        {
            "checkpoint": {"enabled": True, "backend": "file", "path": str(path)},
            "teardown_record": {
                "key": _MCO_KEY,
                "expected_uid": "mco-uid-1",
                "phase": "delete_started",
            },
        }
    )
    action._play_context.check_mode = check_mode

    result = action.run(task_vars=_task_vars_for_mode(mode))

    assert result["changed"] is False
    assert json.loads(path.read_text(encoding="utf-8")) == before


def test_build_phase_transition_marks_completion():
    transition = build_phase_transition(
        checkpoint={"completed_phases": ["preflight"]},
        phase="activation",
        status="pass",
    )
    assert transition["completed_phases"] == ["preflight", "activation"]
    assert transition["phase_status"] == "pass"


def test_build_phase_transition_does_not_mark_on_fail():
    transition = build_phase_transition(
        checkpoint={"completed_phases": ["preflight"]},
        phase="activation",
        status="fail",
    )
    assert transition["completed_phases"] == ["preflight"]
    assert transition["phase_status"] == "fail"


def test_build_phase_transition_removes_failed_phase_from_completed_phases():
    transition = build_phase_transition(
        checkpoint={"completed_phases": ["preflight", "primary_prep", "activation"]},
        phase="activation",
        status="fail",
    )
    assert transition["completed_phases"] == ["preflight", "primary_prep"]
    assert transition["phase_status"] == "fail"


def test_build_phase_transition_fail_preserves_unrelated_completed_phases():
    transition = build_phase_transition(
        checkpoint={
            "completed_phases": [
                "preflight",
                "primary_prep",
                "activation",
                "post_activation",
            ]
        },
        phase="activation",
        status="fail",
    )
    assert transition["completed_phases"] == [
        "preflight",
        "primary_prep",
        "post_activation",
    ]


def test_build_phase_transition_resets_completed_phase():
    transition = build_phase_transition(
        checkpoint={"completed_phases": ["preflight", "primary_prep", "activation"]},
        phase="primary_prep",
        status="reset",
    )
    assert transition["completed_phases"] == ["preflight", "activation"]
    assert transition["phase_status"] == "reset"


def test_build_phase_transition_handles_missing_completed_phases():
    transition = build_phase_transition(checkpoint={}, phase="preflight", status="pass")
    assert transition["completed_phases"] == ["preflight"]


def test_build_report_ref_returns_expected_keys():
    ref = build_report_ref(path="/reports/activation.json", phase="activation")
    assert ref == {
        "phase": "activation",
        "path": "/reports/activation.json",
        "kind": "json-report",
    }


def test_action_module_persists_phase_status_on_pass(tmp_path):
    """Verify the ActionModule writes phase_status into the checkpoint dict."""
    import json
    from unittest.mock import MagicMock

    from ansible_collections.tomazb.acm_switchover.plugins.action.checkpoint_phase import (
        ActionModule,
    )

    checkpoint_file = tmp_path / "checkpoint.json"
    checkpoint_file.write_text(
        json.dumps(
            {
                "schema_version": "2.0",
                "completed_phases": ["preflight"],
                "operational_data": {},
                "operation_identity": _canonical_normal_operation_identity(),
                "errors": [],
                "report_refs": [],
                "updated_at": "2026-01-01T00:00:00+00:00",
            }
        )
    )

    task = MagicMock()
    task.async_val = 0
    task.args = {
        "phase": "activation",
        "checkpoint": {
            "enabled": True,
            "backend": "file",
            "path": str(checkpoint_file),
        },
        "status": "pass",
    }

    action = ActionModule(
        task=task,
        connection=MagicMock(),
        play_context=MagicMock(),
        loader=MagicMock(),
        templar=_mode_templar(),
        shared_loader_obj=MagicMock(),
    )

    result = action.run(task_vars=_task_vars_for_mode("execute"))
    assert result["checkpoint"]["phase_status"] == "pass"
    assert "activation" in result["checkpoint"]["completed_phases"]

    saved = json.loads(checkpoint_file.read_text())
    assert saved["phase_status"] == "pass"


def test_action_module_merges_operational_data_on_pass(tmp_path):
    """checkpoint_phase should merge operational_data updates into persisted state."""
    import json
    from unittest.mock import MagicMock

    from ansible_collections.tomazb.acm_switchover.plugins.action.checkpoint_phase import (
        ActionModule,
    )

    checkpoint_file = tmp_path / "checkpoint.json"
    checkpoint_file.write_text(
        json.dumps(
            {
                "schema_version": "2.0",
                "completed_phases": ["preflight"],
                "operational_data": {"existing": "keep"},
                "operation_identity": _canonical_normal_operation_identity(),
                "errors": [],
                "report_refs": [],
                "updated_at": "2026-01-01T00:00:00+00:00",
            }
        )
    )

    task = MagicMock()
    task.async_val = 0
    task.args = {
        "phase": "activation",
        "checkpoint": {
            "enabled": True,
            "backend": "file",
            "path": str(checkpoint_file),
        },
        "status": "pass",
        "operational_data": {"backup_schedule_enabled_at": "2026-04-16T10:00:00Z"},
    }

    action = ActionModule(
        task=task,
        connection=MagicMock(),
        play_context=MagicMock(),
        loader=MagicMock(),
        templar=_mode_templar(),
        shared_loader_obj=MagicMock(),
    )

    result = action.run(task_vars=_task_vars_for_mode("execute"))
    assert result["checkpoint"]["operational_data"] == {
        "existing": "keep",
        "backup_schedule_enabled_at": "2026-04-16T10:00:00Z",
    }

    saved = json.loads(checkpoint_file.read_text())
    assert saved["operational_data"] == {
        "existing": "keep",
        "backup_schedule_enabled_at": "2026-04-16T10:00:00Z",
    }


def test_action_module_does_not_overwrite_operational_data_with_empty_strings(tmp_path):
    """checkpoint_phase should ignore empty-string operational_data updates."""
    import json
    from unittest.mock import MagicMock

    from ansible_collections.tomazb.acm_switchover.plugins.action.checkpoint_phase import (
        ActionModule,
    )

    checkpoint_file = tmp_path / "checkpoint.json"
    checkpoint_file.write_text(
        json.dumps(
            {
                "schema_version": "2.0",
                "completed_phases": ["preflight"],
                "operational_data": {"backup_schedule_enabled_at": "2026-04-16T10:00:00Z"},
                "operation_identity": _canonical_normal_operation_identity(),
                "errors": [],
                "report_refs": [],
                "updated_at": "2026-01-01T00:00:00+00:00",
            }
        )
    )

    task = MagicMock()
    task.async_val = 0
    task.args = {
        "phase": "activation",
        "checkpoint": {
            "enabled": True,
            "backend": "file",
            "path": str(checkpoint_file),
        },
        "status": "fail",
        "error": "dry-run failure",
        "operational_data": {"backup_schedule_enabled_at": ""},
    }

    action = ActionModule(
        task=task,
        connection=MagicMock(),
        play_context=MagicMock(),
        loader=MagicMock(),
        templar=_mode_templar(),
        shared_loader_obj=MagicMock(),
    )

    result = action.run(task_vars=_task_vars_for_mode("execute"))
    assert result["checkpoint"]["operational_data"]["backup_schedule_enabled_at"] == "2026-04-16T10:00:00Z"

    saved = json.loads(checkpoint_file.read_text())
    assert saved["operational_data"]["backup_schedule_enabled_at"] == "2026-04-16T10:00:00Z"


def test_action_module_persists_phase_status_on_fail(tmp_path):
    """Verify phase_status is 'fail' when status is fail."""
    import json
    from unittest.mock import MagicMock

    from ansible_collections.tomazb.acm_switchover.plugins.action.checkpoint_phase import (
        ActionModule,
    )

    checkpoint_file = tmp_path / "checkpoint.json"
    checkpoint_file.write_text(
        json.dumps(
            {
                "schema_version": "2.0",
                "completed_phases": ["preflight"],
                "operational_data": {},
                "operation_identity": _canonical_normal_operation_identity(),
                "errors": [],
                "report_refs": [],
                "updated_at": "2026-01-01T00:00:00+00:00",
            }
        )
    )

    task = MagicMock()
    task.async_val = 0
    task.args = {
        "phase": "activation",
        "checkpoint": {
            "enabled": True,
            "backend": "file",
            "path": str(checkpoint_file),
        },
        "status": "fail",
        "error": "test error",
    }

    action = ActionModule(
        task=task,
        connection=MagicMock(),
        play_context=MagicMock(),
        loader=MagicMock(),
        templar=_mode_templar(),
        shared_loader_obj=MagicMock(),
    )

    result = action.run(task_vars=_task_vars_for_mode("execute"))
    assert result["checkpoint"]["phase_status"] == "fail"
    assert "activation" not in result["checkpoint"]["completed_phases"]


def test_action_module_fail_prunes_previously_completed_phase(tmp_path):
    checkpoint_file = tmp_path / "checkpoint.json"
    checkpoint_file.write_text(
        json.dumps(
            {
                "schema_version": "2.0",
                "completed_phases": ["preflight", "primary_prep", "activation"],
                "operational_data": {},
                "operation_identity": _canonical_normal_operation_identity(),
                "errors": [],
                "report_refs": [],
                "updated_at": "2026-01-01T00:00:00+00:00",
            }
        )
    )

    action = _make_checkpoint_action(
        {
            "phase": "activation",
            "checkpoint": {
                "enabled": True,
                "backend": "file",
                "path": str(checkpoint_file),
            },
            "status": "fail",
            "error": "activation retry failed",
        }
    )

    result = action.run(task_vars=_task_vars_for_mode("execute"))

    assert result["checkpoint"]["phase_status"] == "fail"
    assert result["checkpoint"]["completed_phases"] == ["preflight", "primary_prep"]
    saved = json.loads(checkpoint_file.read_text())
    assert saved["completed_phases"] == ["preflight", "primary_prep"]


def test_action_module_persists_checkpoint_reset_without_error(tmp_path):
    """status=reset should remove the phase from completed_phases and persist it."""
    import json
    from unittest.mock import MagicMock

    from ansible_collections.tomazb.acm_switchover.plugins.action.checkpoint_phase import (
        ActionModule,
    )

    checkpoint_file = tmp_path / "checkpoint.json"
    checkpoint_file.write_text(
        json.dumps(
            {
                "schema_version": "2.0",
                "completed_phases": ["preflight", "primary_prep", "activation"],
                "operational_data": {"argocd_run_id": "run-1"},
                "operation_identity": _canonical_normal_operation_identity(),
                "errors": [],
                "report_refs": [],
                "updated_at": "2026-01-01T00:00:00+00:00",
            }
        )
    )

    task = MagicMock()
    task.async_val = 0
    task.args = {
        "phase": "primary_prep",
        "checkpoint": {
            "enabled": True,
            "backend": "file",
            "path": str(checkpoint_file),
        },
        "status": "reset",
        "error": "reset must not append errors",
    }

    action = ActionModule(
        task=task,
        connection=MagicMock(),
        play_context=MagicMock(),
        loader=MagicMock(),
        templar=_mode_templar(),
        shared_loader_obj=MagicMock(),
    )

    result = action.run(task_vars=_task_vars_for_mode("execute"))
    assert result["checkpoint"]["phase_status"] == "reset"
    assert result["checkpoint"]["completed_phases"] == ["preflight", "activation"]
    assert result["checkpoint"]["errors"] == []

    saved = json.loads(checkpoint_file.read_text())
    assert saved["phase_status"] == "reset"
    assert saved["completed_phases"] == ["preflight", "activation"]
    assert saved["errors"] == []


def test_action_module_check_mode_pass_leaves_existing_checkpoint_unchanged(tmp_path):
    checkpoint_file = tmp_path / "checkpoint.json"
    original = {
        "schema_version": "2.0",
        "phase": "preflight",
        "completed_phases": ["preflight"],
        "operational_data": {},
        "operation_identity": _canonical_normal_operation_identity(),
        "errors": [],
        "report_refs": [],
        "created_at": "2026-01-01T00:00:00+00:00",
        "updated_at": "2026-01-01T00:00:00+00:00",
    }
    checkpoint_file.write_text(json.dumps(original, indent=2))
    original_bytes = checkpoint_file.read_bytes()
    action = _make_checkpoint_action(
        {
            "phase": "activation",
            "checkpoint": {
                "enabled": True,
                "backend": "file",
                "path": str(checkpoint_file),
            },
            "status": "pass",
        }
    )

    action._play_context.check_mode = True
    result = action.run(task_vars={**_task_vars_for_mode("execute"), "ansible_check_mode": False})

    assert result["changed"] is False
    assert result["check_mode"] is True
    assert result["checkpoint"]["completed_phases"] == ["preflight"]
    assert checkpoint_file.read_bytes() == original_bytes


def test_action_module_play_context_check_mode_fail_leaves_existing_checkpoint_unchanged(
    tmp_path,
):
    checkpoint_file = tmp_path / "checkpoint.json"
    original = {
        "schema_version": "2.0",
        "phase": "activation",
        "completed_phases": ["preflight"],
        "operational_data": {},
        "operation_identity": _canonical_normal_operation_identity(),
        "errors": [],
        "report_refs": [],
        "created_at": "2026-01-01T00:00:00+00:00",
        "updated_at": "2026-01-01T00:00:00+00:00",
    }
    checkpoint_file.write_text(json.dumps(original, indent=2))
    original_bytes = checkpoint_file.read_bytes()
    action = _make_checkpoint_action(
        {
            "phase": "activation",
            "checkpoint": {
                "enabled": True,
                "backend": "file",
                "path": str(checkpoint_file),
            },
            "status": "fail",
            "error": "planned failure",
        }
    )
    action._play_context.check_mode = True

    result = action.run(task_vars=_task_vars_for_mode("execute"))

    assert result["changed"] is False
    assert result["check_mode"] is True
    assert result["checkpoint"]["errors"] == []
    assert "phase_status" not in result["checkpoint"]
    assert checkpoint_file.read_bytes() == original_bytes


def test_action_module_check_mode_and_dry_run_flags_are_non_exclusive(tmp_path):
    checkpoint_file = tmp_path / "checkpoint.json"
    original = {
        "schema_version": "2.0",
        "phase": "preflight",
        "completed_phases": ["preflight"],
        "operational_data": {},
        "operation_identity": _canonical_normal_operation_identity(),
        "errors": [],
        "report_refs": [],
        "created_at": "2026-01-01T00:00:00+00:00",
        "updated_at": "2026-01-01T00:00:00+00:00",
    }
    checkpoint_file.write_text(json.dumps(original, indent=2))
    original_bytes = checkpoint_file.read_bytes()
    action = _make_checkpoint_action(
        {
            "phase": "activation",
            "checkpoint": {
                "enabled": True,
                "backend": "file",
                "path": str(checkpoint_file),
            },
            "status": "pass",
        }
    )

    action._play_context.check_mode = True
    result = action.run(task_vars={**_task_vars_for_mode("dry_run"), "ansible_check_mode": False})

    assert result["changed"] is False
    assert result["check_mode"] is True
    assert result["dry_run"] is True
    assert checkpoint_file.read_bytes() == original_bytes


def test_identity_barrier_check_mode_does_not_create_missing_checkpoint(tmp_path):
    checkpoint_file = tmp_path / "missing-checkpoint.json"
    args = _identity_barrier_args(tmp_path)
    args["checkpoint"]["path"] = str(checkpoint_file)
    action = _make_checkpoint_action(args)
    action._execute_module = MagicMock(
        side_effect=[
            _namespace_result("LIVE-PRIMARY"),
            _namespace_result("LIVE-SECONDARY"),
        ]
    )

    action._play_context.check_mode = True
    result = action.run(task_vars={**_task_vars_for_mode("execute"), "ansible_check_mode": False})

    assert result["changed"] is False
    assert result["checkpoint"]["operation_identity"] is None
    assert result["hub_identities"]["primary"]["cluster_uid"] == "LIVE-PRIMARY"
    assert not checkpoint_file.exists()


def test_action_module_rejects_missing_phase(tmp_path):
    from unittest.mock import MagicMock

    from ansible_collections.tomazb.acm_switchover.plugins.action.checkpoint_phase import (
        ActionModule,
    )

    task = MagicMock()
    task.async_val = 0
    task.args = {
        "phase": "",
        "checkpoint": {
            "enabled": True,
            "backend": "file",
            "path": str(tmp_path / "checkpoint.json"),
        },
        "status": "pass",
    }

    action = ActionModule(
        task=task,
        connection=MagicMock(),
        play_context=MagicMock(),
        loader=MagicMock(),
        templar=_mode_templar(),
        shared_loader_obj=MagicMock(),
    )

    result = action.run(task_vars=_task_vars_for_mode("execute"))
    assert result["failed"] is True
    assert "Missing required checkpoint phase" in result["msg"]


def test_action_module_rejects_unknown_phase(tmp_path):
    from unittest.mock import MagicMock

    from ansible_collections.tomazb.acm_switchover.plugins.action.checkpoint_phase import (
        ActionModule,
    )

    task = MagicMock()
    task.async_val = 0
    task.args = {
        "phase": "bogus-phase",
        "checkpoint": {
            "enabled": True,
            "backend": "file",
            "path": str(tmp_path / "checkpoint.json"),
        },
        "status": "pass",
    }

    action = ActionModule(
        task=task,
        connection=MagicMock(),
        play_context=MagicMock(),
        loader=MagicMock(),
        templar=_mode_templar(),
        shared_loader_obj=MagicMock(),
    )

    result = action.run(task_vars=_task_vars_for_mode("execute"))
    assert result["failed"] is True
    assert "Invalid checkpoint phase" in result["msg"]


def test_action_module_reset_discards_previous_checkpoint_state_on_preflight_enter(
    tmp_path,
):
    import json

    checkpoint_file = tmp_path / "checkpoint.json"
    checkpoint_file.write_text(
        json.dumps(
            {
                "schema_version": "1.0",
                "phase": "activation",
                "completed_phases": ["preflight", "activation"],
                "operational_data": {"stale": True},
                "errors": [{"phase": "activation", "error": "boom"}],
                "report_refs": [
                    {
                        "phase": "activation",
                        "path": "/tmp/out.json",
                        "kind": "json-report",
                    }
                ],
                "updated_at": "2026-01-01T00:00:00+00:00",
            }
        )
    )

    result = _run_full_reset_at_the_barrier(tmp_path)
    assert result["checkpoint"]["phase"] == "preflight"
    assert result["checkpoint"]["completed_phases"] == []
    args = _identity_barrier_args(tmp_path)
    assert result["checkpoint"]["operation_identity"] == build_operation_identity(
        hubs={role: {"context": hub["context"]} for role, hub in args["hubs"].items()},
        operation=args["operation"],
        collection_version=_COLLECTION_VERSION,
        hub_identities={"primary": {"cluster_uid": "LIVE-PRIMARY"}, "secondary": {"cluster_uid": "LIVE-SECONDARY"}},
    )
    assert result["skipped_phase"] is False


def test_action_module_new_checkpoint_includes_operation_identity(tmp_path):
    args = _identity_barrier_args(tmp_path)
    action = _make_checkpoint_action(args)

    result = _run_barrier_with_live_uids(action, _task_vars_with_operation_identity())

    assert result["checkpoint"]["operation_identity"] == build_operation_identity(
        hubs={
            "primary": {"context": "primary-hub"},
            "secondary": {"context": "secondary-hub"},
        },
        operation=args["operation"],
        collection_version=_COLLECTION_VERSION,
        hub_identities={
            "primary": {"cluster_uid": "LIVE-PRIMARY"},
            "secondary": {"cluster_uid": "LIVE-SECONDARY"},
        },
    )


def test_action_module_enter_rejects_missing_identity_with_completed_phases(
    tmp_path,
):
    """Schema 2.0 checkpoint with completed phases but no operation_identity must fail closed."""
    import json

    checkpoint_file = tmp_path / "checkpoint.json"
    checkpoint_file.write_text(
        json.dumps(
            {
                "schema_version": "2.0",
                "phase": "preflight",
                "completed_phases": ["preflight"],
                "operational_data": {},
                "operation_identity": None,
                "errors": [],
                "report_refs": [],
                "updated_at": "2026-01-01T00:00:00+00:00",
            }
        )
    )
    action = _make_checkpoint_action(
        {
            "phase": "preflight",
            "checkpoint": {
                "enabled": True,
                "backend": "file",
                "path": str(checkpoint_file),
            },
            "status": "enter",
        }
    )

    task_vars = _task_vars_with_operation_identity()
    result = action.run(task_vars=task_vars)

    assert result["failed"] is True
    assert "no operation identity" in result["msg"].lower()
    assert "checkpoint.reset" in result["msg"]


def test_action_module_enter_backfills_identity_for_fresh_checkpoint(
    tmp_path,
):
    """The initial barrier may safely backfill a fresh schema 2.0 checkpoint."""
    import json

    checkpoint_file = tmp_path / "checkpoint.json"
    checkpoint_file.write_text(
        json.dumps(
            {
                "schema_version": "2.0",
                "phase": "preflight",
                "completed_phases": [],
                "operational_data": {},
                "operation_identity": None,
                "errors": [],
                "report_refs": [],
                "updated_at": "2026-01-01T00:00:00+00:00",
            }
        )
    )
    args = _identity_barrier_args(tmp_path)
    args["checkpoint"]["path"] = str(checkpoint_file)
    action = _make_checkpoint_action(args)

    result = _run_barrier_with_live_uids(action, _task_vars_with_operation_identity())

    assert result.get("failed") is not True
    assert result["checkpoint"]["operation_identity"] == build_operation_identity(
        hubs={
            "primary": {"context": "primary-hub"},
            "secondary": {"context": "secondary-hub"},
        },
        operation=args["operation"],
        collection_version=_COLLECTION_VERSION,
        hub_identities={
            "primary": {"cluster_uid": "LIVE-PRIMARY"},
            "secondary": {"cluster_uid": "LIVE-SECONDARY"},
        },
    )


def test_action_module_reset_is_not_reapplied_after_initial_preflight_enter(tmp_path):
    import json
    from unittest.mock import MagicMock

    from ansible_collections.tomazb.acm_switchover.plugins.action.checkpoint_phase import (
        ActionModule,
    )

    checkpoint_file = tmp_path / "checkpoint.json"
    checkpoint_file.write_text(
        json.dumps(
            {
                "schema_version": "1.0",
                "phase": "activation",
                "completed_phases": ["preflight", "activation"],
                "operational_data": {"stale": True},
                "errors": [{"phase": "activation", "error": "boom"}],
                "report_refs": [
                    {
                        "phase": "activation",
                        "path": "/tmp/out.json",
                        "kind": "json-report",
                    }
                ],
                "updated_at": "2026-01-01T00:00:00+00:00",
            }
        )
    )

    enter_result = _run_full_reset_at_the_barrier(tmp_path)
    assert enter_result["checkpoint"]["completed_phases"] == []

    pass_task = MagicMock()
    pass_task.async_val = 0
    pass_task.args = {
        "phase": "preflight",
        "checkpoint": {
            "enabled": True,
            "backend": "file",
            "path": str(checkpoint_file),
            "reset": True,
        },
        "status": "pass",
    }
    pass_action = ActionModule(
        task=pass_task,
        connection=MagicMock(),
        play_context=MagicMock(),
        loader=MagicMock(),
        templar=_mode_templar(),
        shared_loader_obj=MagicMock(),
    )
    pass_result = pass_action.run(task_vars=_task_vars_for_mode("execute"))
    assert pass_result["checkpoint"]["completed_phases"] == ["preflight"]

    activation_enter_task = MagicMock()
    activation_enter_task.async_val = 0
    activation_enter_task.args = {
        "phase": "activation",
        "checkpoint": {
            "enabled": True,
            "backend": "file",
            "path": str(checkpoint_file),
            "reset": True,
        },
        "status": "enter",
    }
    activation_enter_action = ActionModule(
        task=activation_enter_task,
        connection=MagicMock(),
        play_context=MagicMock(),
        loader=MagicMock(),
        templar=_mode_templar(),
        shared_loader_obj=MagicMock(),
    )
    activation_enter_result = activation_enter_action.run(task_vars=_task_vars_for_mode("execute"))

    assert activation_enter_result["checkpoint"]["completed_phases"] == ["preflight"]
    assert activation_enter_result["skipped_phase"] is False


def test_action_module_enter_persists_resume_start_phase_when_resuming(tmp_path):
    checkpoint_file = tmp_path / "checkpoint.json"
    checkpoint_file.write_text(
        json.dumps(
            {
                "schema_version": "2.0",
                "phase": "preflight",
                "completed_phases": ["preflight"],
                "operational_data": {},
                "operation_identity": _canonical_normal_operation_identity(),
                "errors": [],
                "report_refs": [],
                "updated_at": "2026-01-01T00:00:00+00:00",
            }
        ),
        encoding="utf-8",
    )

    action = _make_checkpoint_action(
        {
            "phase": "primary_prep",
            "checkpoint": {
                "enabled": True,
                "backend": "file",
                "path": str(checkpoint_file),
            },
            "status": "enter",
        }
    )

    result = action.run(task_vars=_task_vars_for_mode("execute"))

    assert result["skipped_phase"] is False
    assert result["checkpoint"]["operational_data"]["resume_summary"] == {
        "resume_start_phase": "primary_prep",
    }
    saved = json.loads(checkpoint_file.read_text(encoding="utf-8"))
    assert saved["operational_data"]["resume_summary"] == {
        "resume_start_phase": "primary_prep",
    }


def test_action_module_enter_recovers_from_non_mapping_operational_data(tmp_path):
    checkpoint_file = tmp_path / "checkpoint.json"
    checkpoint_file.write_text(
        json.dumps(
            {
                "schema_version": "2.0",
                "phase": "preflight",
                "completed_phases": ["preflight"],
                "operational_data": "bad-data",
                "operation_identity": _canonical_normal_operation_identity(),
                "errors": [],
                "report_refs": [],
                "updated_at": "2026-01-01T00:00:00+00:00",
            }
        ),
        encoding="utf-8",
    )

    action = _make_checkpoint_action(
        {
            "phase": "primary_prep",
            "checkpoint": {
                "enabled": True,
                "backend": "file",
                "path": str(checkpoint_file),
            },
            "status": "enter",
        }
    )

    result = action.run(task_vars=_task_vars_for_mode("execute"))

    assert result["skipped_phase"] is False
    assert result["checkpoint"]["operational_data"]["resume_summary"] == {
        "resume_start_phase": "primary_prep",
    }


def test_action_module_dry_run_pass_does_not_mutate_checkpoint_file(tmp_path):
    import json

    checkpoint_file = tmp_path / "checkpoint.json"
    original = {
        "schema_version": "2.0",
        "phase": "preflight",
        "completed_phases": ["preflight"],
        "operational_data": {"argocd_run_id": "run-1"},
        "operation_identity": _canonical_normal_operation_identity(),
        "errors": [],
        "report_refs": [],
        "updated_at": "2026-01-01T00:00:00+00:00",
    }
    checkpoint_file.write_text(json.dumps(original))
    action = _make_checkpoint_action(
        {
            "phase": "activation",
            "checkpoint": {
                "enabled": True,
                "backend": "file",
                "path": str(checkpoint_file),
            },
            "status": "pass",
            "operational_data": {"dry_run_key": "discard"},
            "report_ref": "/tmp/activation-report.json",
        }
    )

    result = action.run(task_vars=_task_vars_for_mode("dry_run"))

    assert result["changed"] is False
    assert "activation" not in result["checkpoint"]["completed_phases"]
    assert json.loads(checkpoint_file.read_text()) == original


def test_action_module_dry_run_fail_does_not_mutate_checkpoint_file(tmp_path):
    import json

    checkpoint_file = tmp_path / "checkpoint.json"
    original = {
        "schema_version": "2.0",
        "phase": "activation",
        "completed_phases": ["preflight"],
        "operational_data": {},
        "operation_identity": _canonical_normal_operation_identity(),
        "errors": [],
        "report_refs": [],
        "updated_at": "2026-01-01T00:00:00+00:00",
    }
    checkpoint_file.write_text(json.dumps(original))
    action = _make_checkpoint_action(
        {
            "phase": "activation",
            "checkpoint": {
                "enabled": True,
                "backend": "file",
                "path": str(checkpoint_file),
            },
            "status": "fail",
            "error": "dry-run failure",
        }
    )

    result = action.run(task_vars=_task_vars_for_mode("dry_run"))

    assert result["changed"] is False
    assert result["checkpoint"]["errors"] == []
    assert json.loads(checkpoint_file.read_text()) == original


def test_action_module_dry_run_reset_enter_does_not_mutate_checkpoint_file(tmp_path):
    checkpoint_file = tmp_path / "checkpoint.json"
    original = {
        "schema_version": "1.0",
        "phase": "activation",
        "completed_phases": ["preflight", "activation"],
        "operational_data": {"stale": True},
        "errors": [{"phase": "activation", "error": "boom"}],
        "report_refs": [
            {
                "phase": "activation",
                "path": "/tmp/out.json",
                "kind": "json-report",
            }
        ],
        "updated_at": "2026-01-01T00:00:00+00:00",
    }
    checkpoint_file.write_text(json.dumps(original))
    action = _make_checkpoint_action(
        {
            "phase": "preflight",
            "checkpoint": {
                "enabled": True,
                "backend": "file",
                "path": str(checkpoint_file),
                "reset": True,
            },
            "status": "enter",
        }
    )

    result = action.run(task_vars=_task_vars_for_mode("dry_run"))

    assert result["changed"] is False
    assert result["checkpoint"]["completed_phases"] == []
    assert result["skipped_phase"] is False
    assert json.loads(checkpoint_file.read_text()) == original


def test_action_module_validate_mode_does_not_mutate_checkpoint_file(tmp_path):
    checkpoint_file = tmp_path / "checkpoint.json"
    original = {
        "schema_version": "2.0",
        "phase": "preflight",
        "completed_phases": ["preflight"],
        "operational_data": {"argocd_run_id": "run-1"},
        "operation_identity": build_operation_identity(
            hubs=_task_vars_with_operation_identity()["acm_switchover_hubs"],
            operation=_task_vars_with_operation_identity()["acm_switchover_operation"],
        ),
        "errors": [],
        "report_refs": [],
        "updated_at": "2026-01-01T00:00:00+00:00",
    }
    checkpoint_file.write_text(json.dumps(original))
    action = _make_checkpoint_action(
        {
            "phase": "activation",
            "checkpoint": {
                "enabled": True,
                "backend": "file",
                "path": str(checkpoint_file),
            },
            "status": "pass",
            "operational_data": {"validate_key": "discard"},
        }
    )

    result = action.run(task_vars=_task_vars_with_operation_identity(mode="validate"))

    assert result["changed"] is False
    assert result["checkpoint"]["completed_phases"] == ["preflight"]
    assert json.loads(checkpoint_file.read_text()) == original


def test_action_module_validate_mode_does_not_skip_completed_phase_on_enter(tmp_path):
    checkpoint_file = tmp_path / "checkpoint.json"
    original = {
        "schema_version": "2.0",
        "phase": "preflight",
        "completed_phases": ["preflight"],
        "operation_identity": build_operation_identity(
            hubs=_task_vars_with_operation_identity()["acm_switchover_hubs"],
            operation=_task_vars_with_operation_identity()["acm_switchover_operation"],
        ),
        "operational_data": {},
        "errors": [],
        "report_refs": [],
        "updated_at": "2026-01-01T00:00:00+00:00",
    }
    checkpoint_file.write_text(json.dumps(original))
    action = _make_checkpoint_action(
        {
            "phase": "preflight",
            "checkpoint": {
                "enabled": True,
                "backend": "file",
                "path": str(checkpoint_file),
            },
            "status": "enter",
        }
    )

    result = action.run(task_vars=_task_vars_with_operation_identity(mode="validate"))

    assert result["changed"] is False
    assert result["skipped_phase"] is False
    assert result["checkpoint"]["completed_phases"] == ["preflight"]
    assert json.loads(checkpoint_file.read_text()) == original


def test_action_module_later_enter_carries_context_identity_from_checkpoint(tmp_path):
    checkpoint_file = tmp_path / "checkpoint.json"
    checkpoint_file.write_text(
        json.dumps(
            {
                "schema_version": "2.0",
                "phase": "preflight",
                "completed_phases": ["preflight"],
                "operational_data": {},
                "operation_identity": build_operation_identity(
                    hubs={
                        "primary": {
                            "context": "primary-hub",
                            "kubeconfig": "./kubeconfigs/primary",
                        },
                        "secondary": {
                            "context": "other-secondary",
                            "kubeconfig": "./kubeconfigs/secondary",
                        },
                    },
                    operation=_task_vars_with_operation_identity()["acm_switchover_operation"],
                    hub_identities={
                        "primary": {"cluster_uid": "uid-primary"},
                        "secondary": {"cluster_uid": "uid-secondary"},
                    },
                ),
                "errors": [],
                "report_refs": [],
                "updated_at": "2026-01-01T00:00:00+00:00",
            }
        )
    )
    action = _make_checkpoint_action(
        {
            "phase": "activation",
            "checkpoint": {
                "enabled": True,
                "backend": "file",
                "path": str(checkpoint_file),
            },
            "status": "enter",
        }
    )

    result = action.run(task_vars=_task_vars_with_operation_identity())

    assert result.get("failed") is not True
    assert result["checkpoint"]["operation_identity"]["secondary_context"] == "other-secondary"


def test_action_module_later_enter_carries_cluster_uid_from_checkpoint(tmp_path):
    checkpoint_file = tmp_path / "checkpoint.json"
    current_vars = _task_vars_with_operation_identity()
    checkpoint_hubs = {
        "primary": {"context": "primary-hub", "kubeconfig": "./kubeconfigs/primary"},
        "secondary": {
            "context": "secondary-hub",
            "kubeconfig": "./kubeconfigs/secondary",
        },
    }
    checkpoint_file.write_text(
        json.dumps(
            {
                "schema_version": "2.0",
                "phase": "preflight",
                "completed_phases": ["preflight"],
                "operational_data": {},
                "operation_identity": build_operation_identity(
                    hubs=checkpoint_hubs,
                    operation=current_vars["acm_switchover_operation"],
                    hub_identities={
                        "primary": {"cluster_uid": "uid-retargeted"},
                        "secondary": {"cluster_uid": "uid-secondary"},
                    },
                ),
                "errors": [],
                "report_refs": [],
                "updated_at": "2026-01-01T00:00:00+00:00",
            }
        )
    )
    action = _make_checkpoint_action(
        {
            "phase": "activation",
            "checkpoint": {
                "enabled": True,
                "backend": "file",
                "path": str(checkpoint_file),
            },
            "status": "enter",
        }
    )

    result = action.run(task_vars=current_vars)

    assert result.get("failed") is not True
    assert result["checkpoint"]["operation_identity"]["primary_cluster_uid"] == "uid-retargeted"


def test_action_module_later_pass_preserves_checkpoint_identity_without_task_var_revalidation(
    tmp_path,
):
    checkpoint_file = tmp_path / "checkpoint.json"
    original = {
        "schema_version": "2.0",
        "phase": "preflight",
        "completed_phases": ["preflight"],
        "operational_data": {},
        "operation_identity": build_operation_identity(
            hubs={
                "primary": {
                    "context": "primary-hub",
                    "kubeconfig": "./kubeconfigs/primary",
                },
                "secondary": {
                    "context": "other-secondary",
                    "kubeconfig": "./kubeconfigs/secondary",
                },
            },
            operation=_task_vars_with_operation_identity()["acm_switchover_operation"],
            hub_identities={
                "primary": {"cluster_uid": "uid-primary"},
                "secondary": {"cluster_uid": "uid-secondary"},
            },
        ),
        "errors": [],
        "report_refs": [],
        "updated_at": "2026-01-01T00:00:00+00:00",
    }
    checkpoint_file.write_text(json.dumps(original))
    action = _make_checkpoint_action(
        {
            "phase": "activation",
            "checkpoint": {
                "enabled": True,
                "backend": "file",
                "path": str(checkpoint_file),
            },
            "status": "pass",
        }
    )

    result = action.run(task_vars=_task_vars_with_operation_identity())

    assert result.get("failed") is not True
    assert result["checkpoint"]["operation_identity"] == original["operation_identity"]
    assert json.loads(checkpoint_file.read_text())["operation_identity"] == original["operation_identity"]


def test_action_module_rejects_unsafe_legacy_checkpoint_without_explicit_reset(
    tmp_path,
):
    checkpoint_file = tmp_path / "checkpoint.json"
    checkpoint_file.write_text(
        json.dumps(
            {
                "schema_version": "1.0",
                "phase": "activation",
                "completed_phases": ["preflight"],
                "operational_data": {},
                "errors": [],
                "report_refs": [],
                "updated_at": "2026-01-01T00:00:00+00:00",
            }
        )
    )
    action = _make_checkpoint_action(
        {
            "phase": "activation",
            "checkpoint": {
                "enabled": True,
                "backend": "file",
                "path": str(checkpoint_file),
            },
            "status": "enter",
        }
    )

    result = action.run(task_vars=_task_vars_with_operation_identity())

    assert result["failed"] is True
    assert "schema 1.0" in result["msg"]
    assert "reset" in result["msg"].lower()


def test_action_module_rejects_unsafe_legacy_checkpoint_on_fail_without_reset(
    tmp_path,
):
    checkpoint_file = tmp_path / "checkpoint.json"
    original = {
        "schema_version": "1.0",
        "phase": "activation",
        "completed_phases": ["preflight"],
        "operational_data": {},
        "errors": [],
        "report_refs": [],
        "updated_at": "2026-01-01T00:00:00+00:00",
    }
    checkpoint_file.write_text(json.dumps(original))
    action = _make_checkpoint_action(
        {
            "phase": "activation",
            "checkpoint": {
                "enabled": True,
                "backend": "file",
                "path": str(checkpoint_file),
            },
            "status": "fail",
            "error": "should not persist",
        }
    )

    result = action.run(task_vars=_task_vars_with_operation_identity())

    assert result["failed"] is True
    assert "schema 1.0" in result["msg"]
    assert json.loads(checkpoint_file.read_text()) == original


def test_action_module_reset_from_primary_prep_prunes_downstream_phases(tmp_path):
    checkpoint_file = tmp_path / "checkpoint.json"
    checkpoint_file.write_text(
        json.dumps(
            {
                "schema_version": "2.0",
                "phase": "finalization",
                "completed_phases": [
                    "preflight",
                    "primary_prep",
                    "activation",
                    "post_activation",
                    "finalization",
                ],
                "operational_data": {},
                "operation_identity": build_operation_identity(
                    hubs=_task_vars_with_operation_identity()["acm_switchover_hubs"],
                    operation=_task_vars_with_operation_identity()["acm_switchover_operation"],
                ),
                "errors": [],
                "report_refs": [],
                "updated_at": "2026-01-01T00:00:00+00:00",
            }
        )
    )
    action = _make_checkpoint_action(
        {
            "phase": "primary_prep",
            "checkpoint": {
                "enabled": True,
                "backend": "file",
                "path": str(checkpoint_file),
                "reset_from": "primary_prep",
            },
            "status": "enter",
        }
    )

    result = action.run(task_vars=_task_vars_with_operation_identity())

    assert result.get("failed") is not True
    assert result["checkpoint"]["completed_phases"] == ["preflight"]
    assert result["skipped_phase"] is False
    assert json.loads(checkpoint_file.read_text())["completed_phases"] == ["preflight"]


def test_action_module_reset_status_with_reset_from_prunes_downstream_phases(tmp_path):
    checkpoint_file = tmp_path / "checkpoint.json"
    checkpoint_file.write_text(
        json.dumps(
            {
                "schema_version": "2.0",
                "phase": "finalization",
                "completed_phases": [
                    "preflight",
                    "primary_prep",
                    "activation",
                    "post_activation",
                    "finalization",
                ],
                "operational_data": {},
                "operation_identity": build_operation_identity(
                    hubs=_task_vars_with_operation_identity()["acm_switchover_hubs"],
                    operation=_task_vars_with_operation_identity()["acm_switchover_operation"],
                ),
                "errors": [],
                "report_refs": [],
                "updated_at": "2026-01-01T00:00:00+00:00",
            }
        )
    )
    action = _make_checkpoint_action(
        {
            "phase": "primary_prep",
            "checkpoint": {
                "enabled": True,
                "backend": "file",
                "path": str(checkpoint_file),
                "reset_from": "primary_prep",
            },
            "status": "reset",
        }
    )

    result = action.run(task_vars=_task_vars_with_operation_identity())

    assert result["checkpoint"]["completed_phases"] == ["preflight"]
    assert result["checkpoint"]["phase_status"] == "reset"
    assert json.loads(checkpoint_file.read_text())["completed_phases"] == ["preflight"]


def test_action_module_preserves_corrupt_checkpoint_json_with_a_forensic_copy(tmp_path):
    """R4-04 amendment section 2: preserve the original and a forensic copy, then fail.

    The original stays in place so a later invocation cannot read the earlier
    corruption as "no checkpoint" (the pre-R4-04 behaviour moved it away).
    """
    checkpoint_file = tmp_path / "checkpoint.json"
    corrupt_text = '{"schema_version": "2.0", bad json'
    checkpoint_file.write_text(corrupt_text)
    fixed_now = datetime(2026, 4, 16, 12, 30, 45, tzinfo=timezone.utc)
    action = _make_checkpoint_action(
        {
            "phase": "preflight",
            "checkpoint": {
                "enabled": True,
                "backend": "file",
                "path": str(checkpoint_file),
            },
            "status": "enter",
        }
    )

    class FixedDateTime:
        @staticmethod
        def now(tz=None):
            return fixed_now

    with patch(
        "ansible_collections.tomazb.acm_switchover.plugins.action.checkpoint_phase.datetime",
        FixedDateTime,
    ):
        result = action.run(task_vars=_task_vars_with_operation_identity())

    forensic_path = f"{checkpoint_file}.corrupt-{fixed_now.strftime('%Y%m%dT%H%M%SZ')}"
    assert result["failed"] is True
    assert "corrupted" in result["msg"].lower()
    assert forensic_path in result["msg"]
    assert checkpoint_file.read_text() == corrupt_text
    assert pathlib.Path(forensic_path).read_text() == corrupt_text


def test_action_module_operation_identity_includes_collection_version_when_available(tmp_path):
    result = _run_full_reset_at_the_barrier(tmp_path)

    assert result["checkpoint"]["operation_identity"]["collection_version"] == _COLLECTION_VERSION


def test_action_module_rejects_unsafe_checkpoint_path_before_file_access():
    """checkpoint_phase must validate checkpoint.path before any filesystem call."""
    from unittest.mock import MagicMock

    from ansible_collections.tomazb.acm_switchover.plugins.action.checkpoint_phase import (
        ActionModule,
    )

    task = MagicMock()
    task.async_val = 0
    task.args = {
        "phase": "preflight",
        "checkpoint": {
            "enabled": True,
            "backend": "file",
            "path": "/etc/passwd",
            "reset": True,
        },
        "status": "enter",
    }

    action = ActionModule(
        task=task,
        connection=MagicMock(),
        play_context=MagicMock(),
        loader=MagicMock(),
        templar=_mode_templar(),
        shared_loader_obj=MagicMock(),
    )
    with patch.object(
        ActionModule,
        "_load_checkpoint",
        side_effect=AssertionError("_load_checkpoint should not be called"),
    ) as load_checkpoint, patch.object(
        ActionModule,
        "_save_checkpoint",
        side_effect=AssertionError("_save_checkpoint should not be called"),
    ) as save_checkpoint:
        result = action.run(task_vars=_task_vars_for_mode("execute"))

    assert result["failed"] is True
    assert "outside allowed directories" in result["msg"]
    load_checkpoint.assert_not_called()
    save_checkpoint.assert_not_called()


def test_action_module_rejects_checkpoint_path_relative_symlink_escape(tmp_path, monkeypatch):
    """Relative checkpoint paths must not escape the artifact tree through symlinked parents."""
    outside = tmp_path / "outside"
    outside.mkdir()
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    os.symlink(outside, workspace / "escape")
    monkeypatch.chdir(workspace)

    action = _make_checkpoint_action(
        {
            "phase": "preflight",
            "checkpoint": {
                "enabled": True,
                "backend": "file",
                "path": "escape/checkpoint.json",
            },
            "status": "enter",
        }
    )

    result = action.run(task_vars=_task_vars_for_mode("execute"))

    assert result["failed"] is True
    assert "symlink" in result["msg"]


def test_action_module_returns_actionable_error_for_unwritable_checkpoint_path(
    tmp_path,
):
    checkpoint_file = tmp_path / "checkpoint.json"

    with patch(
        "ansible_collections.tomazb.acm_switchover.plugins.action.checkpoint_phase.open",
        side_effect=PermissionError("Permission denied"),
        create=True,
    ):
        result = _run_full_reset_at_the_barrier(tmp_path)

    assert result["failed"] is True
    assert "cannot write checkpoint file" in result["msg"].lower()
    assert str(checkpoint_file) in result["msg"]
    assert "permission denied" in result["msg"].lower()


def test_action_module_enter_skips_already_completed_phase_without_changes(tmp_path):
    task_vars = _task_vars_with_operation_identity()
    checkpoint_file = tmp_path / "checkpoint.json"
    original = {
        "schema_version": "2.0",
        "phase": "activation",
        "completed_phases": ["preflight", "activation"],
        "operational_data": {"existing": "keep"},
        "operation_identity": build_operation_identity(
            hubs=task_vars["acm_switchover_hubs"],
            operation=task_vars["acm_switchover_operation"],
        ),
        "errors": [],
        "report_refs": [],
        "created_at": "2026-01-01T00:00:00+00:00",
        "updated_at": "2026-01-01T00:00:00+00:00",
    }
    checkpoint_file.write_text(json.dumps(original, indent=2))
    original_bytes = checkpoint_file.read_bytes()
    action = _make_checkpoint_action(
        {
            "phase": "activation",
            "checkpoint": {
                "enabled": True,
                "backend": "file",
                "path": str(checkpoint_file),
            },
            "status": "enter",
        }
    )

    result = action.run(task_vars=task_vars)

    assert result["changed"] is False
    assert result["skipped_phase"] is True
    assert result["checkpoint"]["completed_phases"] == ["preflight", "activation"]
    assert checkpoint_file.read_bytes() == original_bytes


def test_action_module_enter_normalizes_legacy_kubeconfig_identity_fields(tmp_path):
    task_vars = _task_vars_with_operation_identity()
    expected_identity = build_operation_identity(
        hubs=task_vars["acm_switchover_hubs"],
        operation=task_vars["acm_switchover_operation"],
    )
    checkpoint_file = tmp_path / "checkpoint.json"
    checkpoint_file.write_text(
        json.dumps(
            {
                "schema_version": "2.0",
                "phase": "preflight",
                "completed_phases": ["preflight"],
                "operational_data": {},
                "operation_identity": {
                    **expected_identity,
                    "primary_kubeconfig": "./legacy/primary",
                    "secondary_kubeconfig": "./legacy/secondary",
                },
                "errors": [],
                "report_refs": [],
                "created_at": "2026-01-01T00:00:00+00:00",
                "updated_at": "2026-01-01T00:00:00+00:00",
            }
        )
    )
    action = _make_checkpoint_action(
        {
            "phase": "activation",
            "checkpoint": {
                "enabled": True,
                "backend": "file",
                "path": str(checkpoint_file),
            },
            "status": "enter",
        }
    )

    fixed_now = datetime(2026, 5, 30, 13, 20, 0, tzinfo=timezone.utc)

    class FixedDateTime:
        @staticmethod
        def now(tz=None):
            return fixed_now

    with patch(
        "ansible_collections.tomazb.acm_switchover.plugins.action.checkpoint_phase.datetime",
        FixedDateTime,
    ):
        result = action.run(task_vars=task_vars)

    assert result.get("failed") is not True
    assert result["checkpoint"]["operation_identity"] == expected_identity
    saved = json.loads(checkpoint_file.read_text())
    assert saved["operation_identity"] == expected_identity
    assert saved["updated_at"] == fixed_now.isoformat()
    assert "primary_kubeconfig" not in saved["operation_identity"]
    assert "secondary_kubeconfig" not in saved["operation_identity"]


def test_action_module_pass_with_existing_report_ref_is_noop(tmp_path):
    task_vars = _task_vars_with_operation_identity()
    report_ref = {
        "phase": "preflight",
        "path": "/tmp/preflight-report.json",
        "kind": "json-report",
    }
    checkpoint_file = tmp_path / "checkpoint.json"
    original = {
        "schema_version": "2.0",
        "phase": "preflight",
        "phase_status": "pass",
        "completed_phases": ["preflight"],
        "operational_data": {},
        "operation_identity": build_operation_identity(
            hubs=task_vars["acm_switchover_hubs"],
            operation=task_vars["acm_switchover_operation"],
        ),
        "errors": [],
        "report_refs": [report_ref],
        "created_at": "2026-01-01T00:00:00+00:00",
        "updated_at": "2026-01-01T00:00:00+00:00",
    }
    checkpoint_file.write_text(json.dumps(original, indent=2))
    original_bytes = checkpoint_file.read_bytes()
    action = _make_checkpoint_action(
        {
            "phase": "preflight",
            "checkpoint": {
                "enabled": True,
                "backend": "file",
                "path": str(checkpoint_file),
            },
            "status": "pass",
            "report_ref": "/tmp/preflight-report.json",
        }
    )

    result = action.run(task_vars=task_vars)

    assert result["changed"] is False
    assert result["checkpoint"]["report_refs"] == [report_ref]
    assert checkpoint_file.read_bytes() == original_bytes


def test_action_module_reset_from_prunes_target_phase_and_downstream_phase(tmp_path):
    task_vars = _task_vars_with_operation_identity()
    checkpoint_file = tmp_path / "checkpoint.json"
    checkpoint_file.write_text(
        json.dumps(
            {
                "schema_version": "2.0",
                "phase": "activation",
                "completed_phases": ["preflight", "primary_prep", "activation"],
                "operational_data": {},
                "operation_identity": build_operation_identity(
                    hubs=task_vars["acm_switchover_hubs"],
                    operation=task_vars["acm_switchover_operation"],
                ),
                "errors": [],
                "report_refs": [],
                "updated_at": "2026-01-01T00:00:00+00:00",
            }
        )
    )
    action = _make_checkpoint_action(
        {
            "phase": "primary_prep",
            "checkpoint": {
                "enabled": True,
                "backend": "file",
                "path": str(checkpoint_file),
                "reset_from": "primary_prep",
            },
            "status": "reset",
        }
    )

    result = action.run(task_vars=task_vars)

    assert result["checkpoint"]["completed_phases"] == ["preflight"]
    assert "primary_prep" not in result["checkpoint"]["completed_phases"]
    assert "activation" not in result["checkpoint"]["completed_phases"]
    saved = json.loads(checkpoint_file.read_text())
    assert saved["completed_phases"] == ["preflight"]


def test_action_module_check_mode_enter_leaves_checkpoint_file_unchanged(tmp_path):
    task_vars = _task_vars_with_operation_identity()
    checkpoint_file = tmp_path / "checkpoint.json"
    original = {
        "schema_version": "2.0",
        "phase": "activation",
        "completed_phases": ["preflight", "primary_prep", "activation"],
        "operational_data": {"existing": "keep"},
        "operation_identity": build_operation_identity(
            hubs=task_vars["acm_switchover_hubs"],
            operation=task_vars["acm_switchover_operation"],
        ),
        "errors": [],
        "report_refs": [],
        "created_at": "2026-01-01T00:00:00+00:00",
        "updated_at": "2026-01-01T00:00:00+00:00",
    }
    checkpoint_file.write_text(json.dumps(original, indent=2))
    original_bytes = checkpoint_file.read_bytes()
    action = _make_checkpoint_action(
        {
            "phase": "primary_prep",
            "checkpoint": {
                "enabled": True,
                "backend": "file",
                "path": str(checkpoint_file),
                "reset_from": "primary_prep",
            },
            "status": "enter",
        }
    )

    action._play_context.check_mode = True
    result = action.run(task_vars={**task_vars, "ansible_check_mode": False})

    assert result["changed"] is False
    assert checkpoint_file.read_bytes() == original_bytes


def test_action_module_pass_does_not_duplicate_completed_phase_entries(tmp_path):
    task_vars = _task_vars_with_operation_identity()
    checkpoint_file = tmp_path / "checkpoint.json"
    checkpoint_file.write_text(
        json.dumps(
            {
                "schema_version": "2.0",
                "phase": "preflight",
                "completed_phases": ["preflight"],
                "operational_data": {},
                "operation_identity": build_operation_identity(
                    hubs=task_vars["acm_switchover_hubs"],
                    operation=task_vars["acm_switchover_operation"],
                ),
                "errors": [],
                "report_refs": [],
                "updated_at": "2026-01-01T00:00:00+00:00",
            }
        )
    )

    first_result = _make_checkpoint_action(
        {
            "phase": "activation",
            "checkpoint": {
                "enabled": True,
                "backend": "file",
                "path": str(checkpoint_file),
            },
            "status": "pass",
        }
    ).run(task_vars=task_vars)
    second_result = _make_checkpoint_action(
        {
            "phase": "activation",
            "checkpoint": {
                "enabled": True,
                "backend": "file",
                "path": str(checkpoint_file),
            },
            "status": "pass",
        }
    ).run(task_vars=task_vars)

    assert first_result["checkpoint"]["completed_phases"] == ["preflight", "activation"]
    assert second_result["checkpoint"]["completed_phases"].count("activation") == 1
    saved = json.loads(checkpoint_file.read_text())
    assert saved["completed_phases"].count("activation") == 1


def test_load_checkpoint_reads_with_utf8_encoding():
    from ansible_collections.tomazb.acm_switchover.plugins.action.checkpoint_phase import (
        ActionModule,
    )

    action = ActionModule.__new__(ActionModule)

    with patch(
        "ansible_collections.tomazb.acm_switchover.plugins.action.checkpoint_phase.os.path.exists",
        return_value=True,
    ), patch(
        "ansible_collections.tomazb.acm_switchover.plugins.action.checkpoint_phase.open",
        mock_open(read_data='{"schema_version": "1.0"}'),
        create=True,
    ) as mocked_open:
        result = action._load_checkpoint("/tmp/checkpoint.json")

    assert result["schema_version"] == "1.0"
    mocked_open.assert_called_once_with("/tmp/checkpoint.json", encoding="utf-8")


def test_save_checkpoint_writes_with_utf8_encoding():
    from ansible_collections.tomazb.acm_switchover.plugins.action.checkpoint_phase import (
        ActionModule,
    )

    action = ActionModule.__new__(ActionModule)

    with patch(
        "ansible_collections.tomazb.acm_switchover.plugins.action.checkpoint_phase.os.makedirs"
    ) as makedirs, patch(
        "ansible_collections.tomazb.acm_switchover.plugins.action.checkpoint_phase.os.replace"
    ) as mocked_replace, patch(
        "ansible_collections.tomazb.acm_switchover.plugins.action.checkpoint_phase.os.open",
        return_value=77,
    ), patch(
        "ansible_collections.tomazb.acm_switchover.plugins.action.checkpoint_phase.os.close"
    ), patch(
        "ansible_collections.tomazb.acm_switchover.plugins.action.checkpoint_phase.os.fsync"
    ), patch(
        "ansible_collections.tomazb.acm_switchover.plugins.action.checkpoint_phase.open",
        mock_open(),
        create=True,
    ) as mocked_open:
        result = action._save_checkpoint("/tmp/state/checkpoint.json", {"schema_version": "1.0"})

    assert result is None
    makedirs.assert_called_once_with("/tmp/state", exist_ok=True)
    temp_path = mocked_open.call_args.args[0]
    assert temp_path != "/tmp/state/checkpoint.json"
    assert os.path.dirname(temp_path) == "/tmp/state"
    mocked_open.assert_called_once_with(temp_path, "w", encoding="utf-8")
    mocked_replace.assert_called_once_with(temp_path, "/tmp/state/checkpoint.json")


def test_save_checkpoint_fsyncs_file_before_replace_and_directory_after_replace():
    action = ActionModule.__new__(ActionModule)
    events: list[tuple[Any, ...]] = []

    with patch("ansible_collections.tomazb.acm_switchover.plugins.action.checkpoint_phase.os.makedirs"), patch(
        "ansible_collections.tomazb.acm_switchover.plugins.action.checkpoint_phase.os.replace"
    ) as mocked_replace, patch(
        "ansible_collections.tomazb.acm_switchover.plugins.action.checkpoint_phase.os.open",
        return_value=77,
    ) as mocked_os_open, patch(
        "ansible_collections.tomazb.acm_switchover.plugins.action.checkpoint_phase.os.close"
    ) as mocked_close, patch(
        "ansible_collections.tomazb.acm_switchover.plugins.action.checkpoint_phase.os.fsync"
    ) as mocked_fsync, patch(
        "ansible_collections.tomazb.acm_switchover.plugins.action.checkpoint_phase.open",
        mock_open(),
        create=True,
    ) as mocked_open:
        mocked_fsync.side_effect = lambda fd: events.append(("fsync", fd))
        mocked_replace.side_effect = lambda src, dst: events.append(("replace", src, dst))
        result = action._save_checkpoint("/tmp/state/checkpoint.json", {"schema_version": "2.0"})

    assert result is None
    temp_path = mocked_open.call_args.args[0]
    temp_fileno = mocked_open().fileno.return_value
    mocked_replace.assert_called_once_with(temp_path, "/tmp/state/checkpoint.json")
    mocked_os_open.assert_called_once_with("/tmp/state", os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    mocked_fsync.assert_any_call(temp_fileno)
    mocked_fsync.assert_any_call(77)
    assert mocked_fsync.call_args_list.index(call(temp_fileno)) < mocked_fsync.call_args_list.index(call(77))
    file_fsync_index = events.index(("fsync", temp_fileno))
    replace_index = events.index(("replace", temp_path, "/tmp/state/checkpoint.json"))
    dir_fsync_index = events.index(("fsync", 77))
    assert file_fsync_index < replace_index < dir_fsync_index
    mocked_close.assert_called_once_with(77)


@pytest.mark.parametrize(
    "fsync_effect, open_effect, close_effect",
    [
        ([None, OSError(errno.EIO, "directory fsync failed")], None, None),
        ([None, OSError(errno.ENOTSUP, "directory fsync not supported")], None, None),
        ([None, OSError(errno.EINVAL, "directory fsync invalid")], None, None),
        (None, OSError(errno.EACCES, "directory not readable"), None),
        ([None, None], None, OSError(errno.EIO, "directory close failed")),
    ],
    ids=["fsync-eio", "fsync-enotsup", "fsync-einval", "open-eacces", "close-eio"],
)
def test_save_checkpoint_fails_when_directory_durability_is_not_acknowledged(fsync_effect, open_effect, close_effect):
    """R4-04 PR A / R4-05 §2: the replaced checkpoint is durable only once its directory is fsynced.

    A failed directory open or fsync after the replace is an indeterminate outcome, so the save
    fails and says so; ENOTSUP/EINVAL are not exempt without an up-front capability determination.
    """
    action = ActionModule.__new__(ActionModule)

    with patch("ansible_collections.tomazb.acm_switchover.plugins.action.checkpoint_phase.os.makedirs"), patch(
        "ansible_collections.tomazb.acm_switchover.plugins.action.checkpoint_phase.os.replace"
    ) as mocked_replace, patch(
        "ansible_collections.tomazb.acm_switchover.plugins.action.checkpoint_phase.os.open",
        return_value=77,
        side_effect=open_effect,
    ), patch(
        "ansible_collections.tomazb.acm_switchover.plugins.action.checkpoint_phase.os.close",
        side_effect=close_effect,
    ), patch(
        "ansible_collections.tomazb.acm_switchover.plugins.action.checkpoint_phase.os.fsync",
        side_effect=fsync_effect,
    ), patch(
        "ansible_collections.tomazb.acm_switchover.plugins.action.checkpoint_phase.open",
        mock_open(),
        create=True,
    ):
        result = action._save_checkpoint("/tmp/state/checkpoint.json", {"schema_version": "2.0"})

    mocked_replace.assert_called_once()
    assert result is not None and result["failed"] is True
    assert "indeterminate" in result["msg"]


def test_build_report_ref_accepts_custom_kind():
    ref = build_report_ref(path="/reports/out.yaml", phase="preflight", kind="yaml-report")
    assert ref["kind"] == "yaml-report"


def test_reset_from_does_not_reprune_phases_completed_in_current_run(tmp_path):
    """reset_from must only prune once; phases completed after the initial reset must not be re-pruned.

    Regression test for: reset_from fires on every 'enter', not just the first time.
    """
    checkpoint_file = tmp_path / "checkpoint.json"
    op_identity = _canonical_normal_operation_identity()
    checkpoint_file.write_text(
        json.dumps(
            {
                "schema_version": "2.0",
                "completed_phases": ["preflight", "primary_prep"],
                "operational_data": {},
                "operation_identity": op_identity,
                "errors": [],
                "report_refs": [],
                "updated_at": "2026-01-01T00:00:00+00:00",
            }
        )
    )

    def _make_action(phase, status):
        task = MagicMock()
        task.async_val = 0
        task.args = {
            "phase": phase,
            "checkpoint": {
                "enabled": True,
                "backend": "file",
                "path": str(checkpoint_file),
                "reset_from": "primary_prep",
            },
            "status": status,
        }
        return ActionModule(
            task=task,
            connection=MagicMock(),
            play_context=MagicMock(),
            loader=MagicMock(),
            templar=_mode_templar(),
            shared_loader_obj=MagicMock(),
        )

    task_vars = _task_vars_for_mode("execute")

    # First enter: reset_from fires because primary_prep is still in completed_phases.
    result = _make_action("activation", "enter").run(task_vars=task_vars)
    assert "primary_prep" not in result["checkpoint"]["completed_phases"]

    # Activation completes successfully in this run.
    result = _make_action("activation", "pass").run(task_vars=task_vars)
    assert "activation" in result["checkpoint"]["completed_phases"]

    # Second enter: reset_from must NOT fire again (primary_prep is gone; nothing left to prune).
    result = _make_action("post_activation", "enter").run(task_vars=task_vars)
    assert (
        "activation" in result["checkpoint"]["completed_phases"]
    ), "activation must not be re-pruned by reset_from on subsequent enter calls"


def _write_resumable_checkpoint(tmp_path, task_vars, completed=("preflight",)):
    """Persist a schema-2.0 checkpoint with completed phases for resume tests."""
    identity = build_operation_identity(
        hubs=task_vars.get("acm_switchover_hubs") or {},
        operation=task_vars.get("acm_switchover_operation") or {},
        collection_version=task_vars.get("acm_switchover_collection_version"),
        hub_identities=task_vars.get("acm_switchover_hub_identities") or {},
    )
    checkpoint_path = tmp_path / "checkpoint.json"
    record = {
        "schema_version": "2.0",
        "phase": "preflight",
        "completed_phases": list(completed),
        "operational_data": {"argocd_run_id": "run-7"},
        "operation_identity": identity,
        "errors": [],
        "report_refs": [],
        "created_at": "2026-08-06T00:00:00+00:00",
        "updated_at": "2026-08-06T00:00:00+00:00",
    }
    checkpoint_path.write_text(json.dumps(record))
    return str(checkpoint_path)


def test_enter_returns_named_facts(tmp_path):
    task_vars = _task_vars_with_operation_identity()
    path = _write_resumable_checkpoint(tmp_path, task_vars)
    action = _make_checkpoint_action(
        {
            "phase": "primary_prep",
            "status": "enter",
            "checkpoint": {"enabled": True, "path": path},
        }
    )
    result = action.run(task_vars=task_vars)
    assert result.get("failed") is not True
    assert result["facts"]["argocd_run_id"] == "run-7"
    assert result["facts"]["auto_import_strategy_changed"] is False
    assert result["facts"]["resume_start_phase"] == "primary_prep"


def test_resumed_enter_replaces_resume_summary_and_flags_process(tmp_path):
    """First non-completed enter of a process replaces resume_summary wholesale."""
    task_vars = _task_vars_with_operation_identity()
    path = _write_resumable_checkpoint(tmp_path, task_vars)
    with open(path, encoding="utf-8") as fh:
        record = json.load(fh)
    record["operational_data"]["resume_summary"] = {
        "resume_start_phase": "preflight",
        "stale": "yes",
    }
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(record, fh)

    action = _make_checkpoint_action(
        {
            "phase": "activation",
            "status": "enter",
            "checkpoint": {"enabled": True, "path": path},
        }
    )
    result = action.run(task_vars=task_vars)
    assert result.get("failed") is not True
    assert result["ansible_facts"] == {
        "_acm_switchover_resume_recorded": checkpoint_phase.invocation_id()
    }, "sentinel must carry the invocation identity so a stale cached fact cannot fence a later process"
    with open(path, encoding="utf-8") as fh:
        persisted = json.load(fh)
    assert persisted["operational_data"]["resume_summary"] == {"resume_start_phase": "activation"}


def test_same_process_later_enter_does_not_overwrite_resume_summary(tmp_path):
    task_vars = _task_vars_with_operation_identity()
    task_vars["_acm_switchover_resume_recorded"] = checkpoint_phase.invocation_id()
    path = _write_resumable_checkpoint(tmp_path, task_vars)
    with open(path, encoding="utf-8") as fh:
        record = json.load(fh)
    record["operational_data"]["resume_summary"] = {"resume_start_phase": "primary_prep"}
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(record, fh)

    action = _make_checkpoint_action(
        {
            "phase": "post_activation",
            "status": "enter",
            "checkpoint": {"enabled": True, "path": path},
        }
    )
    result = action.run(task_vars=task_vars)
    assert result.get("failed") is not True
    assert "ansible_facts" not in result
    with open(path, encoding="utf-8") as fh:
        persisted = json.load(fh)
    assert persisted["operational_data"]["resume_summary"] == {"resume_start_phase": "primary_prep"}


def test_fresh_run_records_no_resume_summary(tmp_path):
    """Empty completed_phases = not a resume: no resume_summary, no process flag."""
    task_vars = _task_vars_with_operation_identity()
    action = _make_checkpoint_action(_identity_barrier_args(tmp_path))
    result = _run_barrier_with_live_uids(action, task_vars)
    assert result.get("failed") is not True
    assert "ansible_facts" not in result
    assert result["facts"]["resume_start_phase"] == ""


def test_stale_cached_sentinel_from_other_process_does_not_fence(tmp_path):
    """A sentinel persisted by fact caching from a previous ansible-playbook
    process carries that process's PID; the current process must still replace
    resume_summary (external review, PR #224)."""
    task_vars = _task_vars_with_operation_identity()
    task_vars["_acm_switchover_resume_recorded"] = "99999999-stale"
    path = _write_resumable_checkpoint(tmp_path, task_vars)
    action = _make_checkpoint_action(
        {
            "phase": "activation",
            "status": "enter",
            "checkpoint": {"enabled": True, "path": path},
        }
    )
    result = action.run(task_vars=task_vars)
    assert result.get("failed") is not True
    assert result["ansible_facts"] == {"_acm_switchover_resume_recorded": checkpoint_phase.invocation_id()}
    with open(path, encoding="utf-8") as fh:
        persisted = json.load(fh)
    assert persisted["operational_data"]["resume_summary"] == {"resume_start_phase": "activation"}


@pytest.mark.parametrize(
    ("phase", "status", "check_mode"),
    [
        ("activation", "enter", False),
        ("post_activation", "enter", False),
        ("finalization", "enter", False),
        ("activation", "pass", True),
        ("preflight", "pass", False),
        ("primary_prep", "reset", False),
        ("primary_prep", "enter", True),
        ("decommission", "enter", True),
        ("unknown", "enter", True),
        ("", "enter", True),
    ],
)
def test_identity_barrier_rejects_any_other_phase_or_status_before_discovery(tmp_path, phase, status, check_mode):
    args = _identity_barrier_args(tmp_path)
    args.update({"phase": phase, "status": status})
    action = _make_checkpoint_action(args)
    action._play_context.check_mode = check_mode
    action._execute_module = MagicMock()

    result = action.run(task_vars={"acm_switchover_execution": {"mode": "validate"}})

    assert result == {
        "failed": True,
        "msg": (
            "identity_barrier requires status=enter and phase=preflight, or, only to compare read-only with "
            "check_mode: true on the task, phase=activation, post_activation or finalization."
        ),
    }
    action._execute_module.assert_not_called()


def test_identity_barrier_disabled_still_reads_distinct_live_uids_without_file_access(
    tmp_path,
):
    args = _identity_barrier_args(tmp_path, enabled=False)
    action = _make_checkpoint_action(args)
    task_vars = {"acm_switchover_execution": {"mode": "validate"}}
    with patch.object(action, "_load_checkpoint") as load_checkpoint, patch.object(
        action, "_save_checkpoint"
    ) as save_checkpoint:
        result = _run_barrier_with_live_uids(action, task_vars)

    assert result == {
        "changed": False,
        "skipped_phase": False,
        "facts": {},
        "hub_identities": {
            "primary": {"cluster_uid": "LIVE-PRIMARY"},
            "secondary": {"cluster_uid": "LIVE-SECONDARY"},
        },
    }
    expected_task_vars = _controller_module_task_vars(task_vars)
    assert action._execute_module.call_args_list == [
        call(
            module_name="kubernetes.core.k8s_info",
            module_args={
                "api_version": "v1",
                "kind": "Namespace",
                "name": "kube-system",
                "kubeconfig": "./kubeconfigs/primary",
                "context": "primary-hub",
            },
            task_vars=expected_task_vars,
            tmp=None,
        ),
        call(
            module_name="kubernetes.core.k8s_info",
            module_args={
                "api_version": "v1",
                "kind": "Namespace",
                "name": "kube-system",
                "kubeconfig": "./kubeconfigs/secondary",
                "context": "secondary-hub",
            },
            task_vars=expected_task_vars,
            tmp=None,
        ),
    ]
    load_checkpoint.assert_not_called()
    save_checkpoint.assert_not_called()


def test_identity_barrier_rejects_same_context_before_live_reads(tmp_path):
    args = _identity_barrier_args(tmp_path, enabled=False)
    args["hubs"]["secondary"]["context"] = "primary-hub"
    action = _make_checkpoint_action(args)
    action._execute_module = MagicMock()

    result = action.run(task_vars={})

    assert result == {
        "failed": True,
        "msg": "Primary and secondary Kubernetes context names must differ for a normal two-hub switchover.",
    }
    action._execute_module.assert_not_called()


def test_identity_barrier_rejects_equal_trimmed_live_uids(tmp_path):
    action = _make_checkpoint_action(_identity_barrier_args(tmp_path, enabled=False))
    injected = {
        "acm_switchover_hub_identities": {
            "primary": {"cluster_uid": "FAKE-DISTINCT-PRIMARY"},
            "secondary": {"cluster_uid": "FAKE-DISTINCT-SECONDARY"},
        },
        "_acm_switchover_verified_hub_identities": {
            "primary": {"cluster_uid": "PRIVATE-DISTINCT-PRIMARY"},
            "secondary": {"cluster_uid": "PRIVATE-DISTINCT-SECONDARY"},
        },
        "acm_switchover_distinct_hubs_verified": True,
    }

    result = _run_barrier_with_live_uids(action, injected, primary_uid=" LIVE-SAME ", secondary_uid="LIVE-SAME")

    assert result == {
        "failed": True,
        "msg": (
            "Primary and secondary hubs resolve to the same physical Kubernetes cluster. "
            "Refusing the normal two-hub switchover."
        ),
    }
    assert action._execute_module.call_count == 2


def test_restore_only_identity_barrier_reads_secondary_only(tmp_path):
    args = _identity_barrier_args(tmp_path, enabled=False, restore_only=True)
    action = _make_checkpoint_action(args)
    action._execute_module = MagicMock(return_value=_namespace_result(" RESTORE-SECONDARY "))
    task_vars = {"primary_failure_sentinel": "MUST-NOT-BE-READ"}

    result = action.run(task_vars=task_vars)

    assert result["hub_identities"] == {"secondary": {"cluster_uid": "RESTORE-SECONDARY"}}
    action._execute_module.assert_called_once_with(
        module_name="kubernetes.core.k8s_info",
        module_args={
            "api_version": "v1",
            "kind": "Namespace",
            "name": "kube-system",
            "kubeconfig": "./kubeconfigs/secondary",
            "context": "secondary-hub",
        },
        task_vars=_controller_module_task_vars(task_vars),
        tmp=None,
    )


def test_restore_only_identity_barrier_rejects_stored_secondary_uid_drift(tmp_path):
    args = _identity_barrier_args(tmp_path, restore_only=True)
    args["hubs"]["primary"] = {
        "context": "PRIMARY-POISON-CONTEXT",
        "kubeconfig": "PRIMARY-POISON-KUBECONFIG",
    }
    stored_identity = build_operation_identity(
        hubs={"secondary": {"context": "secondary-hub"}},
        operation=args["operation"],
        collection_version=_COLLECTION_VERSION,
        hub_identities={"secondary": {"cluster_uid": "STORED-SECONDARY"}},
    )
    (tmp_path / "checkpoint.json").write_text(
        json.dumps(
            {
                "schema_version": "2.0",
                "phase": "preflight",
                "completed_phases": ["preflight"],
                "operational_data": {},
                "operation_identity": stored_identity,
                "errors": [],
                "report_refs": [],
            }
        )
    )
    action = _make_checkpoint_action(args)
    action._execute_module = MagicMock(return_value=_namespace_result("LIVE-SECONDARY"))

    result = action.run(task_vars={"primary_failure_sentinel": "MUST-NOT-BE-READ"})

    assert result["failed"] is True
    assert "Checkpoint operation identity does not match the current execution." in result["msg"]
    action._execute_module.assert_called_once()
    module_args = action._execute_module.call_args.kwargs["module_args"]
    assert module_args["context"] == "secondary-hub"
    assert "PRIMARY-POISON" not in json.dumps(module_args)


def test_restore_only_identity_barrier_accepts_matching_stored_secondary_uid(tmp_path):
    args = _identity_barrier_args(tmp_path, restore_only=True)
    args["hubs"]["primary"] = {
        "context": "PRIMARY-POISON-CONTEXT",
        "kubeconfig": "PRIMARY-POISON-KUBECONFIG",
    }
    stored_identity = build_operation_identity(
        hubs={"secondary": {"context": "secondary-hub"}},
        operation=args["operation"],
        collection_version=_COLLECTION_VERSION,
        hub_identities={"secondary": {"cluster_uid": "LIVE-SECONDARY"}},
    )
    (tmp_path / "checkpoint.json").write_text(
        json.dumps(
            {
                "schema_version": "2.0",
                "phase": "preflight",
                "completed_phases": ["preflight"],
                "operational_data": {},
                "operation_identity": stored_identity,
                "errors": [],
                "report_refs": [],
            }
        )
    )
    action = _make_checkpoint_action(args)
    action._execute_module = MagicMock(return_value=_namespace_result("LIVE-SECONDARY"))

    result = action.run(task_vars={"primary_failure_sentinel": "MUST-NOT-BE-READ"})

    assert result["skipped_phase"] is True
    assert result["facts"]["argocd_run_id"] == ""
    assert result["facts"]["expected_managed_cluster_count"] is None
    assert result["checkpoint"]["operation_identity"] == stored_identity
    action._execute_module.assert_called_once()
    module_args = action._execute_module.call_args.kwargs["module_args"]
    assert module_args["context"] == "secondary-hub"
    assert "PRIMARY-POISON" not in json.dumps(module_args)


MALFORMED_NAMESPACE_RESULTS = [
    None,
    {},
    {"failed": True},
    {"resources": []},
    {"resources": [{"metadata": {"uid": "one"}}, {"metadata": {"uid": "two"}}]},
    {"resources": [{}]},
    {"resources": [{"metadata": "not-a-mapping"}]},
    {"resources": [{"metadata": {}}]},
    {"resources": [{"metadata": {"uid": 123}}]},
    {"resources": [{"metadata": {"uid": ""}}]},
    {"resources": [{"metadata": {"uid": "   "}}]},
]


@pytest.mark.parametrize("role", ["primary", "secondary"])
@pytest.mark.parametrize("malformed_result", MALFORMED_NAMESPACE_RESULTS)
def test_identity_barrier_rejects_malformed_namespace_results_without_leaking(tmp_path, capsys, role, malformed_result):
    sentinels = [
        "API-BODY-SECRET-BD73",
        "API-PATH-SECRET-PT72",
        "CONTEXT-SECRET-CT71",
        "TOKEN-SECRET-TK70",
        "CREDENTIAL-SECRET-CR69",
        "RAW-ERROR-SECRET-ER68",
        "UID-SECRET-UI67",
    ]
    args = _identity_barrier_args(tmp_path, enabled=False)
    args["hubs"][role]["context"] = "CONTEXT-SECRET-CT71"
    args["hubs"][role]["kubeconfig"] = "CREDENTIAL-SECRET-CR69"
    if isinstance(malformed_result, dict):
        malformed_result = {
            **malformed_result,
            "msg": "API-BODY-SECRET-BD73 API-PATH-SECRET-PT72 TOKEN-SECRET-TK70",
            "exception": "RAW-ERROR-SECRET-ER68 UID-SECRET-UI67",
        }
    action = _make_checkpoint_action(args)
    if role == "primary":
        action._execute_module = MagicMock(return_value=malformed_result)
    else:
        action._execute_module = MagicMock(side_effect=[_namespace_result("LIVE-PRIMARY"), malformed_result])
    malicious_task_vars = {
        "acm_switchover_hub_identities": {
            "primary": {"cluster_uid": "PUBLIC-PRIMARY"},
            "secondary": {"cluster_uid": "PUBLIC-SECONDARY"},
        },
        "_checkpoint_enter": {"hub_identities": {role: {"cluster_uid": "UID-SECRET-UI67"}}},
    }

    result = action.run(task_vars=malicious_task_vars)

    expected_message = (
        f"Unable to verify the {role} hub physical identity from the live kube-system Namespace UID. "
        "Refusing the normal two-hub switchover."
    )
    assert result == {"failed": True, "msg": expected_message}
    captured = capsys.readouterr()
    combined_output = json.dumps(result, sort_keys=True) + captured.out + captured.err
    for sentinel in sentinels:
        assert sentinel not in combined_output


@pytest.mark.parametrize("mode", ["validate", "dry_run"])
def test_non_live_override_is_used_only_for_validate_and_dry_run(tmp_path, mode):
    args = _identity_barrier_args(tmp_path, mode=mode, enabled=True)
    args["test_overrides"] = {
        "non_live_hub_identities": {
            "primary": {"cluster_uid": "OVERRIDE-PRIMARY"},
            "secondary": {"cluster_uid": "OVERRIDE-SECONDARY"},
        }
    }
    action = _make_checkpoint_action(args)
    action._execute_module = MagicMock(side_effect=AssertionError("non-live override should avoid API reads"))

    result = action.run(task_vars={"acm_switchover_hub_identities": {"primary": {"cluster_uid": "PUBLIC"}}})

    assert result.get("failed") is not True
    assert result["hub_identities"] == {
        "primary": {"cluster_uid": "OVERRIDE-PRIMARY"},
        "secondary": {"cluster_uid": "OVERRIDE-SECONDARY"},
    }
    assert not (tmp_path / "checkpoint.json").exists()
    action._execute_module.assert_not_called()


def test_identity_barrier_missing_mode_defaults_to_execute_and_ignores_override(
    tmp_path,
):
    args = _identity_barrier_args(tmp_path, enabled=False)
    args["execution"] = {}
    args["test_overrides"] = {
        "non_live_hub_identities": {
            "primary": {"cluster_uid": "OVERRIDE-PRIMARY"},
            "secondary": {"cluster_uid": "OVERRIDE-SECONDARY"},
        }
    }
    normalized = validate_operation_inputs(
        operation=args["operation"],
        features={"argocd": {"manage": False}},
        execution=args["execution"],
    )
    assert normalized["restore_only"] is False

    action = _make_checkpoint_action(args)
    action._execute_module = MagicMock(
        side_effect=[
            _namespace_result("LIVE-PRIMARY"),
            _namespace_result("LIVE-SECONDARY"),
        ]
    )
    task_vars: dict[str, Any] = {}

    result = action.run(task_vars=task_vars)

    assert result.get("failed") is not True
    assert result["hub_identities"] == {
        "primary": {"cluster_uid": "LIVE-PRIMARY"},
        "secondary": {"cluster_uid": "LIVE-SECONDARY"},
    }
    assert "OVERRIDE" not in json.dumps(result, sort_keys=True)
    expected_task_vars = _controller_module_task_vars(task_vars)
    assert action._execute_module.call_args_list == [
        call(
            module_name="kubernetes.core.k8s_info",
            module_args={
                "api_version": "v1",
                "kind": "Namespace",
                "name": "kube-system",
                "kubeconfig": "./kubeconfigs/primary",
                "context": "primary-hub",
            },
            task_vars=expected_task_vars,
            tmp=None,
        ),
        call(
            module_name="kubernetes.core.k8s_info",
            module_args={
                "api_version": "v1",
                "kind": "Namespace",
                "name": "kube-system",
                "kubeconfig": "./kubeconfigs/secondary",
                "context": "secondary-hub",
            },
            task_vars=expected_task_vars,
            tmp=None,
        ),
    ]


def test_identity_barrier_pins_controller_python_for_nested_k8s_info(tmp_path):
    """Nested live reads must not rely on ansible-core 2.16 auto /usr/bin/python3."""
    action = _make_checkpoint_action(_identity_barrier_args(tmp_path, enabled=False))
    action._execute_module = MagicMock(
        side_effect=[
            _namespace_result("LIVE-PRIMARY"),
            _namespace_result("LIVE-SECONDARY"),
        ]
    )

    result = action.run(task_vars={"ansible_python_interpreter": "auto_legacy"})

    assert result.get("failed") is not True
    for module_call in action._execute_module.call_args_list:
        assert module_call.kwargs["task_vars"]["ansible_python_interpreter"] == sys.executable


def test_identity_barrier_preserves_explicit_python_interpreter(tmp_path):
    action = _make_checkpoint_action(_identity_barrier_args(tmp_path, enabled=False))
    action._execute_module = MagicMock(
        side_effect=[
            _namespace_result("LIVE-PRIMARY"),
            _namespace_result("LIVE-SECONDARY"),
        ]
    )
    explicit = "/opt/custom/bin/python"

    result = action.run(task_vars={"ansible_python_interpreter": explicit})

    assert result.get("failed") is not True
    for module_call in action._execute_module.call_args_list:
        assert module_call.kwargs["task_vars"]["ansible_python_interpreter"] == explicit


@pytest.mark.parametrize("native_check", [False, True])
def test_identity_barrier_missing_mode_cannot_use_override_to_bypass_equal_live_uid(tmp_path, native_check):
    args = _identity_barrier_args(tmp_path, enabled=True)
    args["execution"] = {}
    args["test_overrides"] = {
        "non_live_hub_identities": {
            "primary": {"cluster_uid": "OVERRIDE-A"},
            "secondary": {"cluster_uid": "OVERRIDE-B"},
        }
    }
    action = _make_checkpoint_action(args)
    action._play_context.check_mode = native_check
    action._execute_module = MagicMock(side_effect=[_namespace_result("LIVE-SAME"), _namespace_result("LIVE-SAME")])

    result = action.run(task_vars={})

    assert result == {
        "failed": True,
        "msg": (
            "Primary and secondary hubs resolve to the same physical Kubernetes cluster. "
            "Refusing the normal two-hub switchover."
        ),
    }
    assert action._execute_module.call_count == 2
    assert "OVERRIDE" not in json.dumps(result, sort_keys=True)
    assert not (tmp_path / "checkpoint.json").exists()


@pytest.mark.parametrize("native_check", [False, True])
def test_execute_ignores_all_preseed_and_override_identity_channels(tmp_path, native_check):
    args = _identity_barrier_args(tmp_path, mode="execute", enabled=True)
    args["test_overrides"] = {
        "non_live_hub_identities": {
            "primary": {"cluster_uid": "OVERRIDE-PRIMARY"},
            "secondary": {"cluster_uid": "OVERRIDE-SECONDARY"},
        }
    }
    action = _make_checkpoint_action(args)
    action._play_context.check_mode = native_check
    injected = {
        "ansible_check_mode": not native_check,
        "acm_switchover_execution": {"mode": "validate"},
        "acm_switchover_hub_identities": {
            "primary": {"cluster_uid": "PUBLIC-PRIMARY"},
            "secondary": {"cluster_uid": "PUBLIC-SECONDARY"},
        },
        "_acm_switchover_verified_hub_identities": {
            "primary": {"cluster_uid": "PRIVATE-PRIMARY"},
            "secondary": {"cluster_uid": "PRIVATE-SECONDARY"},
        },
        "_checkpoint_enter": {"hub_identities": {"primary": {"cluster_uid": "REGISTERED"}}},
        "acm_input_validation": {"passed": True},
        "_acm_identity_barrier_result": {"passed": True},
        "acm_switchover_distinct_hubs_verified": True,
    }

    result = _run_barrier_with_live_uids(action, injected)

    assert result.get("failed") is not True
    assert result["hub_identities"] == {
        "primary": {"cluster_uid": "LIVE-PRIMARY"},
        "secondary": {"cluster_uid": "LIVE-SECONDARY"},
    }
    assert action._execute_module.call_count == 2
    assert (tmp_path / "checkpoint.json").exists() is (not native_check)


def test_validate_without_override_still_reads_fresh_namespace_uids(tmp_path):
    action = _make_checkpoint_action(_identity_barrier_args(tmp_path, mode="validate", enabled=False))

    result = _run_barrier_with_live_uids(
        action,
        {"acm_switchover_hub_identities": {"primary": {"cluster_uid": "PUBLIC-PRESEED"}}},
    )

    assert result.get("failed") is not True
    assert action._execute_module.call_count == 2


def test_identity_barrier_checkpoint_identity_uses_only_trusted_local_uids(tmp_path):
    args = _identity_barrier_args(tmp_path)
    action = _make_checkpoint_action(args)
    task_vars = {
        "acm_switchover_hubs": {
            "primary": {
                "context": "TASKVAR-CONTEXT",
                "cluster_uid": "TASKVAR-HUB-PRIMARY",
            },
            "secondary": {
                "context": "TASKVAR-CONTEXT",
                "cluster_uid": "TASKVAR-HUB-SECONDARY",
            },
        },
        "acm_switchover_hub_identities": {
            "primary": {"cluster_uid": "TASKVAR-PUBLIC-PRIMARY"},
            "secondary": {"cluster_uid": "TASKVAR-PUBLIC-SECONDARY"},
        },
    }

    result = _run_barrier_with_live_uids(action, task_vars)

    identity = result["checkpoint"]["operation_identity"]
    assert identity == {
        "primary_context": "primary-hub",
        "secondary_context": "secondary-hub",
        "primary_cluster_uid": "LIVE-PRIMARY",
        "secondary_cluster_uid": "LIVE-SECONDARY",
        "method": "passive",
        "activation_method": "patch",
        "restore_only": False,
        "old_hub_action": "secondary",
        "collection_version": _COLLECTION_VERSION,
    }
    serialized = json.dumps(identity)
    assert "INJECTED-HUB" not in serialized
    assert "INJECTED-ARBITRARY" not in serialized
    assert "TASKVAR" not in serialized


@pytest.mark.parametrize("drift_role", ["primary", "secondary"])
def test_identity_barrier_preserves_checkpoint_drift_validation_against_live_uids(tmp_path, drift_role):
    args = _identity_barrier_args(tmp_path)
    stored_uids = {"primary": "STORED-PRIMARY", "secondary": "STORED-SECONDARY"}
    stored_identity = build_operation_identity(
        hubs={
            "primary": {"context": "primary-hub"},
            "secondary": {"context": "secondary-hub"},
        },
        operation=args["operation"],
        collection_version=_COLLECTION_VERSION,
        hub_identities={role: {"cluster_uid": uid} for role, uid in stored_uids.items()},
    )
    checkpoint_path = tmp_path / "checkpoint.json"
    checkpoint_path.write_text(
        json.dumps(
            {
                "schema_version": "2.0",
                "phase": "preflight",
                "completed_phases": ["preflight"],
                "operational_data": {},
                "operation_identity": stored_identity,
                "errors": [],
                "report_refs": [],
                "created_at": "2026-01-01T00:00:00+00:00",
                "updated_at": "2026-01-01T00:00:00+00:00",
            }
        )
    )
    live_uids = dict(stored_uids)
    live_uids[drift_role] = f"LIVE-DRIFT-{drift_role.upper()}"
    action = _make_checkpoint_action(args)
    injected = _task_vars_with_operation_identity()
    injected["acm_switchover_hub_identities"] = {role: {"cluster_uid": uid} for role, uid in stored_uids.items()}
    injected["acm_switchover_hubs"][drift_role]["cluster_uid"] = stored_uids[drift_role]

    result = _run_barrier_with_live_uids(
        action,
        injected,
        primary_uid=live_uids["primary"],
        secondary_uid=live_uids["secondary"],
    )

    assert result["failed"] is True
    assert "Checkpoint operation identity does not match the current execution." in result["msg"]


def test_completed_preflight_still_rereads_live_identity_before_skip(tmp_path):
    args = _identity_barrier_args(tmp_path)
    trusted_identity = build_operation_identity(
        hubs={
            "primary": {"context": "primary-hub"},
            "secondary": {"context": "secondary-hub"},
        },
        operation=args["operation"],
        collection_version=_COLLECTION_VERSION,
        hub_identities={
            "primary": {"cluster_uid": "LIVE-PRIMARY"},
            "secondary": {"cluster_uid": "LIVE-SECONDARY"},
        },
    )
    (tmp_path / "checkpoint.json").write_text(
        json.dumps(
            {
                "schema_version": "2.0",
                "phase": "preflight",
                "completed_phases": ["preflight"],
                "operational_data": {"argocd_run_id": "run-1"},
                "operation_identity": trusted_identity,
                "errors": [],
                "report_refs": [],
            }
        )
    )
    action = _make_checkpoint_action(args)

    result = _run_barrier_with_live_uids(action, {})

    assert action._execute_module.call_count == 2
    assert result["skipped_phase"] is True
    assert result["facts"]["argocd_run_id"] == "run-1"


def test_ordinary_later_transition_carries_checkpoint_identity_instead_of_task_vars(
    tmp_path,
):
    stored_identity = build_operation_identity(
        hubs={
            "primary": {"context": "stored-primary"},
            "secondary": {"context": "stored-secondary"},
        },
        operation={"method": "passive"},
        hub_identities={
            "primary": {"cluster_uid": "STORED-PRIMARY"},
            "secondary": {"cluster_uid": "STORED-SECONDARY"},
        },
    )
    checkpoint_path = tmp_path / "checkpoint.json"
    checkpoint_path.write_text(
        json.dumps(
            {
                "schema_version": "2.0",
                "phase": "preflight",
                "completed_phases": ["preflight"],
                "operational_data": {},
                "operation_identity": stored_identity,
                "errors": [],
                "report_refs": [],
            }
        )
    )
    action = _make_checkpoint_action(
        {
            "phase": "activation",
            "status": "pass",
            "checkpoint": {"enabled": True, "path": str(checkpoint_path)},
        }
    )
    malicious_task_vars = _task_vars_with_operation_identity()
    malicious_task_vars["acm_switchover_hubs"]["primary"]["cluster_uid"] = "TASKVAR-PRIMARY"

    result = action.run(task_vars=malicious_task_vars)

    assert result.get("failed") is not True
    assert result["checkpoint"]["operation_identity"] == stored_identity


def test_ordinary_execute_transition_without_established_checkpoint_identity_fails_closed(
    tmp_path,
):
    checkpoint_path = tmp_path / "checkpoint.json"
    checkpoint_path.write_text(
        json.dumps(
            {
                "schema_version": "2.0",
                "phase": "preflight",
                "completed_phases": [],
                "operational_data": {},
                "operation_identity": None,
                "errors": [],
                "report_refs": [],
            }
        )
    )
    action = _make_checkpoint_action(
        {
            "phase": "activation",
            "status": "pass",
            "checkpoint": {"enabled": True, "path": str(checkpoint_path)},
        }
    )

    result = action.run(task_vars=_task_vars_with_operation_identity())

    assert result == {
        "failed": True,
        "msg": "Checkpoint has no established operation identity; run the preflight identity barrier first.",
    }


def test_build_reset_from_checkpoint_still_replaces_identity_with_supplied_expected_identity():
    action = ActionModule.__new__(ActionModule)
    checkpoint = {
        "schema_version": "2.0",
        "completed_phases": ["preflight", "primary_prep", "activation"],
        "operational_data": {"keep": True},
        "operation_identity": {"primary_cluster_uid": "STORED"},
        "errors": [],
        "report_refs": [],
    }
    supplied_expected_identity = {"primary_cluster_uid": "SUPPLIED-EXPECTED"}

    result = action._build_reset_from_checkpoint(checkpoint, "primary_prep", supplied_expected_identity)

    assert result["operation_identity"] == supplied_expected_identity
    assert result["completed_phases"] == ["preflight"]


def test_initial_identity_barrier_reset_from_uses_trusted_expected_identity(tmp_path):
    args = _identity_barrier_args(tmp_path)
    args["checkpoint"]["reset_from"] = "preflight"
    checkpoint_path = tmp_path / "checkpoint.json"
    checkpoint_path.write_text(
        json.dumps(
            {
                "schema_version": "2.0",
                "phase": "activation",
                "completed_phases": ["preflight", "primary_prep", "activation"],
                "operational_data": {},
                # The live clusters under an earlier context name and operation.
                "operation_identity": {
                    "primary_context": "old-name",
                    "primary_cluster_uid": "LIVE-PRIMARY",
                    "secondary_cluster_uid": "LIVE-SECONDARY",
                    "old_hub_action": "none",
                },
                "errors": [],
                "report_refs": [],
            }
        )
    )
    action = _make_checkpoint_action(args)

    result = _run_barrier_with_live_uids(action, _task_vars_with_operation_identity())

    assert result.get("failed") is not True
    assert result["checkpoint"]["operation_identity"]["primary_context"] == args["hubs"]["primary"]["context"]
    assert result["checkpoint"]["operation_identity"]["old_hub_action"] == args["operation"]["old_hub_action"]
    assert result["checkpoint"]["operation_identity"]["primary_cluster_uid"] == "LIVE-PRIMARY"
    assert result["checkpoint"]["operation_identity"]["secondary_cluster_uid"] == "LIVE-SECONDARY"
    assert result["checkpoint"]["completed_phases"] == []


def test_native_check_barrier_then_preflight_pass_succeeds_without_checkpoint_file(
    tmp_path,
):
    barrier_args = _identity_barrier_args(tmp_path, mode="execute", enabled=True)
    barrier = _make_checkpoint_action(barrier_args)
    barrier._play_context.check_mode = True
    barrier._execute_module = MagicMock(
        side_effect=[
            _namespace_result("LIVE-PRIMARY"),
            _namespace_result("LIVE-SECONDARY"),
        ]
    )
    task_vars = _task_vars_with_operation_identity(mode="execute")

    barrier_result = barrier.run(task_vars=task_vars)

    assert barrier_result.get("failed") is not True
    assert barrier_result["changed"] is False
    assert barrier_result["checkpoint"]["operation_identity"] is None
    checkpoint_path = tmp_path / "checkpoint.json"
    assert not checkpoint_path.exists()

    pass_action = _make_checkpoint_action(
        {
            "phase": "preflight",
            "status": "pass",
            "checkpoint": {"enabled": True, "path": str(checkpoint_path)},
        }
    )
    pass_action._play_context.check_mode = True

    pass_result = pass_action.run(task_vars=task_vars)

    assert pass_result.get("failed") is not True
    assert pass_result["changed"] is False
    assert pass_result["check_mode"] is True
    assert pass_result["checkpoint"]["operation_identity"] is None
    assert not checkpoint_path.exists()


MALFORMED_PERSISTED_OPERATION_IDENTITIES = [
    pytest.param(None, id="none"),
    pytest.param("not-a-mapping", id="non-mapping"),
    pytest.param({}, id="empty-mapping"),
    pytest.param(
        {
            "primary_context": "primary-hub",
            "secondary_context": "secondary-hub",
            "primary_cluster_uid": "UID-PRIMARY",
            "secondary_cluster_uid": "UID-SECONDARY",
            "restore_only": False,
        },
        id="missing-canonical-fields",
    ),
    pytest.param(
        {**_canonical_normal_operation_identity(), "primary_cluster_uid": ""},
        id="missing-primary-uid",
    ),
    pytest.param(
        {**_canonical_normal_operation_identity(), "secondary_context": ""},
        id="missing-secondary-context",
    ),
]


@pytest.mark.parametrize("persisted_identity", MALFORMED_PERSISTED_OPERATION_IDENTITIES)
def test_ordinary_execute_transition_rejects_malformed_persisted_identity_without_writing(tmp_path, persisted_identity):
    checkpoint_path = tmp_path / "checkpoint.json"
    checkpoint = {
        "schema_version": "2.0",
        "phase": "preflight",
        "completed_phases": ["preflight"],
        "operational_data": {},
        "operation_identity": persisted_identity,
        "errors": [],
        "report_refs": [],
        "created_at": "2026-01-01T00:00:00+00:00",
        "updated_at": "2026-01-01T00:00:00+00:00",
    }
    checkpoint_path.write_text(json.dumps(checkpoint, indent=2), encoding="utf-8")
    original_bytes = checkpoint_path.read_bytes()
    action = _make_checkpoint_action(
        {
            "phase": "activation",
            "status": "pass",
            "checkpoint": {"enabled": True, "path": str(checkpoint_path)},
        }
    )

    result = action.run(task_vars=_task_vars_with_operation_identity(mode="execute"))

    assert result["failed"] is True
    assert "operation identity" in result["msg"].lower()
    assert checkpoint_path.read_bytes() == original_bytes


# ---------------------------------------------------------------------------
# Standalone decommission identity (section 10.3, and the 10.3.7 matrix rows a
# direct action call is the right surface for).
#
# These call the ACTION, not a role or playbook, because section 10.3.7 item 21
# is explicitly about a direct call bypassing the playbook's own assert.
#
# Every checkpoint path is a per-test tmp_path. A shared repo-relative path is not
# merely untidy here: the action PERSISTS an identity, so one execute-mode test
# would seed a record that a later dry-run test then reads back, and the second
# test would be asserting on the first test's leftovers.
# ---------------------------------------------------------------------------

_STANDALONE_HUBS = {
    "primary": {"context": "primary-hub", "kubeconfig": "./kubeconfigs/primary"},
}


def _standalone_task_vars(mode="execute", hubs=None, confirmed=True):
    # #517: a standalone transition needs the public confirmation outside dry_run, so the
    # valid fixtures confirm explicitly; the refusal cells below pass confirmed=False.
    task_vars = {
        "acm_switchover_execution": {"mode": mode},
        "acm_switchover_hubs": _STANDALONE_HUBS if hubs is None else hubs,
    }
    if confirmed is not None:
        task_vars["acm_switchover_decommission"] = {"confirmed": confirmed}
    return task_vars


@pytest.fixture
def standalone_args(tmp_path):
    """Build standalone task args against an isolated checkpoint file."""

    def _make(*, checkpoint_extra=None, **overrides):
        checkpoint = {
            "enabled": True,
            "backend": "file",
            "path": str(tmp_path / "checkpoint.json"),
        }
        if checkpoint_extra:
            checkpoint.update(checkpoint_extra)
        args = {
            "phase": "decommission",
            "status": "enter",
            "standalone_decommission_identity": True,
            "checkpoint": checkpoint,
        }
        args.update(overrides)
        return args

    return _make


def _run_standalone(task_args, task_vars=None):
    """Run the action with the live Kubernetes read stubbed out.

    ``_execute_module`` is replaced rather than allowed to run, so every refusal
    below can also assert that NO client was ever routed.
    """
    action = _make_checkpoint_action(task_args)
    action._execute_module = MagicMock(return_value={"resources": [{"metadata": {"uid": "primary-uid"}}]})
    result = action.run(task_vars=task_vars if task_vars is not None else _standalone_task_vars())
    return result, action._execute_module


@pytest.mark.parametrize("phase", ["preflight", "finalization", "activation", ""])
def test_standalone_identity_is_refused_outside_the_decommission_phase(standalone_args, phase):
    """Section 10.3.7 item 18: the mode is legal ONLY for phase=decommission."""
    result, execute_module = _run_standalone(standalone_args(phase=phase))
    assert result["failed"] is True
    assert "requires phase=decommission" in result["msg"]
    execute_module.assert_not_called()


@pytest.mark.parametrize("status", ["exit", "start", "complete", "", "ENTER"])
def test_standalone_identity_is_refused_for_a_status_outside_the_valid_set(standalone_args, status):
    """Section 10.3.7 item 18: only enter/pass/fail/reset are real statuses.

    ``exit`` is in this list deliberately: prose has repeatedly called the
    completion transition an "exit", and no such status exists.
    """
    result, execute_module = _run_standalone(standalone_args(status=status))
    assert result["failed"] is True
    assert "Invalid checkpoint status" in result["msg"]
    execute_module.assert_not_called()


@pytest.mark.parametrize("status", ["enter", "pass", "fail", "reset"])
def test_standalone_identity_accepts_every_real_status(standalone_args, status):
    """Section 10.3.7 item 18, the half that must NOT be asserted invalid.

    Restricting the mode to ``enter`` is the rejected contract: it let a run enter
    the phase, tear the hub down, and then fail its own completion transition.
    These four must all reach the live identity read.
    """
    result, execute_module = _run_standalone(standalone_args(status=status))
    assert execute_module.called, f"status={status} must reach the live identity read"
    assert "Invalid checkpoint status" not in result.get("msg", "")


def test_standalone_identity_and_identity_barrier_are_mutually_exclusive(
    standalone_args,
):
    """Section 10.3.7 item 18: two different identity shapes, so fail closed."""
    result, execute_module = _run_standalone(standalone_args(identity_barrier=True))
    assert result["failed"] is True
    assert "mutually exclusive" in result["msg"]
    execute_module.assert_not_called()


def test_the_two_hub_identity_barrier_remains_invalid_for_the_decommission_phase():
    """Section 10.3.7 item 19: the existing barrier keeps its preflight-only rule."""
    action = _make_checkpoint_action({"phase": "decommission", "status": "enter", "identity_barrier": True})
    action._execute_module = MagicMock()
    result = action.run(task_vars=_standalone_task_vars())
    assert result["failed"] is True
    assert "identity_barrier requires status=enter and phase=preflight" in result["msg"]
    action._execute_module.assert_not_called()


@pytest.mark.parametrize(
    "hubs",
    [
        {},
        {"primary": {}},
        {"primary": {"context": "primary-hub"}},
        {"primary": {"context": "primary-hub", "kubeconfig": ""}},
        {"primary": {"context": "primary-hub", "kubeconfig": "   "}},
        {"primary": {"context": "", "kubeconfig": "./kubeconfigs/primary"}},
        {"primary": {"kubeconfig": "./kubeconfigs/primary"}},
        {"primary": "not-a-mapping"},
    ],
)
def test_standalone_identity_refuses_an_implicit_kube_context(standalone_args, hubs):
    """Section 10.3.7 items 11b and 21: no ambient or default context fallback.

    Asserted on the DIRECT action call, because the playbook's own assert is
    bypassed by one -- which is exactly what item 21 requires. The refusal must
    land before any Kubernetes client is routed, not after a failed lookup.
    """
    result, execute_module = _run_standalone(standalone_args(), task_vars=_standalone_task_vars(hubs=hubs))
    assert result["failed"] is True
    assert "Refusing to use an implicit or default Kubernetes context" in result["msg"]
    execute_module.assert_not_called()


@pytest.mark.parametrize("status", ["enter", "pass", "fail", "reset"])
@pytest.mark.parametrize(
    "checkpoint_extra",
    [
        {"reset": True},
        {"reset_from": "finalization"},
        {"reset": True, "reset_from": "activation"},
    ],
)
def test_standalone_identity_is_refused_while_reset_is_configured(standalone_args, status, checkpoint_extra):
    """Section 10.3.7 item 22, the refusal half -- on EVERY status.

    The demonstration that this guards a real hole is the test below.
    """
    result, execute_module = _run_standalone(standalone_args(status=status, checkpoint_extra=checkpoint_extra))
    assert result["failed"] is True
    assert "bypasses operation identity validation" in result["msg"]
    execute_module.assert_not_called()


def test_the_reset_path_really_does_rebind_an_established_identity(standalone_args):
    """Section 10.3.7 item 22, the half that proves the hole is real.

    A test that only asserts the refusal does not close this row. This calls
    ``_build_reset_from_checkpoint`` directly -- the code the refusal above keeps
    the standalone path away from -- with a stored TWO-HUB identity and a supplied
    PRIMARY-ONLY one, and shows the two-hub identity is silently overwritten with
    no CheckpointIdentityMismatch raised.

    Kill condition: if this ever stops overwriting, the standalone refusal is
    guarding nothing and its justification must be revisited rather than kept out
    of habit.
    """
    established_two_hub = build_operation_identity(
        hubs={
            "primary": {"context": "primary-hub"},
            "secondary": {"context": "secondary-hub"},
        },
        operation={},
        collection_version="",
        hub_identities={
            "primary": {"cluster_uid": "real-primary-uid"},
            "secondary": {"cluster_uid": "real-secondary-uid"},
        },
    )
    standalone_primary_only = build_operation_identity(
        hubs={"primary": {"context": "primary-hub"}},
        operation={},
        collection_version="",
        hub_identities={"primary": {"cluster_uid": "real-primary-uid"}},
    )
    assert established_two_hub != standalone_primary_only
    assert established_two_hub["secondary_cluster_uid"] == "real-secondary-uid"

    stored = {
        "schema_version": "2.0",
        "phase": "finalization",
        "completed_phases": ["preflight", "finalization"],
        "operational_data": {"keep": "me"},
        "operation_identity": established_two_hub,
        "errors": [],
        "report_refs": [],
    }

    action = _make_checkpoint_action(standalone_args())
    rebuilt = action._build_reset_from_checkpoint(stored, "finalization", standalone_primary_only)

    # No exception, no mismatch -- the established two-hub identity is simply gone.
    assert rebuilt["operation_identity"] == standalone_primary_only
    assert rebuilt["operation_identity"]["secondary_cluster_uid"] == ""
    assert rebuilt["operation_identity"] != established_two_hub


@pytest.mark.parametrize("mode", ["dry_run", "validate"])
def test_standalone_identity_performs_no_live_read_outside_execute_mode(standalone_args, mode):
    """Sections 10.3.7 item 11 and 10.3.8: non-mutating modes read nothing.

    Kill condition: performing the identity read in dry_run or validate, which
    would make a preview issue a live API call.
    """
    result, execute_module = _run_standalone(standalone_args(), task_vars=_standalone_task_vars(mode=mode))
    execute_module.assert_not_called()
    assert result.get("failed") is not True, f"mode={mode} must pass through, not fail"


def test_standalone_identity_performs_no_live_read_in_check_mode(standalone_args):
    """Section 10.3.7 item 11: native check mode reads nothing and persists nothing.

    Both halves are asserted. Asserting only "no read" would still pass if check
    mode began writing the checkpoint.
    """
    args = standalone_args()
    configured = pathlib.Path(args["checkpoint"]["path"])
    action = _make_checkpoint_action(args)
    action._play_context.check_mode = True
    action._execute_module = MagicMock()
    action.run(task_vars=_standalone_task_vars())
    action._execute_module.assert_not_called()
    assert not configured.exists(), "check mode must persist nothing"


@pytest.mark.parametrize("preview_mode", ["dry_run", "validate"])
def test_a_preview_after_a_real_standalone_run_is_not_refused(standalone_args, preview_mode):
    """Regression: previewing a partially completed standalone decommission must work.

    A real execute run persists a PRIMARY-ONLY operation identity. If a later
    non-execute transition descends into the generic path with no identity, the
    canonical reader -- which admits only two-hub and secondary-only records --
    rejects that stored record, and the operator is told to "run the preflight
    identity barrier first". A one-hub decommission has no such barrier to run, and
    the operator documentation tells them to preview with dry_run after a failure.

    Kill condition: passing expected_operation_identity=None (or {}) from the
    standalone path into _run_checkpoint_transition outside execute mode. Both
    reintroduce the refusal -- {} by raising an identity mismatch instead.
    """
    args = standalone_args()
    established = _make_checkpoint_action(args)
    established._execute_module = MagicMock(return_value={"resources": [{"metadata": {"uid": "primary-uid"}}]})
    first = established.run(task_vars=_standalone_task_vars())
    assert first.get("failed") is not True
    stored = json.loads(pathlib.Path(args["checkpoint"]["path"]).read_text())
    assert stored["operation_identity"]["primary_cluster_uid"] == "primary-uid"
    assert stored["operation_identity"]["secondary_cluster_uid"] == ""

    result, execute_module = _run_standalone(
        standalone_args(**{"checkpoint": args["checkpoint"]}),
        task_vars=_standalone_task_vars(mode=preview_mode),
    )
    assert result.get("failed") is not True, result.get("msg")
    execute_module.assert_not_called()
    # And the preview left the established record exactly as it found it.
    assert json.loads(pathlib.Path(args["checkpoint"]["path"]).read_text()) == stored


@pytest.mark.parametrize("mode", ["Execute", "EXECUTE", "exec", "live", "", "run"])
def test_an_unknown_execution_mode_is_refused_before_any_read_or_write(standalone_args, mode):
    """An unrecognised mode must not be silently treated as a preview.

    Only ``execute`` performs the identity read, but every mode other than
    ``dry_run`` is treated as mutating downstream -- the role's delete guards fire on
    ``mode != 'dry_run'``. So a typo like ``Execute`` would otherwise skip the
    identity read AND skip the role's own gate while the deletes still ran, leaving a
    checkpoint carrying an empty operation identity.

    Kill condition: falling back to non-execute handling for an unknown mode.
    """
    args = standalone_args(**{})
    configured = pathlib.Path(args["checkpoint"]["path"])
    action = _make_checkpoint_action(args)
    action._execute_module = MagicMock(return_value=_namespace_result("primary-uid"))
    with pytest.raises(AnsibleActionFail, match=f"must be execute, validate or dry_run, not '{mode}'"):
        action.run(task_vars=_standalone_task_vars(mode=mode))
    action._execute_module.assert_not_called()
    assert not configured.exists(), "a refused mode must persist nothing"


def test_a_standalone_reset_status_prunes_the_phase_without_rebinding_identity(
    standalone_args,
):
    """Section 10.3.7 item 17, against the REAL action rather than a pure function.

    ``status: reset`` is a transition status, distinct from the refused reset
    CONFIGURATION. Under the explicit standalone path it must re-prove identity
    freshly, prune the decommission phase, and leave the stored identity untouched.

    Kill condition: rebinding operation_identity on a reset transition, or failing
    to prune.
    """
    args = standalone_args()
    path = pathlib.Path(args["checkpoint"]["path"])

    entered = _make_checkpoint_action(args)
    entered._execute_module = MagicMock(return_value={"resources": [{"metadata": {"uid": "primary-uid"}}]})
    entered.run(task_vars=_standalone_task_vars())

    passed = _make_checkpoint_action(standalone_args(status="pass", **{"checkpoint": args["checkpoint"]}))
    passed._execute_module = MagicMock(return_value={"resources": [{"metadata": {"uid": "primary-uid"}}]})
    passed.run(task_vars=_standalone_task_vars())
    after_pass = json.loads(path.read_text())
    assert "decommission" in after_pass["completed_phases"]
    identity_before = after_pass["operation_identity"]

    reset = _make_checkpoint_action(standalone_args(status="reset", **{"checkpoint": args["checkpoint"]}))
    reset._execute_module = MagicMock(return_value={"resources": [{"metadata": {"uid": "primary-uid"}}]})
    result = reset.run(task_vars=_standalone_task_vars())

    assert result.get("failed") is not True, result.get("msg")
    after_reset = json.loads(path.read_text())
    assert "decommission" not in after_reset["completed_phases"], "reset must prune the phase"
    assert after_reset["operation_identity"] == identity_before, "reset must not rebind identity"


def test_standalone_identity_requests_no_secondary_hub(standalone_args):
    """Section 10.3.7 item 8: one-hub semantics issue no secondary UID request."""
    task_vars = _standalone_task_vars(
        hubs={
            "primary": {
                "context": "primary-hub",
                "kubeconfig": "./kubeconfigs/primary",
            },
            "secondary": {
                "context": "secondary-hub",
                "kubeconfig": "./kubeconfigs/secondary",
            },
        }
    )
    _result, execute_module = _run_standalone(standalone_args(), task_vars=task_vars)
    routed = [call_args.kwargs.get("module_args", {}) for call_args in execute_module.call_args_list]
    assert routed, "execute mode must perform the primary identity read"
    assert all(args.get("context") == "primary-hub" for args in routed), routed
    assert not any(args.get("context") == "secondary-hub" for args in routed), routed


def test_standalone_identity_ignores_the_restore_only_internal_operation_mapping(standalone_args, tmp_path):
    """#492 review: standalone decommission binds its identity to the configured operation only.

    _acm_effective_operation belongs to restore_only.yml and has no meaning for the
    one-hub decommission entry point. A changed or stray internal mapping must not
    alter the durable identity, or a retry after a partial teardown would be refused
    at checkpoint entry.
    """
    configured = {"old_hub_action": "none", "decommission": True}
    first_vars = {**_standalone_task_vars(), "acm_switchover_operation": configured}
    first, _execute = _run_standalone(standalone_args(), task_vars=first_vars)
    assert not first.get("failed"), first

    retry_vars = {
        **first_vars,
        "_acm_effective_operation": {"restore_only": True, "method": "full", "old_hub_action": "decommission"},
    }
    retry, _execute = _run_standalone(standalone_args(), task_vars=retry_vars)
    assert not retry.get("failed"), retry

    stored = json.loads((tmp_path / "checkpoint.json").read_text(encoding="utf-8"))
    identity = stored["operation_identity"]
    assert identity["old_hub_action"] == "none"
    assert identity["restore_only"] is False


def test_standalone_identity_builds_a_primary_only_identity_that_cannot_match_a_two_hub_record(
    standalone_args,
):
    """Sections 10.3.7 items 9 and 10: an established two-hub checkpoint cannot be
    downgraded into standalone identity.

    Exact normalized equality is what refuses the pair, so the two shapes must
    genuinely differ in the secondary fields.
    """
    action = _make_checkpoint_action(standalone_args())
    primary_only = action._build_trusted_operation_identity(
        hubs={"primary": {"context": "primary-hub", "kubeconfig": "./kubeconfigs/primary"}},
        operation={},
        trusted_uids={"primary": "uid-primary"},
    )
    assert primary_only["primary_cluster_uid"] == "uid-primary"
    assert primary_only["secondary_cluster_uid"] == ""
    assert primary_only["secondary_context"] == ""

    two_hub = action._build_trusted_operation_identity(
        hubs={
            "primary": {
                "context": "primary-hub",
                "kubeconfig": "./kubeconfigs/primary",
            },
            "secondary": {
                "context": "secondary-hub",
                "kubeconfig": "./kubeconfigs/secondary",
            },
        },
        operation={},
        trusted_uids={"primary": "uid-primary", "secondary": "uid-secondary"},
    )
    assert primary_only != two_hub


@pytest.mark.parametrize(
    "read_result",
    [
        {"failed": True, "msg": "boom"},
        {"resources": []},
        {"resources": [{"metadata": {"uid": ""}}]},
        {"resources": [{"metadata": {"uid": "   "}}]},
        {"resources": [{"metadata": {}}]},
        {"resources": [{"metadata": {"uid": 17}}]},
        {"resources": [{}, {}]},
        {},
    ],
)
def test_standalone_identity_fails_closed_on_a_bad_uid_read(standalone_args, read_result):
    """Section 10.3.7 items 3 and 4: a bad identity read is fatal before teardown."""
    action = _make_checkpoint_action(standalone_args())
    action._execute_module = MagicMock(return_value=read_result)
    result = action.run(task_vars=_standalone_task_vars())
    assert result["failed"] is True
    assert "physical identity" in result["msg"]


def test_standalone_identity_fails_closed_when_the_read_raises(standalone_args):
    """Section 10.3.7 item 3: a transport failure is fatal, never a soft pass."""
    action = _make_checkpoint_action(standalone_args())
    action._execute_module = MagicMock(side_effect=RuntimeError("connection refused"))
    result = action.run(task_vars=_standalone_task_vars())
    assert result["failed"] is True
    assert "physical identity" in result["msg"]


def test_standalone_identity_writes_nothing_outside_the_configured_checkpoint_path(standalone_args, tmp_path):
    """Regression guard for this suite itself.

    An execute-mode standalone transition PERSISTS. If any test in this file used a
    repo-relative checkpoint path, it would leave a real file in the working tree
    that later tests would read back as if it were their own state.
    """
    args = standalone_args()
    configured = pathlib.Path(args["checkpoint"]["path"])
    result, _execute = _run_standalone(args)
    assert result.get("failed") is not True
    assert configured.exists(), "the execute transition must persist to the configured path"
    assert configured.parent == tmp_path


# --- R4-04 Task 3: corrupt/unreadable store, status: update, rewind guard -------------

_R4_04_VECTORS = (
    pathlib.Path(__file__).resolve().parents[7] / "tests" / "fixtures" / "r4_04_migration_evidence_vectors.json"
)
_ACTION = "ansible_collections.tomazb.acm_switchover.plugins.action.checkpoint_phase"


def _journal_transition(case_id: str) -> dict:
    if not _R4_04_VECTORS.is_file():
        pytest.skip("the shared R4-04 vectors live in the repository checkout")
    cases = json.loads(_R4_04_VECTORS.read_text(encoding="utf-8"))["cases"]
    return next(case["input"] for case in cases if case["id"] == case_id)


def _first_journal() -> dict:
    """A pre-mutation journal: the legal freeze write."""
    return _journal_transition("transition-pre-to-completed")["previous"]


def _next_journal() -> dict:
    """A legal successor of _first_journal()."""
    return _journal_transition("transition-pre-to-completed")["candidate"]


def _rewritten_journal() -> dict:
    """Valid on its own, but rewrites _first_journal()'s frozen run_id."""
    return _journal_transition("transition-run-id-changed-blocks")["candidate"]


def _write_phase_checkpoint(tmp_path, *, phase="activation", completed=("preflight", "primary_prep"), data=None):
    path = tmp_path / "checkpoint.json"
    checkpoint = {
        "schema_version": "2.0",
        "phase": phase,
        "phase_status": "enter",
        "completed_phases": list(completed),
        "operational_data": dict({"argocd_run_id": "run-1"} if data is None else data),
        "operation_identity": _canonical_normal_operation_identity(),
        "errors": [{"phase": "primary_prep", "error": "earlier"}],
        "report_refs": [{"phase": "preflight", "path": "reports/preflight.json", "kind": "json-report"}],
        "created_at": "2026-01-01T00:00:00+00:00",
        "updated_at": "2026-01-01T00:00:00+00:00",
    }
    path.write_text(json.dumps(checkpoint), encoding="utf-8")
    return path


def _dir_snapshot(tmp_path) -> dict:
    return {entry.name: entry.read_bytes() for entry in sorted(tmp_path.iterdir())}


def _update_action(path, *, phase="activation", enabled=True, operational_data=None, **extra):
    args = {
        "phase": phase,
        "checkpoint": {"enabled": enabled, "backend": "file", "path": str(path)},
        "status": "update",
        "operational_data": {"migration_backups": _first_journal()} if operational_data is None else operational_data,
    }
    args.update(extra)
    return _make_checkpoint_action(args)


def _enter_action(path, *, phase="activation", status="enter", **checkpoint):
    config = {"enabled": True, "backend": "file", "path": str(path)}
    config.update(checkpoint)
    return _make_checkpoint_action({"phase": phase, "checkpoint": config, "status": status})


# corrupt / unreadable store


def test_a_corrupt_checkpoint_keeps_blocking_later_invocations(tmp_path):
    path = tmp_path / "checkpoint.json"
    path.write_text("{not json")
    first = _enter_action(path, phase="preflight").run(task_vars=_task_vars_with_operation_identity())
    second = _enter_action(path, phase="preflight").run(task_vars=_task_vars_with_operation_identity())
    assert first["failed"] is True
    assert second["failed"] is True
    assert "corrupted" in second["msg"]
    assert path.read_text() == "{not json"


def test_a_failed_forensic_copy_fails_closed_and_keeps_the_original(tmp_path):
    path = tmp_path / "checkpoint.json"
    path.write_text("{not json")
    with patch(f"{_ACTION}.shutil.copy2", side_effect=OSError("disk full")):
        result = _enter_action(path, phase="preflight").run(task_vars=_task_vars_with_operation_identity())
    assert result["failed"] is True
    assert "disk full" in result["msg"]
    assert _dir_snapshot(tmp_path) == {"checkpoint.json": b"{not json"}


@pytest.mark.parametrize(
    "decoded",
    [[], "text", 7, None],
)
def test_structurally_corrupt_json_is_preserved_like_invalid_json(tmp_path, decoded):
    path = tmp_path / "checkpoint.json"
    text = json.dumps(decoded)
    path.write_text(text)
    result = _enter_action(path, phase="preflight").run(task_vars=_task_vars_with_operation_identity())
    assert result["failed"] is True
    assert "corrupted" in result["msg"]
    assert path.read_text() == text
    copies = [entry for entry in tmp_path.iterdir() if entry.name.startswith("checkpoint.json.corrupt-")]
    assert len(copies) == 1
    assert copies[0].read_text() == text


def test_a_checkpoint_that_is_not_valid_utf8_is_preserved_like_invalid_json(tmp_path):
    path = tmp_path / "checkpoint.json"
    raw = b'{"schema_version": "\xff\xfe"}'
    path.write_bytes(raw)
    result = _enter_action(path, phase="preflight").run(task_vars=_task_vars_with_operation_identity())
    assert result["failed"] is True
    assert "corrupted" in result["msg"]
    assert path.read_bytes() == raw
    copies = [entry for entry in tmp_path.iterdir() if entry.name.startswith("checkpoint.json.corrupt-")]
    assert len(copies) == 1
    assert copies[0].read_bytes() == raw


@pytest.mark.parametrize("mode, check_mode", [("dry_run", False), ("validate", False), ("execute", True)])
@pytest.mark.parametrize("text", ["{not json", "[]"])
def test_a_non_mutating_run_reports_corruption_without_writing(tmp_path, mode, check_mode, text):
    path = tmp_path / "checkpoint.json"
    path.write_text(text)
    action = _enter_action(path, phase="preflight")
    action._play_context.check_mode = check_mode
    result = action.run(task_vars=_task_vars_with_operation_identity(mode=mode))
    assert result["failed"] is True
    assert "corrupted" in result["msg"]
    assert _dir_snapshot(tmp_path) == {"checkpoint.json": text.encode()}


def test_the_teardown_data_route_never_copies_a_corrupt_checkpoint(tmp_path):
    path = tmp_path / "checkpoint.json"
    path.write_text("[1]")
    action = _make_checkpoint_action(
        {"read_facts": True, "checkpoint": {"enabled": True, "backend": "file", "path": str(path)}}
    )
    result = action.run(task_vars=_task_vars_with_operation_identity())
    assert result["failed"] is True
    assert _dir_snapshot(tmp_path) == {"checkpoint.json": b"[1]"}


def test_an_unreadable_checkpoint_blocks_without_a_forensic_copy(tmp_path):
    path = _write_phase_checkpoint(tmp_path)
    before = _dir_snapshot(tmp_path)
    with patch("builtins.open", side_effect=PermissionError("denied")):
        result = _enter_action(path).run(task_vars=_task_vars_with_operation_identity())
    assert result["failed"] is True
    assert "Cannot read checkpoint file" in result["msg"]
    assert "corrupted" not in result["msg"]
    assert _dir_snapshot(tmp_path) == before


def test_the_full_reset_still_recovers_a_corrupt_checkpoint(tmp_path):
    path = tmp_path / "checkpoint.json"
    path.write_text("{not json")
    result = _run_full_reset_at_the_barrier(tmp_path)
    assert result.get("failed") is not True
    stored = json.loads(path.read_text())
    assert stored["phase"] == "preflight"
    assert stored["operational_data"] == {}


# status: update


def _stored(path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def test_update_writes_the_journal_and_leaves_every_phase_field_unchanged(tmp_path):
    path = _write_phase_checkpoint(tmp_path)
    before = _stored(path)
    result = _update_action(path).run(task_vars=_task_vars_with_operation_identity())
    assert result.get("failed") is not True
    assert result["changed"] is True
    after = _stored(path)
    assert after["operational_data"] == {"argocd_run_id": "run-1", "migration_backups": _first_journal()}
    assert after["updated_at"] != before["updated_at"]
    for key in set(before) - {"operational_data", "updated_at"}:
        assert after[key] == before[key], key
    assert set(after) == set(before)
    assert result["checkpoint"] == after


def test_update_replaces_the_whole_journal_on_a_legal_transition(tmp_path):
    path = _write_phase_checkpoint(tmp_path, data={"migration_backups": _first_journal()})
    action = _update_action(path, operational_data={"migration_backups": _next_journal()})
    result = action.run(task_vars=_task_vars_with_operation_identity())
    assert result["changed"] is True
    assert _stored(path)["operational_data"] == {"migration_backups": _next_journal()}


def test_an_identical_update_is_not_a_change(tmp_path):
    path = _write_phase_checkpoint(tmp_path, data={"migration_backups": _first_journal()})
    before = _dir_snapshot(tmp_path)
    action = _update_action(path)
    with patch.object(action, "_save_checkpoint", side_effect=AssertionError("no write expected")):
        result = action.run(task_vars=_task_vars_with_operation_identity())
    assert result["changed"] is False
    assert _dir_snapshot(tmp_path) == before


@pytest.mark.parametrize(
    "stored, candidate, fragment",
    [
        ("first", "rewritten", "frozen_field_changed"),
        (None, "next", "invalid_freeze_write"),
        (None, {"schema_version": 2}, "malformed_journal"),
        (None, {}, "non-empty"),
        (None, None, "non-empty"),
        (None, "journal-as-text", "non-empty"),
        (None, "omitted", "non-empty"),
    ],
)
def test_an_unacceptable_update_fails_without_writing(tmp_path, stored, candidate, fragment):
    journals = {"first": _first_journal, "next": _next_journal, "rewritten": _rewritten_journal}
    data = {"migration_backups": journals[stored]()} if stored else None
    path = _write_phase_checkpoint(tmp_path, data=data)
    operational_data: dict
    if candidate == "omitted":
        operational_data = {"argocd_run_id": "run-2"}
    elif candidate == "journal-as-text":
        operational_data = {"migration_backups": "journal"}
    else:
        value = journals[candidate]() if isinstance(candidate, str) else candidate
        operational_data = {"migration_backups": value}
    before = _dir_snapshot(tmp_path)
    result = _update_action(path, operational_data=operational_data).run(task_vars=_task_vars_with_operation_identity())
    assert result["failed"] is True
    assert fragment in result["msg"]
    assert _dir_snapshot(tmp_path) == before


def test_an_update_over_an_invalid_stored_journal_fails(tmp_path):
    path = _write_phase_checkpoint(tmp_path, data={"migration_backups": {"schema_version": 9}})
    before = _dir_snapshot(tmp_path)
    result = _update_action(path).run(task_vars=_task_vars_with_operation_identity())
    assert result["failed"] is True
    assert _dir_snapshot(tmp_path) == before


@pytest.mark.parametrize("extra", [{"error": "boom"}, {"report_ref": "reports/activation.json"}])
def test_update_rejects_error_and_report_ref(tmp_path, extra):
    path = _write_phase_checkpoint(tmp_path)
    before = _dir_snapshot(tmp_path)
    result = _update_action(path, **extra).run(task_vars=_task_vars_with_operation_identity())
    assert result["failed"] is True
    assert "status: update" in result["msg"]
    assert _dir_snapshot(tmp_path) == before


def test_update_requires_an_existing_checkpoint(tmp_path):
    path = tmp_path / "checkpoint.json"
    result = _update_action(path).run(task_vars=_task_vars_with_operation_identity())
    assert result["failed"] is True
    assert "existing checkpoint" in result["msg"]
    assert not path.exists()


@pytest.mark.parametrize("requested", ["primary_prep", "post_activation"])
def test_update_requires_the_current_phase(tmp_path, requested):
    path = _write_phase_checkpoint(tmp_path)
    before = _dir_snapshot(tmp_path)
    result = _update_action(path, phase=requested).run(task_vars=_task_vars_with_operation_identity())
    assert result["failed"] is True
    assert "current phase" in result["msg"]
    assert _dir_snapshot(tmp_path) == before


def test_update_refuses_a_legacy_checkpoint(tmp_path):
    path = tmp_path / "checkpoint.json"
    path.write_text(json.dumps({"schema_version": "1.0", "phase": "activation", "completed_phases": []}))
    before = _dir_snapshot(tmp_path)
    result = _update_action(path).run(task_vars=_task_vars_with_operation_identity())
    assert result["failed"] is True
    assert _dir_snapshot(tmp_path) == before


def test_update_refuses_a_checkpoint_without_an_operation_identity(tmp_path):
    path = _write_phase_checkpoint(tmp_path)
    stored = _stored(path)
    stored["operation_identity"] = None
    path.write_text(json.dumps(stored))
    before = _dir_snapshot(tmp_path)
    result = _update_action(path).run(task_vars=_task_vars_with_operation_identity())
    assert result["failed"] is True
    assert "operation identity" in result["msg"]
    assert _dir_snapshot(tmp_path) == before


@pytest.mark.parametrize("mode", ["execute", "dry_run", "validate"])
def test_a_journal_update_with_checkpointing_disabled_is_refused(tmp_path, mode):
    path = _write_phase_checkpoint(tmp_path)
    before = _dir_snapshot(tmp_path)
    result = _update_action(path, enabled=False).run(task_vars=_task_vars_with_operation_identity(mode=mode))
    assert result["failed"] is True
    assert "checkpointing is disabled" in result["msg"]
    assert _dir_snapshot(tmp_path) == before


@pytest.mark.parametrize("mode, check_mode", [("dry_run", False), ("validate", False), ("execute", True)])
def test_a_non_mutating_update_validates_but_writes_nothing(tmp_path, mode, check_mode):
    path = _write_phase_checkpoint(tmp_path)
    before = _dir_snapshot(tmp_path)
    action = _update_action(path)
    action._play_context.check_mode = check_mode
    with patch.object(action, "_save_checkpoint", side_effect=AssertionError("no write expected")):
        result = action.run(task_vars=_task_vars_with_operation_identity(mode=mode))
    assert result.get("failed") is not True
    assert result["changed"] is False
    assert _dir_snapshot(tmp_path) == before


@pytest.mark.parametrize("mode, check_mode", [("dry_run", False), ("execute", True)])
def test_a_non_mutating_update_still_rejects_a_bad_candidate(tmp_path, mode, check_mode):
    path = _write_phase_checkpoint(tmp_path, data={"migration_backups": _first_journal()})
    action = _update_action(path, operational_data={"migration_backups": _rewritten_journal()})
    action._play_context.check_mode = check_mode
    result = action.run(task_vars=_task_vars_with_operation_identity(mode=mode))
    assert result["failed"] is True
    assert "frozen_field_changed" in result["msg"]


def test_an_update_write_failure_propagates(tmp_path):
    path = _write_phase_checkpoint(tmp_path)
    with patch(f"{_ACTION}.os.replace", side_effect=OSError("read-only file system")):
        result = _update_action(path).run(task_vars=_task_vars_with_operation_identity())
    assert result["failed"] is True
    assert "read-only file system" in result["msg"]


def test_an_update_directory_durability_failure_is_indeterminate(tmp_path):
    path = _write_phase_checkpoint(tmp_path)
    action = _update_action(path)
    with patch.object(action, "_fsync_parent_directory", side_effect=OSError("EIO")):
        result = action.run(task_vars=_task_vars_with_operation_identity())
    assert result["failed"] is True
    assert "indeterminate" in result["msg"]


@pytest.mark.parametrize("status", ["enter", "pass", "fail", "reset"])
def test_phase_transitions_cannot_carry_the_journal(tmp_path, status):
    path = _write_phase_checkpoint(tmp_path)
    before = _dir_snapshot(tmp_path)
    action = _make_checkpoint_action(
        {
            "phase": "activation",
            "checkpoint": {"enabled": True, "backend": "file", "path": str(path)},
            "status": status,
            "operational_data": {"migration_backups": _first_journal()},
        }
    )
    result = action.run(task_vars=_task_vars_with_operation_identity())
    assert result["failed"] is True
    assert "status: update" in result["msg"]
    assert _dir_snapshot(tmp_path) == before


def test_a_pass_transition_is_unchanged_and_keeps_a_stored_journal(tmp_path):
    path = _write_phase_checkpoint(tmp_path, data={"argocd_run_id": "run-1", "migration_backups": _first_journal()})
    before = _stored(path)
    action = _make_checkpoint_action(
        {
            "phase": "activation",
            "checkpoint": {"enabled": True, "backend": "file", "path": str(path)},
            "status": "pass",
            "operational_data": {"argocd_run_id": "run-1"},
        }
    )
    result = action.run(task_vars=_task_vars_with_operation_identity())
    after = _stored(path)
    assert result["changed"] is True
    assert after["completed_phases"] == ["preflight", "primary_prep", "activation"]
    assert after["phase_status"] == "pass"
    assert after["operational_data"] == before["operational_data"]
    for key in set(before) - {"completed_phases", "phase_status", "updated_at"}:
        assert after[key] == before[key], key


# reset_from / rewind


def test_a_pre_freeze_rewind_with_a_journal_is_refused_before_mutation(tmp_path):
    path = _write_phase_checkpoint(
        tmp_path, completed=("preflight", "primary_prep", "activation"), data={"migration_backups": _first_journal()}
    )
    before = _dir_snapshot(tmp_path)
    action = _enter_action(path, phase="primary_prep", reset_from="primary_prep")
    result = action.run(task_vars=_task_vars_with_operation_identity())
    assert result["failed"] is True
    assert "full checkpoint reset" in result["msg"]
    assert _dir_snapshot(tmp_path) == before


@pytest.mark.parametrize("status", ["enter", "reset"])
def test_a_rewind_to_activation_keeps_the_journal(tmp_path, status):
    path = _write_phase_checkpoint(
        tmp_path,
        phase="post_activation",
        completed=("preflight", "primary_prep", "activation"),
        data={"argocd_run_id": "run-1", "migration_backups": _first_journal()},
    )
    action = _enter_action(path, phase="activation", status=status, reset_from="activation")
    result = action.run(task_vars=_task_vars_with_operation_identity())
    assert result.get("failed") is not True
    after = _stored(path)
    assert after["completed_phases"] == ["preflight", "primary_prep"]
    assert after["operational_data"]["migration_backups"] == _first_journal()
    assert after["operational_data"]["argocd_run_id"] == "run-1"


def test_a_stale_pre_freeze_reset_from_does_not_block_a_later_phase(tmp_path):
    """reset_from rides along in every task's checkpoint config; once its phase is no
    longer completed nothing is rewound, so an existing journal is not refused."""
    path = _write_phase_checkpoint(
        tmp_path,
        phase="activation",
        completed=("preflight", "activation"),
        data={"migration_backups": _first_journal()},
    )
    action = _enter_action(path, phase="post_activation", reset_from="primary_prep")
    result = action.run(task_vars=_task_vars_with_operation_identity())
    assert result.get("failed") is not True
    assert _stored(path)["operational_data"]["migration_backups"] == _first_journal()


@pytest.mark.parametrize("reset_from", ["primary_prep", "activation", "finalization"])
def test_an_invalid_journal_blocks_reset_from_even_without_pruning(tmp_path, reset_from):
    path = _write_phase_checkpoint(tmp_path, completed=("preflight",), data={"migration_backups": {"bad": 1}})
    before = _dir_snapshot(tmp_path)
    result = _enter_action(path, reset_from=reset_from).run(task_vars=_task_vars_with_operation_identity())
    assert result["failed"] is True
    assert "invalid" in result["msg"]
    assert _dir_snapshot(tmp_path) == before


def _write_non_mapping_operational_data_checkpoint(tmp_path):
    path = tmp_path / "checkpoint.json"
    path.write_text(
        json.dumps(
            {
                "schema_version": "2.0",
                "phase": "activation",
                "completed_phases": ["preflight", "primary_prep"],
                "operational_data": "bad",
                "operation_identity": _canonical_normal_operation_identity(),
            }
        )
    )
    return path


@pytest.mark.parametrize("status", ["enter", "reset"])
def test_a_reset_from_over_a_non_mapping_operational_data_behaves_as_before(tmp_path, status):
    """Dormancy: no journal slot can exist in a non-mapping container, so the journal
    guards stay out of the way and pruning plus the resume summary heal it, as on the base."""
    path = _write_non_mapping_operational_data_checkpoint(tmp_path)
    result = _enter_action(path, phase="primary_prep", status=status, reset_from="primary_prep").run(
        task_vars=_task_vars_with_operation_identity()
    )
    assert result.get("failed") is not True
    stored = _stored(path)
    assert stored["completed_phases"] == ["preflight"]
    if status == "enter":
        assert stored["operational_data"] == {"resume_summary": {"resume_start_phase": "primary_prep"}}


@pytest.mark.parametrize("status", ["enter", "reset", "fail"])
def test_check_mode_over_a_non_mapping_operational_data_behaves_as_before(tmp_path, status):
    path = _write_non_mapping_operational_data_checkpoint(tmp_path)
    before = _dir_snapshot(tmp_path)
    action = _enter_action(path, phase="primary_prep", status=status, reset_from="primary_prep")
    action._play_context.check_mode = True
    result = action.run(task_vars=_task_vars_with_operation_identity())
    assert result.get("failed") is not True
    assert result["changed"] is False
    assert _dir_snapshot(tmp_path) == before


def test_a_bare_reset_over_a_non_mapping_operational_data_behaves_as_before(tmp_path):
    path = _write_non_mapping_operational_data_checkpoint(tmp_path)
    result = _bare_reset_action(path, "primary_prep").run(task_vars=_task_vars_with_operation_identity())
    assert result.get("failed") is not True
    assert _stored(path)["completed_phases"] == ["preflight"]


def test_check_mode_previews_the_rewind_refusal(tmp_path):
    path = _write_phase_checkpoint(
        tmp_path, completed=("preflight", "primary_prep", "activation"), data={"migration_backups": _first_journal()}
    )
    before = _dir_snapshot(tmp_path)
    action = _enter_action(path, phase="primary_prep", reset_from="primary_prep")
    action._play_context.check_mode = True
    result = action.run(task_vars=_task_vars_with_operation_identity())
    assert result["failed"] is True
    assert "full checkpoint reset" in result["msg"]
    assert _dir_snapshot(tmp_path) == before


def test_the_full_reset_is_the_path_that_drops_a_journal(tmp_path):
    path = _write_phase_checkpoint(
        tmp_path, completed=("preflight", "primary_prep", "activation"), data={"migration_backups": _first_journal()}
    )
    result = _run_full_reset_at_the_barrier(tmp_path)
    assert result.get("failed") is not True
    assert "migration_backups" not in _stored(path)["operational_data"]


def test_a_rewind_without_a_journal_prunes_as_before(tmp_path):
    path = _write_phase_checkpoint(tmp_path, completed=("preflight", "primary_prep", "activation"))
    result = _enter_action(path, phase="primary_prep", reset_from="primary_prep").run(
        task_vars=_task_vars_with_operation_identity()
    )
    assert result.get("failed") is not True
    assert _stored(path)["completed_phases"] == ["preflight"]


# --- Task 3 review findings -------------------------------------------------------------


def test_a_legacy_rebuild_refuses_a_journal_bearing_checkpoint(tmp_path):
    """Finding 1: the unsafe-legacy rebuild would otherwise start from empty operational_data."""
    path = tmp_path / "checkpoint.json"
    path.write_text(
        json.dumps(
            {
                "schema_version": "1.0",
                "phase": "preflight",
                "completed_phases": ["preflight"],
                "operational_data": {"migration_backups": _first_journal()},
            }
        )
    )
    before = _dir_snapshot(tmp_path)
    result = _enter_action(path, phase="activation", reset_from="activation").run(
        task_vars=_task_vars_with_operation_identity()
    )
    assert result["failed"] is True
    assert "holds a migration journal but no established operation identity" in result["msg"]
    assert _dir_snapshot(tmp_path) == before

    args = _identity_barrier_args(tmp_path)
    args["checkpoint"]["reset_from"] = "activation"
    result = _run_barrier_with_live_uids(_make_checkpoint_action(args), _task_vars_for_mode("execute"))
    assert result["failed"] is True
    assert _UNCOMPARED_SCHEMA in result["msg"]
    assert "checkpoint.reset: true, which discards the recorded migration journal" in result["msg"]
    assert _dir_snapshot(tmp_path) == before


@pytest.mark.parametrize("stored", [None, {"schema_version": 9}])
def test_a_legacy_rebuild_refuses_an_invalid_journal_too(tmp_path, stored):
    path = tmp_path / "checkpoint.json"
    path.write_text(
        json.dumps(
            {
                "schema_version": "1.0",
                "completed_phases": ["preflight"],
                "operational_data": {"migration_backups": stored},
            }
        )
    )
    before = _dir_snapshot(tmp_path)
    result = _enter_action(path, phase="activation", reset=True).run(task_vars=_task_vars_with_operation_identity())
    assert result["failed"] is True
    assert _dir_snapshot(tmp_path) == before


def test_a_rewind_does_not_rebuild_a_journal_free_legacy_checkpoint(tmp_path):
    """#646: what schema 1.0 recorded was never compared with a hub. Only the full reset replaces it."""
    path = tmp_path / "checkpoint.json"
    path.write_text(
        json.dumps({"schema_version": "1.0", "completed_phases": ["preflight"], "operational_data": {"x": "y"}})
    )
    before = _dir_snapshot(tmp_path)
    args = _identity_barrier_args(tmp_path)
    args["checkpoint"]["reset_from"] = "activation"
    result = _run_barrier_with_live_uids(_make_checkpoint_action(args), _task_vars_for_mode("execute"))
    assert result["failed"] is True
    assert _UNCOMPARED_SCHEMA in result["msg"]
    assert _dir_snapshot(tmp_path) == before

    assert _run_full_reset_at_the_barrier(tmp_path).get("failed") is not True
    assert _stored(path)["schema_version"] == "2.0"
    assert _stored(path)["completed_phases"] == []
    assert "x" not in _stored(path)["operational_data"]
    assert _stored(path)["operation_identity"]["primary_cluster_uid"] == "LIVE-PRIMARY"


def test_the_full_reset_still_replaces_a_journal_bearing_legacy_checkpoint(tmp_path):
    path = tmp_path / "checkpoint.json"
    path.write_text(
        json.dumps(
            {"schema_version": "1.0", "completed_phases": ["preflight"], "operational_data": {"migration_backups": {}}}
        )
    )
    result = _run_full_reset_at_the_barrier(tmp_path)
    assert result.get("failed") is not True
    assert _stored(path)["operational_data"] == {}


def test_entering_a_pre_freeze_phase_under_a_pre_freeze_reset_from_is_refused_without_pruning(tmp_path):
    """Finding 2, Codex's input: nothing to prune, but the phase would move back before the freeze."""
    path = _write_phase_checkpoint(
        tmp_path, phase="activation", completed=("preflight",), data={"migration_backups": _first_journal()}
    )
    before = _dir_snapshot(tmp_path)
    result = _enter_action(path, phase="primary_prep", reset_from="primary_prep").run(
        task_vars=_task_vars_with_operation_identity()
    )
    assert result["failed"] is True
    assert "full checkpoint reset" in result["msg"]
    assert _dir_snapshot(tmp_path) == before


def test_a_realistic_run_with_a_stale_reset_from_primary_prep(tmp_path):
    """Finding 2 walk-through: reset_from rides along on every task of the run.

    The journal is written in activation (PR C), after the activation enter. The rewind
    is applied once per invocation (#332): the process-scoped fence the first enter
    returns keeps every later enter from pruning again, so the primary_prep this run
    completed stays completed. A later rerun with the same option is refused at its
    first enter.
    """
    path = _write_phase_checkpoint(
        tmp_path,
        phase="finalization",
        completed=("preflight", "primary_prep", "activation", "post_activation"),
        data={},
    )
    task_vars = _task_vars_with_operation_identity()

    def step(phase, status="enter", **extra):
        action = _make_checkpoint_action(
            {
                "phase": phase,
                "checkpoint": {"enabled": True, "backend": "file", "path": str(path), "reset_from": "primary_prep"},
                "status": status,
                **extra,
            }
        )
        result = action.run(task_vars=dict(task_vars))
        # Ansible keeps returned facts for the rest of the process.
        task_vars.update(result.get("ansible_facts") or {})
        return result

    # No journal yet: the operator's rewind prunes primary_prep and everything after it.
    assert step("preflight").get("failed") is not True
    assert _stored(path)["completed_phases"] == ["preflight"]
    assert step("primary_prep").get("failed") is not True
    assert step("primary_prep", "pass").get("failed") is not True
    assert _stored(path)["completed_phases"] == ["preflight", "primary_prep"]
    # #332: the rewind was consumed by the preflight enter; the activation enter does not
    # re-prune the primary_prep marker this same run just completed.
    assert step("activation").get("failed") is not True
    assert _stored(path)["completed_phases"] == ["preflight", "primary_prep"]
    # Activation freezes the journal mid-phase, then completes.
    assert step("activation", "update", operational_data={"migration_backups": _first_journal()})["changed"] is True
    assert step("activation", "pass").get("failed") is not True
    assert _stored(path)["completed_phases"] == ["preflight", "primary_prep", "activation"]
    # Later enters carry the stale option but prune nothing and move nothing back.
    for phase in ("post_activation", "finalization"):
        assert step(phase).get("failed") is not True, phase
        assert step(phase, "pass").get("failed") is not True, phase
    assert _stored(path)["completed_phases"] == [
        "preflight",
        "primary_prep",
        "activation",
        "post_activation",
        "finalization",
    ]
    assert _stored(path)["operational_data"]["migration_backups"] == _first_journal()
    # A rerun (a new process) with the same option starts at preflight: it would prune the
    # pre-freeze primary_prep over the journal, so it is refused.
    task_vars.pop("_acm_switchover_rewind_consumed")
    before = _dir_snapshot(tmp_path)
    assert step("preflight")["failed"] is True
    assert _dir_snapshot(tmp_path) == before


@pytest.mark.parametrize("mode", ["execute", "dry_run", "validate"])
def test_standalone_decommission_refuses_status_update(standalone_args, mode):
    """Finding 5: no standalone journal exists, and the preview path validates nothing."""
    result, execute_module = _run_standalone(
        standalone_args(status="update", operational_data={"migration_backups": {"x": 1}}),
        _standalone_task_vars(mode=mode),
    )
    assert result["failed"] is True
    assert "status: update" in result["msg"]
    execute_module.assert_not_called()


@pytest.mark.parametrize(
    "identity",
    [None, dict(_canonical_normal_operation_identity(), primary_kubeconfig="/legacy/primary")],
)
@pytest.mark.parametrize("mode, check_mode", [("execute", True), ("dry_run", False)])
def test_a_non_mutating_update_requires_the_established_identity(tmp_path, identity, mode, check_mode):
    """Finding 5: check mode applies the same established-identity rule as execution."""
    path = _write_phase_checkpoint(tmp_path, completed=())
    stored = _stored(path)
    stored["operation_identity"] = identity
    path.write_text(json.dumps(stored))
    before = _dir_snapshot(tmp_path)
    action = _update_action(path)
    action._play_context.check_mode = check_mode
    result = action.run(task_vars=_task_vars_with_operation_identity(mode=mode))
    assert result["failed"] is True
    assert "established operation identity" in result["msg"]
    assert _dir_snapshot(tmp_path) == before


# --- explicit status: reset and the legacy-rebuild preview ----------------------------------


def _bare_reset_action(path, phase, *, check_mode=False, **checkpoint):
    action = _enter_action(path, phase=phase, status="reset", **checkpoint)
    action._play_context.check_mode = check_mode
    return action


@pytest.mark.parametrize("mode, check_mode", [("execute", False), ("dry_run", False), ("execute", True)])
@pytest.mark.parametrize("stored", [None, {"schema_version": 9}])
@pytest.mark.parametrize("phase", ["primary_prep", "activation", "finalization"])
def test_a_bare_reset_is_refused_over_an_invalid_journal(tmp_path, mode, check_mode, stored, phase):
    """Codex's input: no reset_from, status: reset still un-completes a phase."""
    path = _write_phase_checkpoint(tmp_path, data={"migration_backups": stored})
    before = _dir_snapshot(tmp_path)
    result = _bare_reset_action(path, phase, check_mode=check_mode).run(
        task_vars=_task_vars_with_operation_identity(mode=mode)
    )
    assert result["failed"] is True
    assert "invalid" in result["msg"]
    assert _dir_snapshot(tmp_path) == before


@pytest.mark.parametrize("mode, check_mode", [("execute", False), ("dry_run", False), ("execute", True)])
@pytest.mark.parametrize("phase", ["preflight", "primary_prep"])
def test_a_bare_pre_freeze_reset_is_refused_over_a_valid_journal(tmp_path, mode, check_mode, phase):
    path = _write_phase_checkpoint(tmp_path, data={"migration_backups": _first_journal()})
    before = _dir_snapshot(tmp_path)
    result = _bare_reset_action(path, phase, check_mode=check_mode).run(
        task_vars=_task_vars_with_operation_identity(mode=mode)
    )
    assert result["failed"] is True
    assert "full checkpoint reset" in result["msg"]
    assert _dir_snapshot(tmp_path) == before


def test_the_failure_rescue_reset_is_refused_once_a_journal_exists(tmp_path):
    """switchover.yml's rescue task (phase primary_prep, reset_from primary_prep, status reset)."""
    path = _write_phase_checkpoint(tmp_path, data={"migration_backups": _first_journal()})
    before = _dir_snapshot(tmp_path)
    result = _bare_reset_action(path, "primary_prep", reset_from="primary_prep").run(
        task_vars=_task_vars_with_operation_identity()
    )
    assert result["failed"] is True
    assert _dir_snapshot(tmp_path) == before


@pytest.mark.parametrize("phase", ["activation", "post_activation", "finalization"])
def test_a_bare_reset_at_or_after_activation_keeps_a_valid_journal(tmp_path, phase):
    path = _write_phase_checkpoint(
        tmp_path,
        phase=phase,
        completed=("preflight", "primary_prep", "activation", "post_activation", "finalization"),
        data={"migration_backups": _first_journal()},
    )
    result = _bare_reset_action(path, phase).run(task_vars=_task_vars_with_operation_identity())
    assert result.get("failed") is not True
    assert phase not in _stored(path)["completed_phases"]
    assert _stored(path)["operational_data"]["migration_backups"] == _first_journal()


def test_a_journal_free_bare_reset_is_unchanged(tmp_path):
    path = _write_phase_checkpoint(tmp_path, data={"argocd_run_id": "run-1"})
    result = _bare_reset_action(path, "primary_prep").run(task_vars=_task_vars_with_operation_identity())
    assert result["changed"] is True
    stored = _stored(path)
    assert stored["phase"] == "primary_prep"
    assert stored["phase_status"] == "reset"
    assert stored["completed_phases"] == ["preflight"]
    assert stored["operational_data"] == {"argocd_run_id": "run-1"}


@pytest.mark.parametrize("mode, check_mode", [("execute", False), ("dry_run", False), ("execute", True)])
def test_every_mode_refuses_a_journal_bearing_legacy_rebuild(tmp_path, mode, check_mode):
    """The preview shares the execution eligibility check for the legacy rebuild."""
    path = tmp_path / "checkpoint.json"
    path.write_text(
        json.dumps(
            {
                "schema_version": "1.0",
                "phase": "preflight",
                "completed_phases": ["preflight"],
                "operational_data": {"migration_backups": _first_journal()},
            }
        )
    )
    before = _dir_snapshot(tmp_path)
    action = _enter_action(path, phase="activation", reset_from="activation")
    action._play_context.check_mode = check_mode
    result = action.run(task_vars=_task_vars_with_operation_identity(mode=mode))
    assert result["failed"] is True
    if mode == "execute" and not check_mode:
        assert "holds a migration journal but no established operation identity" in result["msg"]
    else:
        assert "Refusing to rebuild a schema 1.0 checkpoint that carries a migration journal" in result["msg"]
    assert _dir_snapshot(tmp_path) == before


def test_check_mode_still_previews_a_journal_free_legacy_rebuild(tmp_path):
    path = tmp_path / "checkpoint.json"
    path.write_text(json.dumps({"schema_version": "1.0", "completed_phases": ["preflight"], "operational_data": {}}))
    before = _dir_snapshot(tmp_path)
    action = _enter_action(path, phase="activation", reset_from="activation")
    action._play_context.check_mode = True
    result = action.run(task_vars=_task_vars_with_operation_identity())
    assert result.get("failed") is not True
    assert _dir_snapshot(tmp_path) == before


def test_check_mode_previews_the_full_reset_over_a_journal_bearing_legacy_checkpoint(tmp_path):
    path = tmp_path / "checkpoint.json"
    path.write_text(
        json.dumps(
            {"schema_version": "1.0", "completed_phases": ["preflight"], "operational_data": {"migration_backups": {}}}
        )
    )
    before = _dir_snapshot(tmp_path)
    action = _enter_action(path, phase="preflight", reset=True)
    action._play_context.check_mode = True
    result = action.run(task_vars=_task_vars_with_operation_identity())
    assert result.get("failed") is not True
    assert _dir_snapshot(tmp_path) == before


# --- status: fail across the freeze -------------------------------------------------------


def _fail_action(path, phase, *, check_mode=False):
    action = _make_checkpoint_action(
        {
            "phase": phase,
            "checkpoint": {"enabled": True, "backend": "file", "path": str(path)},
            "status": "fail",
            "error": "boom",
        }
    )
    action._play_context.check_mode = check_mode
    return action


@pytest.mark.parametrize("mode, check_mode", [("execute", False), ("dry_run", False), ("execute", True)])
@pytest.mark.parametrize("journal", ["valid", "invalid"])
@pytest.mark.parametrize("phase", ["preflight", "primary_prep"])
def test_a_pre_freeze_fail_is_refused_over_a_journal(tmp_path, mode, check_mode, journal, phase):
    """Codex's input: a fail of a pre-freeze phase un-completes it, rewinding across the freeze."""
    stored = _first_journal() if journal == "valid" else None
    path = _write_phase_checkpoint(tmp_path, data={"migration_backups": stored})
    before = _dir_snapshot(tmp_path)
    result = _fail_action(path, phase, check_mode=check_mode).run(
        task_vars=_task_vars_with_operation_identity(mode=mode)
    )
    assert result["failed"] is True
    assert "status: fail" in result["msg"]
    assert _dir_snapshot(tmp_path) == before


@pytest.mark.parametrize("journal", ["valid", "invalid"])
@pytest.mark.parametrize("phase", ["activation", "post_activation", "finalization"])
def test_a_post_freeze_fail_is_recorded_and_keeps_the_journal(tmp_path, journal, phase):
    stored = _first_journal() if journal == "valid" else {"schema_version": 9}
    path = _write_phase_checkpoint(
        tmp_path,
        phase=phase,
        completed=("preflight", "primary_prep", "activation", "post_activation", "finalization"),
        data={"migration_backups": stored},
    )
    result = _fail_action(path, phase).run(task_vars=_task_vars_with_operation_identity())
    assert result.get("failed") is not True
    after = _stored(path)
    assert after["phase_status"] == "fail"
    assert phase not in after["completed_phases"]
    assert after["errors"][-1] == {"phase": phase, "error": "boom"}
    assert after["operational_data"]["migration_backups"] == stored


@pytest.mark.parametrize("phase", ["preflight", "primary_prep"])
def test_a_journal_free_pre_freeze_fail_is_unchanged(tmp_path, phase):
    path = _write_phase_checkpoint(tmp_path, data={"argocd_run_id": "run-1"})
    result = _fail_action(path, phase).run(task_vars=_task_vars_with_operation_identity())
    assert result["changed"] is True
    after = _stored(path)
    assert after["phase"] == phase
    assert after["phase_status"] == "fail"
    assert after["completed_phases"] == [p for p in ("preflight", "primary_prep") if p != phase]
    assert after["errors"][-1] == {"phase": phase, "error": "boom"}
    assert after["operational_data"] == {"argocd_run_id": "run-1"}


# --- status: update never resets, so a reset option changes nothing about it -----------------


@pytest.mark.parametrize("config", [{}, {"reset_from": "primary_prep"}, {"reset_from": "activation"}, {"reset": True}])
@pytest.mark.parametrize("mode, check_mode", [("execute", False), ("dry_run", False), ("execute", True)])
def test_update_uses_the_recorded_identity_whatever_the_reset_options(tmp_path, config, mode, check_mode):
    """#681 round 10: the task variables below name other hubs, as a fresh invocation may. The
    role entry compared the live hubs before this; an update only reads the recorded binding."""
    path = _write_phase_checkpoint(tmp_path)
    stored = _stored(path)
    stored["operation_identity"]["secondary_cluster_uid"] = "uid-elsewhere"
    path.write_text(json.dumps(stored))
    before = _dir_snapshot(tmp_path)
    action = _update_action(path)
    action._task.args["checkpoint"].update(config)
    action._play_context.check_mode = check_mode
    result = action.run(task_vars=_task_vars_with_operation_identity(mode=mode, collection_version=_COLLECTION_VERSION))
    assert result.get("failed") is not True, result
    if mode == "execute" and not check_mode:
        assert _stored(path)["operational_data"]["migration_backups"] == _first_journal()
        assert json.dumps(_stored(path)["operation_identity"]) == json.dumps(stored["operation_identity"])
    else:
        assert _dir_snapshot(tmp_path) == before


def test_update_with_reset_options_still_writes_for_the_same_operation(tmp_path):
    path = _write_phase_checkpoint(tmp_path)
    action = _update_action(path)
    action._task.args["checkpoint"]["reset_from"] = "activation"
    result = action.run(task_vars=_task_vars_with_operation_identity(collection_version=_COLLECTION_VERSION))
    assert result.get("failed") is not True
    assert _stored(path)["operational_data"]["migration_backups"] == _first_journal()


@pytest.mark.parametrize("mode, check_mode", [("execute", False), ("dry_run", False), ("execute", True)])
def test_update_refuses_operational_data_beyond_the_journal(tmp_path, mode, check_mode):
    path = _write_phase_checkpoint(tmp_path)
    before = _dir_snapshot(tmp_path)
    action = _update_action(path, operational_data={"migration_backups": _first_journal(), "argocd_run_id": "run-2"})
    action._play_context.check_mode = check_mode
    result = action.run(task_vars=_task_vars_with_operation_identity(mode=mode))
    assert result["failed"] is True
    assert "only migration_backups" in result["msg"]
    assert _dir_snapshot(tmp_path) == before


@pytest.mark.parametrize("false_reset", ["false", "False", "no", "0"])
def test_stringified_false_reset_does_not_reset_existing_checkpoint(tmp_path, false_reset):
    """#463: Stringified falsy reset values must not wipe an existing checkpoint on preflight enter."""
    path = _write_phase_checkpoint(tmp_path, phase="activation", completed=("preflight", "primary_prep"))
    before = _stored(path)
    action = _make_checkpoint_action(
        {
            "phase": "preflight",
            "checkpoint": {"enabled": True, "backend": "file", "path": str(path), "reset": false_reset},
            "status": "enter",
        }
    )

    result = action.run(task_vars=_task_vars_with_operation_identity())

    assert result.get("failed") is not True, result.get("msg")
    assert result["skipped_phase"] is True
    assert _stored(path) == before


@pytest.mark.parametrize("false_reset", ["false", "no", "0"])
def test_standalone_decommission_accepts_stringified_false_reset(standalone_args, false_reset):
    """#463: Standalone decommission refuses reset=true, not stringified false."""
    result, execute_module = _run_standalone(standalone_args(checkpoint_extra={"reset": false_reset}))

    assert result.get("failed") is not True, result.get("msg")
    execute_module.assert_called_once()


@pytest.mark.parametrize("disabled_flag", [False, "false", "no", "0"])
@pytest.mark.parametrize("status", ["enter", "pass", "fail", "reset"])
def test_direct_transition_honors_disabled_checkpoint_without_disk_io(tmp_path, disabled_flag, status):
    """#463: Direct checkpoint_phase calls with enabled=False/'false' must neither read nor write disk."""
    path = tmp_path / "nonexistent" / "checkpoint.json"
    action = _make_checkpoint_action(
        {
            "phase": "activation",
            "checkpoint": {"enabled": disabled_flag, "backend": "file", "path": str(path)},
            "status": status,
        }
    )
    with (
        patch.object(action, "_load_checkpoint", side_effect=AssertionError("must not load when disabled")),
        patch.object(action, "_save_checkpoint", side_effect=AssertionError("must not save when disabled")),
    ):
        result = action.run(task_vars=_task_vars_with_operation_identity())

    assert result.get("failed") is not True, result.get("msg")
    assert result["changed"] is False
    assert not path.parent.exists()


@pytest.mark.parametrize("disabled_flag", [False, "false", "no", "0"])
def test_journal_update_refuses_stringified_disabled_checkpoint(tmp_path, disabled_flag):
    """#463: status=update must refuse stringified disabled checkpoint values."""
    path = _write_phase_checkpoint(tmp_path)
    before = _dir_snapshot(tmp_path)
    result = _update_action(path, enabled=disabled_flag).run(task_vars=_task_vars_with_operation_identity())

    assert result["failed"] is True
    assert "checkpointing is disabled" in result["msg"]
    assert _dir_snapshot(tmp_path) == before


@pytest.mark.parametrize("disabled_flag", [False, "false", "0"])
def test_identity_barrier_and_teardown_data_treat_stringified_false_as_disabled(tmp_path, disabled_flag):
    """#463: _run_identity_barrier and _run_teardown_record_data must honor stringified false."""
    barrier_args = _identity_barrier_args(tmp_path, enabled=disabled_flag)
    barrier = _make_checkpoint_action(barrier_args)
    barrier_res = _run_barrier_with_live_uids(barrier, _task_vars_with_operation_identity())
    assert barrier_res.get("failed") is not True
    assert not (tmp_path / "checkpoint.json").exists()

    persisted_dir = tmp_path / "persisted"
    persisted_dir.mkdir()
    persisted_path, _checkpoint = _write_checkpoint_with_lifecycle(
        persisted_dir,
        operational_data={
            "decommission_teardown_records": {_MCO_KEY: {"expected_uid": "mco-uid-1", "phase": "delete_started"}}
        },
    )
    teardown_action = _make_checkpoint_action(
        {
            "checkpoint": {"enabled": disabled_flag, "backend": "file", "path": str(persisted_path)},
            "read_facts": True,
        }
    )
    teardown_res = teardown_action.run(task_vars=_task_vars_for_mode("execute"))
    assert teardown_res.get("failed") is not True
    assert teardown_res["changed"] is False
    assert teardown_res["checkpoint"] == {}
    assert teardown_res["facts"] == checkpoint_facts({})
    assert teardown_res["facts"]["teardown_records"] == {}


@pytest.mark.parametrize("flag", ["enabled", "reset"])
@pytest.mark.parametrize("bad_value", [None, "maybe", "invalid", 123, []])
def test_checkpoint_flags_reject_non_boolean_values(tmp_path, flag, bad_value):
    """#463: Invalid checkpoint boolean flags fail closed instead of coercing."""
    checkpoint = {"enabled": True, "backend": "file", "path": str(tmp_path / "checkpoint.json")}
    checkpoint[flag] = bad_value
    action = _make_checkpoint_action({"phase": "preflight", "status": "enter", "checkpoint": checkpoint})
    result = action.run(task_vars=_task_vars_with_operation_identity())

    assert result["failed"] is True
    assert f"Invalid checkpoint.{flag}" in result["msg"]


# #681 round 4: proof_hubs, the literal list of hubs a failure rescue writes to.


def _bound_checkpoint(tmp_path, args, uids):
    hubs = {role: {"context": args["hubs"][role]["context"]} for role in uids}
    stored_identity = build_operation_identity(
        hubs=hubs,
        operation=args["operation"],
        collection_version=_COLLECTION_VERSION,
        hub_identities={role: {"cluster_uid": uid} for role, uid in uids.items()},
    )
    (tmp_path / "checkpoint.json").write_text(
        json.dumps(
            {
                "schema_version": "2.0",
                "phase": "preflight",
                "completed_phases": ["preflight"],
                "operational_data": {},
                "operation_identity": stored_identity,
                "errors": [],
                "report_refs": [],
            }
        )
    )


def test_proof_hubs_refuses_a_hub_the_restore_only_identity_does_not_bind_before_any_read(tmp_path):
    """Switchover's rescue writes to both hubs; a restore-only identity records no primary."""
    args = _identity_barrier_args(tmp_path, restore_only=True)
    args["hubs"]["primary"] = {"context": "primary-hub", "kubeconfig": "./kubeconfigs/primary"}
    args["proof_hubs"] = ["primary", "secondary"]
    _bound_checkpoint(tmp_path, args, {"secondary": "LIVE-SECONDARY"})
    action = _make_checkpoint_action(args)
    action._execute_module = MagicMock(return_value=_namespace_result("LIVE-SECONDARY"))
    action._play_context.check_mode = True

    result = action.run(task_vars={})

    assert result["failed"] is True
    assert result["msg"] == (
        "The checkpoint records no primary hub identity, so the primary hub this failure rescue "
        "writes to cannot be proven. Refused."
    )
    action._execute_module.assert_not_called()


@pytest.mark.parametrize(
    "proof_hubs",
    [[], ["primary", "primary"], ["hub-d"], "secondary", {"secondary": True}],
    ids=["empty", "duplicate", "unknown-role", "string", "mapping"],
)
def test_proof_hubs_refuses_a_malformed_list_before_any_read(tmp_path, proof_hubs):
    args = _identity_barrier_args(tmp_path)
    args["proof_hubs"] = proof_hubs
    action = _make_checkpoint_action(args)
    action._execute_module = MagicMock()

    result = action.run(task_vars={})

    assert result == {
        "failed": True,
        "msg": "proof_hubs must be a non-empty list of distinct hub roles: primary, secondary.",
    }
    action._execute_module.assert_not_called()


_DATA_OPERATION = {"phase", "status"}  # the checkpoint data operations refuse a task that sets these


@pytest.mark.parametrize("check_mode", [False, True], ids=["live", "check"])
@pytest.mark.parametrize(
    "changes,removed",
    [
        pytest.param({"clear_argocd_repause": True}, _DATA_OPERATION, id="clear-argocd-repause"),
        pytest.param({"read_facts": True}, _DATA_OPERATION, id="read-facts"),
        pytest.param(
            {"teardown_record": {"key": _MCO_KEY, "expected_uid": "mco-uid-1", "phase": "delete_started"}},
            _DATA_OPERATION,
            id="teardown-record",
        ),
        pytest.param({"standalone_decommission_identity": True}, set(), id="standalone"),
        pytest.param({}, {"identity_barrier"}, id="barrier-absent"),
        pytest.param({"identity_barrier": False}, set(), id="barrier-false"),
        pytest.param({"identity_barrier": "true"}, set(), id="barrier-string"),
        pytest.param({"proof_hubs": None}, set(), id="null-list"),
        pytest.param({}, {"checkpoint"}, id="checkpoint-absent"),
        pytest.param({"checkpoint": "enabled"}, set(), id="checkpoint-not-a-mapping"),
    ],
)
def test_proof_hubs_is_refused_on_a_task_that_would_not_run_the_comparison(tmp_path, changes, removed, check_mode):
    """#681 round 8: the secondary has drifted, so any success here would be a false proof."""
    args = _identity_barrier_args(tmp_path)
    args["proof_hubs"] = ["primary", "secondary"]
    _bound_checkpoint(tmp_path, args, {"primary": "LIVE-PRIMARY", "secondary": "OTHER-CLUSTER"})
    checkpoint = tmp_path / "checkpoint.json"
    record = json.loads(checkpoint.read_text())
    record["operational_data"]["argocd_repause_required"] = {
        "failed_phase": "activation",
        "recorded_at": "2026-10-01T00:00:00+00:00",
    }
    checkpoint.write_text(json.dumps(record))
    before = (json.loads(checkpoint.read_text()), checkpoint.read_bytes(), checkpoint.stat().st_mtime_ns)
    args.update(changes)
    action = _make_checkpoint_action({name: value for name, value in args.items() if name not in removed})
    action._play_context.check_mode = check_mode

    result = _run_barrier_with_live_uids(action, _task_vars_for_mode("execute"))

    assert (json.loads(checkpoint.read_text()), checkpoint.read_bytes(), checkpoint.stat().st_mtime_ns) == before
    assert list(tmp_path.iterdir()) == [checkpoint]
    assert result == {
        "failed": True,
        "msg": (
            "proof_hubs must be a list of hub roles on a task with identity_barrier: true, "
            "a checkpoint mapping and no other checkpoint operation."
        ),
    }
    action._execute_module.assert_not_called()


def test_proof_hubs_refuses_an_enabled_checkpoint_that_records_no_identity_yet(tmp_path):
    args = _identity_barrier_args(tmp_path)
    args["proof_hubs"] = ["primary", "secondary"]
    action = _make_checkpoint_action(args)
    action._play_context.check_mode = True

    result = _run_barrier_with_live_uids(action, {**_task_vars_for_mode("execute"), "ansible_check_mode": False})

    assert result["failed"] is True
    assert "The checkpoint records no primary hub identity" in result["msg"]
    assert not (tmp_path / "checkpoint.json").exists()


@pytest.mark.parametrize("mode", ["execute", "dry_run", "validate"])
@pytest.mark.parametrize("stored", ["missing", "unbound", "bound", "corrupt"])
def test_proof_hubs_outside_check_mode_is_refused_before_the_transition(tmp_path, stored, mode):
    """Outside check mode the preflight enter can bind the live identity and save it, so the
    proof would then accept what it had just recorded."""
    args = _identity_barrier_args(tmp_path, mode=mode)
    args["proof_hubs"] = ["primary", "secondary"]
    checkpoint = tmp_path / "checkpoint.json"
    if stored in ("unbound", "bound"):
        _bound_checkpoint(tmp_path, args, {"primary": "LIVE-PRIMARY", "secondary": "LIVE-SECONDARY"})
    if stored == "unbound":
        record = json.loads(checkpoint.read_text())
        del record["operation_identity"]
        record["completed_phases"] = []
        checkpoint.write_text(json.dumps(record))
    if stored == "corrupt":
        checkpoint.write_text("{")
    before = {path.name: (path.read_bytes(), path.stat().st_mtime_ns) for path in tmp_path.iterdir()}
    action = _make_checkpoint_action(args)
    action._run_checkpoint_transition = MagicMock(wraps=action._run_checkpoint_transition)

    result = _run_barrier_with_live_uids(action, _task_vars_for_mode(mode))

    assert result == {
        "failed": True,
        "msg": "proof_hubs compares with the checkpoint read-only: set check_mode: true on the task.",
    }
    action._run_checkpoint_transition.assert_not_called()
    assert {path.name: (path.read_bytes(), path.stat().st_mtime_ns) for path in tmp_path.iterdir()} == before


def test_proof_hubs_accepts_both_hubs_the_checkpoint_records(tmp_path):
    args = _identity_barrier_args(tmp_path)
    args["proof_hubs"] = ["primary", "secondary"]
    _bound_checkpoint(tmp_path, args, {"primary": "LIVE-PRIMARY", "secondary": "LIVE-SECONDARY"})
    before = (tmp_path / "checkpoint.json").read_bytes()
    action = _make_checkpoint_action(args)
    action._play_context.check_mode = True

    result = _run_barrier_with_live_uids(action, {**_task_vars_for_mode("execute"), "ansible_check_mode": False})

    assert result.get("failed") is not True, result
    assert result["changed"] is False
    assert (tmp_path / "checkpoint.json").read_bytes() == before


def test_proof_hubs_still_compares_a_listed_hub_with_its_recorded_identity(tmp_path):
    args = _identity_barrier_args(tmp_path)
    args["proof_hubs"] = ["primary", "secondary"]
    _bound_checkpoint(tmp_path, args, {"primary": "LIVE-PRIMARY", "secondary": "LIVE-SECONDARY"})
    action = _make_checkpoint_action(args)
    action._play_context.check_mode = True

    result = _run_barrier_with_live_uids(
        action, {**_task_vars_for_mode("execute"), "ansible_check_mode": False}, primary_uid="CLUSTER-C"
    )

    assert result["failed"] is True
    assert "Checkpoint operation identity does not match the current execution." in result["msg"]


@pytest.mark.parametrize("mode", ["execute", "dry_run", "validate"])
@pytest.mark.parametrize("drift_role", [None, "primary", "secondary"], ids=["matching", "primary", "secondary"])
@pytest.mark.parametrize(
    "directives",
    [{"reset": True}, {"reset_from": "preflight"}, {"reset": True, "reset_from": "preflight"}],
    ids=["reset", "reset_from", "both"],
)
def test_proof_hubs_compares_the_recorded_identity_whatever_the_reset_directives(
    tmp_path, directives, drift_role, mode
):
    """#681 round 7: an explicit reset skips the comparison, so a proof must not honour one."""
    args = _identity_barrier_args(tmp_path, mode=mode)
    args["proof_hubs"] = ["primary", "secondary"]
    args["checkpoint"].update(directives)
    supplied = dict(args["checkpoint"])
    live = {"primary": "LIVE-PRIMARY", "secondary": "LIVE-SECONDARY"}
    _bound_checkpoint(tmp_path, args, {**live, drift_role: "OTHER-CLUSTER"} if drift_role else live)
    checkpoint = tmp_path / "checkpoint.json"
    before = (checkpoint.read_bytes(), checkpoint.stat().st_mtime_ns)
    action = _make_checkpoint_action(args)
    action._play_context.check_mode = True

    result = _run_barrier_with_live_uids(action, _task_vars_for_mode(mode))

    if drift_role:
        assert result.get("failed") is True, result
        assert "Checkpoint operation identity does not match the current execution." in result["msg"]
    else:
        assert result.get("failed") is not True, result
        assert result["changed"] is False
    assert (checkpoint.read_bytes(), checkpoint.stat().st_mtime_ns) == before
    assert list(tmp_path.iterdir()) == [checkpoint]
    assert args["checkpoint"] == supplied


def test_the_executing_preflight_barrier_without_proof_hubs_still_applies_a_full_reset(tmp_path):
    args = _identity_barrier_args(tmp_path)
    args["checkpoint"]["reset"] = True
    _bound_checkpoint(tmp_path, args, {"primary": "OTHER-CLUSTER", "secondary": "LIVE-SECONDARY"})

    result = _run_barrier_with_live_uids(_make_checkpoint_action(args), _task_vars_for_mode("execute"))

    assert result.get("failed") is not True, result
    saved = json.loads((tmp_path / "checkpoint.json").read_text())
    assert saved["operation_identity"]["primary_cluster_uid"] == "LIVE-PRIMARY"
    assert saved["completed_phases"] == []


def test_proof_hubs_compares_nothing_with_checkpointing_off(tmp_path):
    """No checkpoint, no recorded identity and no comparison, as without proof_hubs: success
    carries no checkpoint and proves no earlier binding. An executing run without checkpointing
    is refused before any mutation elsewhere."""
    args = _identity_barrier_args(tmp_path, enabled=False)
    args["proof_hubs"] = ["primary", "secondary"]
    action = _make_checkpoint_action(args)

    result = _run_barrier_with_live_uids(action, {})

    assert result.get("failed") is not True, result
    assert "checkpoint" not in result
    assert list(tmp_path.iterdir()) == []
    assert result["hub_identities"] == {
        "primary": {"cluster_uid": "LIVE-PRIMARY"},
        "secondary": {"cluster_uid": "LIVE-SECONDARY"},
    }


# #681 round 9: a proof compares the identity; it does not ask to run preflight, or any phase, again.


def _journal_without_a_preflight_marker(tmp_path, args, uids, **record_update) -> pathlib.Path:
    """What an identity_barrier entry followed by the activation role records: a bound identity and
    a migration journal, and no completed preflight."""
    _bound_checkpoint(tmp_path, args, uids)
    path = tmp_path / "checkpoint.json"
    record = json.loads(path.read_text())
    record.update(phase="activation", phase_status="pass", completed_phases=["activation"])
    record["operational_data"]["migration_backups"] = _first_journal()
    record.update(record_update)
    path.write_text(json.dumps(record))
    return path


_BOUND_UIDS = {"primary": "LIVE-PRIMARY", "secondary": "LIVE-SECONDARY"}


@pytest.mark.parametrize("mode", ["execute", "dry_run", "validate"])
@pytest.mark.parametrize("completed", [[], ["activation"]], ids=["activation-failed", "activation-completed"])
@pytest.mark.parametrize("phase", ["activation", "post_activation", "finalization"])
def test_an_identity_proof_passes_over_a_journal_without_a_preflight_marker(tmp_path, phase, completed, mode):
    args = {**_identity_barrier_args(tmp_path, mode=mode), "phase": phase}
    path = _journal_without_a_preflight_marker(tmp_path, args, _BOUND_UIDS, completed_phases=completed)
    before = (path.read_bytes(), path.stat().st_mtime_ns)
    action = _make_checkpoint_action(args)
    action._play_context.check_mode = True

    result = _run_barrier_with_live_uids(action, _task_vars_for_mode(mode))

    assert result.get("failed") is not True, result
    assert result["changed"] is False
    assert result["hub_identities"]["secondary"] == {"cluster_uid": "LIVE-SECONDARY"}
    assert (path.read_bytes(), path.stat().st_mtime_ns) == before
    assert list(tmp_path.iterdir()) == [path]


@pytest.mark.parametrize("mode", ["execute", "dry_run", "validate"])
@pytest.mark.parametrize("journal", [True, False], ids=["journal", "no-journal"])
@pytest.mark.parametrize(
    "directives", [{}, {"reset": True}, {"reset_from": "activation"}], ids=["plain", "reset", "rewind"]
)
@pytest.mark.parametrize("fault", ["primary", "secondary", "unreadable", "operation"])
def test_an_identity_proof_for_a_later_phase_loses_nothing_of_the_comparison(
    tmp_path, fault, directives, journal, mode
):
    """The directives reach the plugin itself here: a literal phase must not let one skip the comparison."""
    args = {**_identity_barrier_args(tmp_path, mode=mode), "phase": "activation"}
    recorded = {**_BOUND_UIDS, fault: "OTHER-CLUSTER"} if fault in _BOUND_UIDS else _BOUND_UIDS
    if journal:
        path = _journal_without_a_preflight_marker(tmp_path, args, recorded)
    else:
        _bound_checkpoint(tmp_path, args, recorded)
        path = tmp_path / "checkpoint.json"
    args["checkpoint"].update(directives)
    if fault == "operation":
        args["operation"]["old_hub_action"] = "none"
    before = (path.read_bytes(), path.stat().st_mtime_ns)
    action = _make_checkpoint_action(args)
    action._play_context.check_mode = True

    uids = {"secondary_uid": None} if fault == "unreadable" else {}
    result = _run_barrier_with_live_uids(action, _task_vars_for_mode(mode), **uids)

    assert result.get("failed") is True, result
    expected = (
        "Unable to verify the secondary hub physical identity"
        if fault == "unreadable"
        else "Checkpoint operation identity does not match the current execution."
    )
    assert expected in result["msg"]
    assert (path.read_bytes(), path.stat().st_mtime_ns) == before


@pytest.mark.parametrize("check_mode", [False, True], ids=["live", "check"])
def test_the_preflight_barrier_still_refuses_to_run_preflight_over_a_journal(tmp_path, check_mode):
    args = _identity_barrier_args(tmp_path)
    path = _journal_without_a_preflight_marker(tmp_path, args, _BOUND_UIDS)
    before = (path.read_bytes(), path.stat().st_mtime_ns)
    action = _make_checkpoint_action(args)
    action._play_context.check_mode = check_mode

    result = _run_barrier_with_live_uids(action, _task_vars_for_mode("execute"))

    assert result.get("failed") is True, result
    assert "Refusing to run phase 'preflight' again" in result["msg"]
    assert (path.read_bytes(), path.stat().st_mtime_ns) == before


@pytest.mark.parametrize("mode", ["execute", "dry_run", "validate"])
@pytest.mark.parametrize("drifted", [True, False], ids=["drifted", "matching"])
@pytest.mark.parametrize(
    "schema", ["3.0", "1.0", 2.0, None, "absent"], ids=["unknown", "legacy", "number", "null", "absent"]
)
def test_a_proof_refuses_a_checkpoint_schema_it_cannot_compare(tmp_path, schema, drifted, mode):
    """The comparison is skipped for any schema_version other than "2.0", so success would prove nothing."""
    args = {**_identity_barrier_args(tmp_path, mode=mode), "phase": "activation"}
    args["proof_hubs"] = ["primary", "secondary"]
    _bound_checkpoint(tmp_path, args, {**_BOUND_UIDS, "secondary": "OTHER-CLUSTER"} if drifted else _BOUND_UIDS)
    path = tmp_path / "checkpoint.json"
    record = {**json.loads(path.read_text()), "schema_version": schema, "completed_phases": []}
    if schema == "absent":
        del record["schema_version"]
    path.write_text(json.dumps(record))
    before = (path.read_bytes(), path.stat().st_mtime_ns)

    def prove(arguments):
        action = _make_checkpoint_action(arguments)
        action._play_context.check_mode = True
        return _run_barrier_with_live_uids(action, _task_vars_for_mode(mode))

    result = prove(args)
    assert result == {
        "failed": True,
        "msg": (f"{_UNCOMPARED_SCHEMA} Refused. To start a new execution, run preflight with checkpoint.reset: true."),
    }
    # The role entries and the completed assessment name no proof_hubs and are refused alike.
    del args["proof_hubs"]
    for args["phase"] in ("activation", "finalization"):
        assert _UNCOMPARED_SCHEMA in prove(args)["msg"]
    assert (path.read_bytes(), path.stat().st_mtime_ns) == before


# #681 round 10: only the barrier binds. Every other transition keeps the recorded identity,
# whatever the reset directives and the task variables say.

_DIRECTIVES: dict[str, dict[str, Any]] = {
    "plain": {},
    "reset": {"reset": True},
    "rewind": {"reset_from": "activation"},
    "both": {"reset": True, "reset_from": "activation"},
}
_OTHER_HUBS = {
    **_task_vars_with_operation_identity(),
    "acm_switchover_hubs": {
        role: {"context": "supplied", "cluster_uid": "SUPPLIED-HUB"} for role in ("primary", "secondary")
    },
    "acm_switchover_hub_identities": {role: {"cluster_uid": "SUPPLIED-FACT"} for role in ("primary", "secondary")},
}
_SAVING_MODES = pytest.mark.parametrize("mode", ["execute", _templated("execute")], ids=["literal", "templated"])


@pytest.mark.parametrize("task_vars", [_task_vars_for_mode("execute"), _OTHER_HUBS], ids=["fresh", "supplied"])
@pytest.mark.parametrize("directive", _DIRECTIVES)
@pytest.mark.parametrize("status", ["enter", "pass", "fail", "reset"])
@pytest.mark.parametrize("phase", ["activation", "post_activation", "finalization"])
def test_a_later_transition_never_changes_the_recorded_identity(tmp_path, phase, status, directive, task_vars):
    path = _write_phase_checkpoint(
        tmp_path,
        completed=("activation", "post_activation"),
        data={"migration_backups": _first_journal()},
    )
    recorded = json.dumps(_stored(path)["operation_identity"])

    result = _enter_action(path, phase=phase, status=status, **_DIRECTIVES[directive]).run(task_vars=task_vars)

    assert result.get("failed") is not True, result
    assert json.dumps(_stored(path)["operation_identity"]) == recorded
    assert json.dumps(result["checkpoint"]["operation_identity"]) == recorded
    if status in ("enter", "reset") and "reset_from" in _DIRECTIVES[directive]:
        assert _stored(path)["completed_phases"] == []


def test_the_rescue_rewind_to_primary_prep_keeps_the_recorded_identity(tmp_path):
    """switchover.yml's "Reset primary prep checkpoint after Argo CD resume on failure"."""
    path = _write_phase_checkpoint(tmp_path, completed=("preflight", "primary_prep", "activation"))
    recorded = json.dumps(_stored(path)["operation_identity"])

    result = _enter_action(path, phase="primary_prep", status="reset", reset_from="primary_prep").run(
        task_vars=_OTHER_HUBS
    )

    assert result.get("failed") is not True, result
    assert _stored(path)["completed_phases"] == ["preflight"]
    assert json.dumps(_stored(path)["operation_identity"]) == recorded


@pytest.mark.parametrize("directive", _DIRECTIVES)
@pytest.mark.parametrize("status", ["enter", "pass", "fail", "reset"])
@pytest.mark.parametrize("journal", [True, False], ids=["journal", "journal-free"])
@pytest.mark.parametrize("completed", [(), ("activation",)], ids=["nothing-completed", "completed"])
@pytest.mark.parametrize("identity", [None, "emptied"])
@_SAVING_MODES
def test_a_later_transition_never_binds_an_unbound_record(
    tmp_path, mode, identity, completed, journal, status, directive
):
    """ "emptied" is what a rewind at a later phase left behind before #681 round 10."""
    path = _write_phase_checkpoint(
        tmp_path,
        phase="finalization",
        completed=completed,
        data={"migration_backups": _first_journal()} if journal else {},
    )
    record = _stored(path)
    if identity == "emptied":
        record["operation_identity"].update(primary_cluster_uid="", secondary_cluster_uid="")
    else:
        record["operation_identity"] = None
    path.write_text(json.dumps(record))
    before = _dir_snapshot(tmp_path)

    result = _enter_action(path, phase="finalization", status=status, **_DIRECTIVES[directive]).run(
        task_vars={**_OTHER_HUBS, **_task_vars_for_mode(mode)}
    )

    assert result.get("failed") is True, result
    assert _dir_snapshot(tmp_path) == before
    if journal:
        # The barrier refuses to run over the journal and a rewind keeps the record unbound.
        assert "run preflight with checkpoint.reset: true, which discards" in result["msg"]
        assert "reset_from" not in result["msg"] and "barrier first" not in result["msg"]


@pytest.mark.parametrize("directive", _DIRECTIVES)
@pytest.mark.parametrize("phase", ["preflight", "activation"])
@_SAVING_MODES
def test_no_transition_but_the_barrier_creates_a_checkpoint(tmp_path, mode, phase, directive):
    path = tmp_path / "checkpoint.json"

    result = _enter_action(path, phase=phase, **_DIRECTIVES[directive]).run(
        task_vars={**_OTHER_HUBS, **_task_vars_for_mode(mode)}
    )

    assert result["failed"] is True
    assert result["msg"] == (
        "Checkpoint has no established operation identity; run the preflight identity barrier first."
    )
    assert _dir_snapshot(tmp_path) == {}


def test_a_full_reset_outside_the_barrier_replaces_nothing(tmp_path):
    path = _write_phase_checkpoint(tmp_path, data={"migration_backups": _first_journal()})
    before = _dir_snapshot(tmp_path)

    result = _enter_action(path, phase="preflight", reset=True).run(task_vars=_OTHER_HUBS)

    assert result["failed"] is True
    assert "run the preflight identity barrier first" in result["msg"]
    assert _dir_snapshot(tmp_path) == before


@pytest.mark.parametrize("journal", [True, False], ids=["journal", "journal-free"])
def test_the_executing_barrier_still_rebinds_under_a_full_reset(tmp_path, journal):
    """A rewind does not: test_checkpoint_barrier_binding.py (#646)."""
    args = _identity_barrier_args(tmp_path)
    args["checkpoint"]["reset"] = True
    _bound_checkpoint(tmp_path, args, {"primary": "OLD-PRIMARY", "secondary": "OLD-SECONDARY"})
    path = tmp_path / "checkpoint.json"
    record = _stored(path)
    record["completed_phases"] = ["preflight", "activation"]
    if journal:
        record["operational_data"]["migration_backups"] = _first_journal()
    path.write_text(json.dumps(record))

    result = _run_barrier_with_live_uids(_make_checkpoint_action(args), _OTHER_HUBS)

    assert result.get("failed") is not True, result
    identity = _stored(path)["operation_identity"]
    assert (identity["primary_cluster_uid"], identity["secondary_cluster_uid"]) == ("LIVE-PRIMARY", "LIVE-SECONDARY")


@pytest.mark.parametrize("journal", [True, False], ids=["journal", "journal-free"])
def test_a_mismatch_names_only_steps_that_work_at_a_role_entry(tmp_path, journal):
    """The entry proof ignores both directives, so advising one there would send the operator in a circle."""
    args = {**_identity_barrier_args(tmp_path), "phase": "activation"}
    path = _journal_without_a_preflight_marker(tmp_path, args, {**_BOUND_UIDS, "secondary": "OTHER-CLUSTER"})
    if not journal:
        record = _stored(path)
        del record["operational_data"]["migration_backups"]
        path.write_text(json.dumps(record))
    action = _make_checkpoint_action(args)
    action._play_context.check_mode = True

    result = _run_barrier_with_live_uids(action, _task_vars_for_mode("execute"))

    advice = "Run again with the hubs and the operation the checkpoint records. To start a new execution, run preflight"
    assert result["msg"] == (
        "Checkpoint operation identity does not match the current execution. "
        f"{advice} with checkpoint.reset: true{', which discards the recorded migration journal' if journal else ''}."
    )


@pytest.mark.parametrize("schema", ["1.0", "3.0"])
@pytest.mark.parametrize("completed", [(), ("activation",)], ids=["nothing-completed", "completed"])
@pytest.mark.parametrize("directive", ["reset", "rewind"])
def test_a_directive_does_not_bind_a_record_of_another_schema(tmp_path, directive, completed, schema):
    """Rebuilding one here recorded an identity without cluster UIDs, which the phase's own
    later transitions refuse: after its hub work. A full reset at the barrier still replaces it."""
    path = _write_phase_checkpoint(tmp_path, completed=completed, data={})
    path.write_text(json.dumps({**_stored(path), "schema_version": schema, "operation_identity": None}))
    before = _dir_snapshot(tmp_path)

    result = _enter_action(path, **_DIRECTIVES[directive]).run(task_vars=_OTHER_HUBS)

    assert result["failed"] is True
    assert "run the preflight identity barrier first" in result["msg"]
    assert _dir_snapshot(tmp_path) == before


_UNCOMPARED_SCHEMA = (
    'The checkpoint schema_version is not "2.0", so the hub identity it records cannot be compared with the live hubs.'
)


def _bound_record_of_another_schema(tmp_path, schema):
    args = _identity_barrier_args(tmp_path)
    _bound_checkpoint(tmp_path, args, _BOUND_UIDS)
    path = tmp_path / "checkpoint.json"
    path.write_text(
        json.dumps({**_stored(path), "schema_version": schema, "completed_phases": ["preflight", "primary_prep"]})
    )
    return args, path


@pytest.mark.parametrize("schema", ["1.0", "3.0"])
@pytest.mark.parametrize("phase, status", [("activation", "enter"), ("primary_prep", "reset")])
@_SAVING_MODES
def test_only_a_full_reset_at_the_barrier_rewrites_a_record_of_another_schema(tmp_path, mode, phase, status, schema):
    """The identity here was never compared. As schema 2.0 every later proof would trust it."""
    args, path = _bound_record_of_another_schema(tmp_path, schema)
    before = _dir_snapshot(tmp_path)

    result = _enter_action(path, phase=phase, status=status, reset_from="primary_prep").run(
        task_vars=_task_vars_for_mode(mode)
    )

    assert result.get("failed") is True, result
    assert _UNCOMPARED_SCHEMA in result["msg"]
    assert "run preflight with checkpoint.reset: true" in result["msg"]
    assert _dir_snapshot(tmp_path) == before

    args["checkpoint"]["reset_from"] = "primary_prep"
    rewound = _run_barrier_with_live_uids(_make_checkpoint_action(args), _task_vars_for_mode("execute"))
    assert rewound.get("failed") is True and _UNCOMPARED_SCHEMA in rewound["msg"], rewound
    assert _dir_snapshot(tmp_path) == before

    args["checkpoint"].update(reset=True, reset_from="")
    rebound = _run_barrier_with_live_uids(_make_checkpoint_action(args), _task_vars_for_mode("execute"))
    assert rebound.get("failed") is not True, rebound
    assert _stored(path)["schema_version"] == "2.0" and _stored(path)["completed_phases"] == []


def test_a_full_reset_at_a_later_phase_does_not_rewrite_a_legacy_record(tmp_path):
    _args, path = _bound_record_of_another_schema(tmp_path, "1.0")
    before = _dir_snapshot(tmp_path)

    result = _enter_action(path, reset=True).run(task_vars=_task_vars_for_mode("execute"))

    assert result.get("failed") is True, result
    assert _UNCOMPARED_SCHEMA in result["msg"]
    assert _dir_snapshot(tmp_path) == before


@pytest.mark.parametrize("mode, check_mode", [("dry_run", False), ("validate", False), ("execute", True)])
def test_a_previewed_rewind_still_passes_over_another_schema(tmp_path, mode, check_mode):
    """In a playbook run the barrier refuses the record first (#646), in these modes too."""
    _args, path = _bound_record_of_another_schema(tmp_path, "3.0")
    before = _dir_snapshot(tmp_path)
    action = _enter_action(path, reset_from="primary_prep")
    action._play_context.check_mode = check_mode

    result = action.run(task_vars=_task_vars_for_mode(mode))

    assert result.get("failed") is not True, result
    assert _dir_snapshot(tmp_path) == before


@pytest.mark.parametrize("config", [{}, {"reset": True}], ids=["plain", "reset"])
@pytest.mark.parametrize(
    "mode, check_mode",
    [("execute", False), (_templated("execute"), False), ("dry_run", False), ("validate", False), ("execute", True)],
)
def test_an_empty_identity_never_authorizes_a_journal_update(tmp_path, mode, check_mode, config):
    path = _write_phase_checkpoint(tmp_path)
    path.write_text(json.dumps({**_stored(path), "operation_identity": {}}))
    before = _dir_snapshot(tmp_path)
    action = _update_action(path)
    action._task.args["checkpoint"].update(config)
    action._play_context.check_mode = check_mode

    result = action.run(task_vars=_task_vars_for_mode(mode))

    assert result.get("failed") is True, result
    assert _dir_snapshot(tmp_path) == before


@pytest.mark.parametrize("identity", [None, "emptied"])
def test_validate_with_a_full_reset_passes_preflight_over_an_unbound_record(tmp_path, identity):
    """Execution replaces this record at the barrier, so validate must not fail at preflight. The
    other previews refuse the option (#646)."""
    path = _write_phase_checkpoint(tmp_path)
    record = _stored(path)
    if identity == "emptied":
        record["operation_identity"].update(primary_cluster_uid="", secondary_cluster_uid="")
    else:
        record["operation_identity"] = None
    path.write_text(json.dumps(record))
    before = _dir_snapshot(tmp_path)
    args = _identity_barrier_args(tmp_path, mode="validate")
    args["checkpoint"]["reset"] = True
    barrier = _make_checkpoint_action(args)
    completion = _enter_action(path, phase="preflight", status="pass", reset=True)

    assert _run_barrier_with_live_uids(barrier, _task_vars_for_mode("validate")).get("failed") is not True
    assert completion.run(task_vars=_task_vars_for_mode("validate")).get("failed") is not True
    assert _dir_snapshot(tmp_path) == before


@pytest.mark.parametrize("journal", [True, False], ids=["journal", "journal-free"])
@pytest.mark.parametrize("phase", ["preflight", "activation"])
def test_a_record_with_emptied_uids_is_not_blamed_on_the_hubs(tmp_path, phase, journal):
    """The hubs are the right ones here: asking for the recorded hubs would be a circle."""
    args = {**_identity_barrier_args(tmp_path), "phase": phase}
    path = _journal_without_a_preflight_marker(tmp_path, args, {"primary": "", "secondary": ""})
    record = _stored(path)
    record["completed_phases"] = ["preflight", "activation"]
    if not journal:
        del record["operational_data"]["migration_backups"]
    path.write_text(json.dumps(record))
    action = _make_checkpoint_action(args)
    action._play_context.check_mode = phase != "preflight"

    result = _run_barrier_with_live_uids(action, _task_vars_for_mode("execute"))

    assert result["msg"] == (
        "Checkpoint operation identity does not match the current execution. It records no cluster UID for either hub, "
        "so no hub can match it. To start a new execution, run preflight with checkpoint.reset: true"
        f"{', which discards the recorded migration journal' if journal else ''}."
    )


@pytest.mark.parametrize("identity", ["damaged", ["damaged"], 5, {}], ids=["string", "list", "number", "empty"])
@pytest.mark.parametrize("phase", ["preflight", "activation"], ids=["executing-barrier", "role-proof"])
def test_a_damaged_identity_is_refused_with_a_message(tmp_path, phase, identity):
    args = {**_identity_barrier_args(tmp_path), "phase": phase}
    _bound_checkpoint(tmp_path, args, _BOUND_UIDS)
    path = tmp_path / "checkpoint.json"
    path.write_text(json.dumps({**_stored(path), "operation_identity": identity}))
    before = _dir_snapshot(tmp_path)
    action = _make_checkpoint_action(args)
    action._play_context.check_mode = phase != "preflight"

    result = _run_barrier_with_live_uids(action, _task_vars_for_mode("execute"))

    assert result["failed"] is True
    assert "It records no cluster UID for either hub, so no hub can match it." in result["msg"]
    assert _dir_snapshot(tmp_path) == before


# #718: every operation reads acm_switchover_execution.mode as the roles do, rendered.


def _mode_reader(tmp_path, operation) -> ActionModule:
    """One action per place that reads the mode, each with something to save in execute mode."""
    data: dict[str, Any] = {"migration_backups": _first_journal()}
    if operation == "repause":
        data["argocd_repause_required"] = {
            "failed_phase": "activation",
            "recorded_at": "2026-10-01T00:00:00+00:00",
        }
    path = _write_phase_checkpoint(tmp_path, data=data)
    if operation == "standalone":
        path.unlink()
    arguments: dict[str, dict[str, Any]] = {
        "transition": {"phase": "activation", "status": "pass"},
        "repause": {"clear_argocd_repause": True},
        "teardown": {"teardown_record": {"key": _MCO_KEY, "expected_uid": "mco-uid-1", "phase": "delete_started"}},
        "standalone": {"phase": "decommission", "status": "enter", "standalone_decommission_identity": True},
    }
    checkpoint = {"enabled": True, "backend": "file", "path": str(path)}
    action = _make_checkpoint_action({**arguments[operation], "checkpoint": checkpoint})
    if operation == "repause":
        action._task.args["replay"] = complete_replay(path)
        in_recovery_file(action)
    action._execute_module = MagicMock(return_value=_namespace_result("primary-uid"))
    return action


def _run_in_mode(tmp_path, operation, execution):
    """What the run returned, the checkpoint it left (timestamps dropped) and whether it wrote."""
    action = _mode_reader(tmp_path, operation)
    before = _dir_snapshot(tmp_path)
    result = action.run(
        task_vars={
            "acm_switchover_execution": execution,
            "acm_switchover_hubs": _STANDALONE_HUBS,
            "acm_switchover_decommission": {"confirmed": True},
        }
    )

    def timeless(value):
        times = ("created_at", "updated_at")
        return json.loads(json.dumps(value), object_hook=lambda o: {k: v for k, v in o.items() if k not in times})

    path = tmp_path / "checkpoint.json"
    wrote = _dir_snapshot(tmp_path) != before
    reads = action._execute_module.call_count
    return timeless(result), timeless(_stored(path)) if path.exists() else None, wrote, reads


_OPERATIONS = pytest.mark.parametrize("operation", ["transition", "repause", "teardown", "standalone"])


@pytest.mark.parametrize("shape", ["mode", "whole-execution"])
@pytest.mark.parametrize("mode", ["execute", "dry_run", "validate"])
@_OPERATIONS
def test_a_templated_mode_does_what_the_mode_it_renders_does(tmp_path, operation, mode, shape):
    literal = _run_in_mode(tmp_path, operation, {"mode": mode})
    execution = {"mode": _templated(mode)} if shape == "mode" else trust_as_template("{{ execution_%s }}" % mode)

    assert _run_in_mode(tmp_path, operation, execution) == literal
    result, _stored_record, wrote, _reads = literal
    assert result.get("failed") is not True, result
    assert wrote is (mode == "execute")


@pytest.mark.parametrize(
    "execution",
    [
        {"mode": trust_as_template("{{ nowhere_defined }}")},
        {"mode": trust_as_template("{{ rendered_dry_run | }}")},
        trust_as_template("{{ nowhere_defined }}"),
        "dry_run",
        ["dry_run"],
        "",
        [],
        0,
        False,
    ],
    ids=["undefined", "syntax-error", "whole-undefined", "string", "list", "empty", "empty-list", "zero", "false"],
)
@_OPERATIONS
def test_a_mode_that_cannot_be_read_fails_the_task(tmp_path, operation, execution):
    action = _mode_reader(tmp_path, operation)
    before = _dir_snapshot(tmp_path)

    with pytest.raises(AnsibleActionFail, match="acm_switchover_execution"):
        action.run(task_vars={"acm_switchover_execution": execution, "acm_switchover_hubs": _STANDALONE_HUBS})

    action._execute_module.assert_not_called()
    assert _dir_snapshot(tmp_path) == before


_UNKNOWN_MODES = ["Execute", "", ["dry_run"], None, True, *map(_templated, ("typo", "empty", "null", "list"))]


@pytest.mark.parametrize("mode", _UNKNOWN_MODES)
@_OPERATIONS
def test_an_unknown_mode_is_refused(tmp_path, operation, mode):
    """Neither a preview nor a run that can save, whatever the role checked before."""
    action = _mode_reader(tmp_path, operation)
    before = _dir_snapshot(tmp_path)

    with pytest.raises(AnsibleActionFail, match="must be execute, validate or dry_run, not '"):
        action.run(task_vars=_standalone_task_vars(mode=mode))

    action._execute_module.assert_not_called()
    assert _dir_snapshot(tmp_path) == before


def _supply(action, execution) -> dict:
    """Task variables with this execution setting, which the templar of a real task knows as well."""
    action._templar = _mode_templar(acm_switchover_execution=execution)
    return {"acm_switchover_execution": execution, "acm_switchover_hubs": _STANDALONE_HUBS}


_OMITTED_MODES = pytest.mark.parametrize(
    "execution", [{"mode": _OMITTED}, *_OMITTED_IN_WHOLE], ids=["mode", "alias", "combine"]
)
# The first text is ours. ansible-core 2.19 and later refuse by themselves to render an omitted mode.
_OMITTED_REFUSAL = "not an omitted value|resolved to an Omit"


@_OMITTED_MODES
@_OPERATIONS
def test_an_omitted_mode_is_refused(tmp_path, operation, execution):
    action = _mode_reader(tmp_path, operation)
    before = _dir_snapshot(tmp_path)

    with pytest.raises(AnsibleActionFail, match=_OMITTED_REFUSAL) as refused:
        action.run(task_vars=_supply(action, execution))

    assert "place_holder" not in str(refused.value)
    action._execute_module.assert_not_called()
    assert _dir_snapshot(tmp_path) == before


@_OMITTED_MODES
def test_the_identity_barrier_refuses_an_omitted_mode(tmp_path, execution):
    """Ansible drops it from the argument, which would leave the default, execute."""
    args = _identity_barrier_args(tmp_path)
    del args["execution"]["mode"]
    args["checkpoint"]["reset"] = True
    _bound_checkpoint(tmp_path, args, _BOUND_UIDS)
    before = _dir_snapshot(tmp_path)
    action = _make_checkpoint_action(args)
    action._execute_module = MagicMock(return_value=_namespace_result("uid"))

    with pytest.raises(AnsibleActionFail, match=_OMITTED_REFUSAL):
        action.run(task_vars=_supply(action, execution))

    action._execute_module.assert_not_called()
    assert _dir_snapshot(tmp_path) == before


@_OPERATIONS
def test_a_whole_mapping_template_without_a_mode_keeps_the_default(tmp_path, operation):
    literal = _run_in_mode(tmp_path, operation, {"report_dir": "./artifacts"})
    action = _mode_reader(tmp_path, operation)
    before = _dir_snapshot(tmp_path)

    result = action.run(task_vars=_supply(action, trust_as_template("{{ execution_without_mode }}")))

    assert result.get("failed") is not True and literal[0].get("failed") is not True
    assert literal[2] is False and _dir_snapshot(tmp_path) == before


def test_reading_facts_does_not_need_the_mode(tmp_path):
    """The playbooks read them before their input check, which reports a wrong mode."""
    path = _write_phase_checkpoint(tmp_path, data={"migration_backups": _first_journal()})
    before = _dir_snapshot(tmp_path)
    action = _make_checkpoint_action({"read_facts": True, "checkpoint": {"enabled": True, "path": str(path)}})

    result = action.run(task_vars=_task_vars_for_mode("exec"))

    assert result.get("failed") is not True and result["facts"]["migration_journal_present"] is True
    assert _dir_snapshot(tmp_path) == before


@pytest.mark.parametrize("check_mode", [False, True], ids=["barrier", "comparison"])
@pytest.mark.parametrize("mode", _UNKNOWN_MODES)
@pytest.mark.parametrize("read_from", ["argument", "task-variable"])
def test_the_identity_barrier_refuses_an_unknown_mode(tmp_path, mode, check_mode, read_from):
    args = _identity_barrier_args(tmp_path)
    if read_from == "argument":
        args["execution"] = {"mode": _mode_templar().template(mode)}
    else:
        del args["execution"]["mode"]
    args["checkpoint"]["reset"] = True
    _bound_checkpoint(tmp_path, args, _BOUND_UIDS)
    before = _dir_snapshot(tmp_path)
    action = _make_checkpoint_action(args)
    action._play_context.check_mode = check_mode
    action._execute_module = MagicMock(return_value=_namespace_result("uid"))

    with pytest.raises(AnsibleActionFail, match="must be execute, validate or dry_run"):
        action.run(task_vars=_task_vars_for_mode("execute" if read_from == "argument" else mode))

    action._execute_module.assert_not_called()
    assert _dir_snapshot(tmp_path) == before


# --- #517: reserved extra vars are refused before any argument check, dispatch or checkpoint access


@pytest.fixture
def reserved_extra_vars(monkeypatch):
    supplied = {"_acm_effective_operation": {"restore_only": True}, "acm_switchover_operation": {}}
    monkeypatch.setattr("ansible.utils.vars.load_extra_vars", lambda loader: supplied)


_PHASE_CALL: dict[str, Any] = {"phase": "finalization", "status": "enter"}
_IDENTITY_CALL: dict[str, Any] = {"identity_barrier": True, "phase": "preflight", "status": "enter"}
# One call per dispatch branch, then calls that an argument check or an early return would answer.
_ADMISSION_CALLS: dict[str, dict[str, Any]] = {
    **{status: {**_PHASE_CALL, "status": status} for status in ("enter", "pass", "fail", "reset", "update")},
    "read_facts": {"read_facts": True},
    "teardown_record": {"teardown_record": {"key": "k", "expected_uid": "u", "phase": "delete_started"}},
    "clear_argocd_repause": {"clear_argocd_repause": True},
    "identity_barrier": _IDENTITY_CALL,
    "proof_hubs": {**_IDENTITY_CALL, "phase": "activation", "proof_hubs": ["secondary"]},
    "standalone": {"phase": "decommission", "status": "enter", "standalone_decommission_identity": True},
    "propagate_refusal": {"propagate_refusal": {"code": REFUSAL_CONFIRMATION, "msg": "x"}},
    "primary_prep_proof": {"primary_prep_proof": "begin"},
    "argocd_proof": {"argocd_proof": "begin", "phase": "activation"},
    "disabled": {**_PHASE_CALL, "checkpoint": {"enabled": False}},
    "malformed-proof-hubs": {**_PHASE_CALL, "proof_hubs": None},
    "malformed-identity-barrier": {**_PHASE_CALL, "identity_barrier": "maybe"},
    "no-arguments": {},
}


@pytest.mark.parametrize("check_mode", [False, True])
@pytest.mark.parametrize("call_name", sorted(_ADMISSION_CALLS))
def test_every_checkpoint_call_refuses_reserved_extra_vars_first(tmp_path, reserved_extra_vars, call_name, check_mode):
    path, _record = _write_checkpoint_with_lifecycle(tmp_path)
    before = _dir_snapshot(tmp_path)
    action = _make_checkpoint_action(
        {"checkpoint": {"enabled": True, "backend": "file", "path": str(path)}, **_ADMISSION_CALLS[call_name]}
    )
    action._play_context.check_mode = check_mode
    action._execute_module = MagicMock()

    with pytest.raises(AnsibleActionFail, match="_acm_effective_operation") as excinfo:
        action.run(task_vars=_task_vars_with_operation_identity())

    assert excinfo.value.result[REFUSAL_RESULT_KEY] == REFUSAL_RESERVED_INPUT
    action._execute_module.assert_not_called()
    assert _dir_snapshot(tmp_path) == before


def test_a_k8s_auth_refusal_comes_before_admission(tmp_path, reserved_extra_vars, monkeypatch):
    monkeypatch.setenv("K8S_AUTH_HOST", "https://elsewhere.invalid")
    result = _make_checkpoint_action(dict(_PHASE_CALL)).run(task_vars=_task_vars_with_operation_identity())
    assert result["failed"] is True and "K8S_AUTH_HOST" in result["msg"]
    assert REFUSAL_RESULT_KEY not in result


def test_propagate_refusal_raises_the_rescued_refusal_again():
    action = _make_checkpoint_action(
        {"propagate_refusal": {"code": REFUSAL_CONFIRMATION, "msg": f"Not confirmed. [{REFUSAL_CONFIRMATION}]"}}
    )
    with pytest.raises(AnsibleActionFail) as excinfo:
        action.run(task_vars={})
    assert str(excinfo.value).count(REFUSAL_CONFIRMATION) == 1
    assert excinfo.value.result[REFUSAL_RESULT_KEY] == REFUSAL_CONFIRMATION


@pytest.mark.parametrize(
    "args",
    [
        {"propagate_refusal": None},
        {"propagate_refusal": {"code": "other", "msg": "x"}},
        {"propagate_refusal": {"code": REFUSAL_CONFIRMATION, "msg": "x"}, "phase": "preflight"},
    ],
)
def test_propagate_refusal_always_fails_whatever_it_is_given(args):
    result = _make_checkpoint_action(args).run(task_vars={})
    assert result["failed"] is True and "propagate_refusal takes only" in result["msg"]


# ---------------------------------------------------------------------------
# #517 case 2: the checkpoint writers repeat the confirmation rule.
#
# A standalone transition needs the public confirmation outside dry_run, before any
# state is read or written, even when start-at-task or tags select it directly. A
# teardown-record write from this collection's decommission role needs the same
# structural authorization as the delete of the record's kind.
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("status", ["enter", "pass", "fail", "reset"])
@pytest.mark.parametrize("mode,check_mode", [("execute", False), ("execute", True), ("validate", False)])
@pytest.mark.parametrize("confirmed", [None, False, "no"])
def test_an_unconfirmed_standalone_transition_refuses_before_any_read_or_write(
    tmp_path, standalone_args, status, mode, check_mode, confirmed
):
    path, _record = _write_checkpoint_with_lifecycle(tmp_path)
    before = path.read_bytes()
    args = standalone_args(status=status)
    args["checkpoint"]["path"] = str(path)
    action = _make_checkpoint_action(args)
    action._play_context.check_mode = check_mode
    action._execute_module = MagicMock(side_effect=AssertionError("no identity read after a refusal"))
    with pytest.raises(AnsibleActionFail) as excinfo:
        action.run(task_vars=_standalone_task_vars(mode=mode, confirmed=confirmed))
    assert excinfo.value.result[REFUSAL_RESULT_KEY] == REFUSAL_CONFIRMATION
    assert path.read_bytes() == before


def test_a_dry_run_standalone_transition_needs_no_confirmation(standalone_args):
    args = standalone_args()
    result, execute_module = _run_standalone(args, task_vars=_standalone_task_vars(mode="dry_run", confirmed=None))
    assert result.get("failed") is not True, result.get("msg")
    execute_module.assert_not_called()
    assert not pathlib.Path(args["checkpoint"]["path"]).exists()


def test_a_confirmed_standalone_enter_establishes_its_identity(standalone_args):
    args = standalone_args()
    result, execute_module = _run_standalone(args, task_vars=_standalone_task_vars(confirmed=True))
    assert result.get("failed") is not True, result.get("msg")
    execute_module.assert_called_once()
    saved = json.loads(pathlib.Path(args["checkpoint"]["path"]).read_text())
    assert saved["operation_identity"]["primary_cluster_uid"] == "primary-uid"


class _TeardownRole:
    _role_collection = "tomazb.acm_switchover"

    def __init__(self, name):
        self._name = name
        self._role_path = f"/collections/tomazb/acm_switchover/roles/{name}"

    def get_name(self, include_role_fqcn=True):
        return self._name


def _teardown_include(parent_role_name, tasks_from=None):
    from ansible.playbook.role_include import IncludeRole

    include = IncludeRole(role=_TeardownRole(parent_role_name) if parent_role_name else None)
    include._role_path = _TeardownRole("decommission")._role_path
    if tasks_from:
        include._from_files = {"tasks": tasks_from}
    return include


_MC_KEY = "cluster.open-cluster-management.io/v1/ManagedCluster//cluster-a"


def _in_role_teardown_write(tmp_path, key, *, include, operation=None, confirmed=None, role="decommission"):
    path, _record = _write_checkpoint_with_lifecycle(tmp_path)
    before = path.read_bytes()
    action = _make_checkpoint_action(
        {
            "checkpoint": {"enabled": True, "backend": "file", "path": str(path)},
            "teardown_record": {"key": key, "expected_uid": "uid-1", "phase": "delete_started"},
        }
    )
    action._task._role = _TeardownRole(role) if role else None
    action._task._parent = types.SimpleNamespace(_parent=include)
    action._execute_module = MagicMock(side_effect=AssertionError("a teardown record runs no module"))
    task_vars = _task_vars_with_operation_identity()
    if operation is not None:
        task_vars["acm_switchover_operation"] = {"old_hub_action": operation}
    if confirmed is not None:
        task_vars["acm_switchover_decommission"] = {"confirmed": confirmed}
    return path, before, action, task_vars


@pytest.mark.parametrize(
    "key,include,operation",
    [
        (_MC_KEY, None, "decommission"),
        (_MC_KEY, "local", "decommission"),
        (_MC_KEY, "finalization-secondary-mco", "secondary"),
        (_MCO_KEY, "finalization", "secondary"),
    ],
    ids=["direct-role", "play-level-include", "secondary-include-other-kind", "secondary-main-entry"],
)
def test_an_unauthorized_in_role_teardown_write_leaves_the_checkpoint_unchanged(tmp_path, key, include, operation):
    chain = {
        None: None,
        "local": _teardown_include(None),
        "finalization-secondary-mco": _teardown_include("finalization", "delete_observability.yml"),
        "finalization": _teardown_include("finalization"),
    }[include]
    path, before, action, task_vars = _in_role_teardown_write(
        tmp_path, key, include=chain, operation=operation, confirmed=False
    )
    with pytest.raises(AnsibleActionFail) as excinfo:
        action.run(task_vars=task_vars)
    assert excinfo.value.result[REFUSAL_RESULT_KEY] == REFUSAL_CONFIRMATION
    assert path.read_bytes() == before


@pytest.mark.parametrize(
    "key,include,operation,confirmed",
    [
        (_MC_KEY, "finalization", "decommission", False),
        (_MCO_KEY, "finalization-secondary-mco", "secondary", None),
        (_MC_KEY, None, None, True),
    ],
    ids=["integrated", "secondary-mco", "confirmed-direct-role"],
)
def test_an_authorized_in_role_teardown_write_is_recorded(tmp_path, key, include, operation, confirmed):
    chain = {
        None: None,
        "finalization": _teardown_include("finalization"),
        "finalization-secondary-mco": _teardown_include("finalization", "delete_observability"),
    }[include]
    path, _before, action, task_vars = _in_role_teardown_write(
        tmp_path, key, include=chain, operation=operation, confirmed=confirmed
    )
    result = action.run(task_vars=task_vars)
    assert result.get("failed") is not True, result.get("msg")
    assert result["changed"] is True
    saved = json.loads(path.read_text())
    assert saved["operational_data"]["decommission_teardown_records"][key]["phase"] == "delete_started"


def test_a_teardown_write_outside_the_decommission_role_keeps_its_behaviour(tmp_path):
    path, _before, action, task_vars = _in_role_teardown_write(tmp_path, _MC_KEY, include=None, role=None)
    result = action.run(task_vars=task_vars)
    assert result.get("failed") is not True, result.get("msg")
    assert json.loads(path.read_text())["operational_data"]["decommission_teardown_records"][_MC_KEY]


@pytest.mark.parametrize("mode", ["dry_run", "validate"])
def test_a_non_mutating_in_role_teardown_record_call_reads_without_confirmation(tmp_path, mode):
    path, before, action, task_vars = _in_role_teardown_write(tmp_path, _MC_KEY, include=None, confirmed=False)
    task_vars["acm_switchover_execution"]["mode"] = mode
    result = action.run(task_vars=task_vars)
    assert result.get("failed") is not True, result.get("msg")
    assert result["changed"] is False
    assert path.read_bytes() == before
