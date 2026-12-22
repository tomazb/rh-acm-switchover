# SPDX-License-Identifier: MIT
"""#669: the checkpoint action's live identity read refuses K8S_AUTH_* before it runs.

The identity barrier and the standalone decommission identity read the hub's kube-system
Namespace through ``kubernetes.core.k8s_info``, which takes its connection from
``K8S_AUTH_*`` in place of the routed kubeconfig. Behind ``--start-at-task`` no entry check has
run, so the action refuses on its own, before the read and before any checkpoint write, by
name only.
"""

from __future__ import annotations

import json
import os

import pytest

from ansible_collections.tomazb.acm_switchover.tests.unit.plugins.action.test_checkpoint_phase_runtime import (
    _identity_barrier_args,
    _make_checkpoint_action,
    _run_barrier_with_live_uids,
    _standalone_task_vars,
    _task_vars_for_mode,
)

SECRET = "sha256~action-refusal-token-must-not-print"
REFUSAL = "Refusing before any Kubernetes request"


@pytest.fixture
def clean_env(monkeypatch):
    for name in [name for name in os.environ if name.startswith("K8S_AUTH_")]:
        monkeypatch.delenv(name)
    return monkeypatch


def _assert_refused(result, action, names):
    assert result.get("failed") is True, result
    assert result["msg"].startswith(REFUSAL), result
    assert ", ".join(names) in result["msg"]
    assert SECRET not in json.dumps(result)
    action._execute_module.assert_not_called()


@pytest.mark.parametrize("check_mode", [False, True], ids=["run", "check"])
@pytest.mark.parametrize("restore_only", [False, True], ids=["two-hub", "restore-only"])
def test_the_identity_barrier_refuses_before_its_live_read(tmp_path, clean_env, restore_only, check_mode):
    clean_env.setenv("K8S_AUTH_HOST", "https://other-hub.example:6443")
    clean_env.setenv("K8S_AUTH_API_KEY", SECRET)
    action = _make_checkpoint_action(_identity_barrier_args(tmp_path, restore_only=restore_only))
    action._play_context.check_mode = check_mode

    result = _run_barrier_with_live_uids(action, _task_vars_for_mode("execute"))

    _assert_refused(result, action, ["K8S_AUTH_API_KEY", "K8S_AUTH_HOST"])
    assert not (tmp_path / "checkpoint.json").exists()


def test_the_rescue_identity_proof_refuses_before_its_live_read(tmp_path, clean_env):
    """The playbook rescues compare through ``proof_hubs``, which takes the same barrier read."""
    clean_env.setenv("K8S_AUTH_KUBECONFIG", "/elsewhere/kubeconfig")
    action = _make_checkpoint_action({**_identity_barrier_args(tmp_path), "proof_hubs": ["primary", "secondary"]})
    action._play_context.check_mode = True

    result = _run_barrier_with_live_uids(action, _task_vars_for_mode("execute"))

    _assert_refused(result, action, ["K8S_AUTH_KUBECONFIG"])
    assert not (tmp_path / "checkpoint.json").exists()


def test_the_identity_barrier_reads_without_k8s_auth_names(tmp_path, clean_env):
    """Control: the same barrier reads both hubs when no K8S_AUTH_* name is set."""
    action = _make_checkpoint_action(_identity_barrier_args(tmp_path))

    result = _run_barrier_with_live_uids(action, _task_vars_for_mode("execute"))

    assert result.get("failed") is not True, result
    assert action._execute_module.call_count == 2


def test_the_standalone_decommission_identity_refuses_before_its_live_read(tmp_path, clean_env):
    clean_env.setenv("K8S_AUTH_VERIFY_SSL", "false")
    path = tmp_path / "checkpoint.json"
    action = _make_checkpoint_action(
        {
            "phase": "decommission",
            "status": "enter",
            "standalone_decommission_identity": True,
            "checkpoint": {"enabled": True, "backend": "file", "path": str(path)},
        }
    )

    result = _run_barrier_with_live_uids(action, _standalone_task_vars())

    _assert_refused(result, action, ["K8S_AUTH_VERIFY_SSL"])
    assert not path.exists()


@pytest.mark.parametrize(
    "case",
    ["barrier", "rescue-proof", "standalone", "phase-transition"],
)
def test_a_keyword_environment_is_refused_before_any_read_or_write(tmp_path, clean_env, case):
    """The nested read runs with the task's environment keyword too, so the action checks it (#669)."""
    path = tmp_path / "checkpoint.json"
    args = {
        "barrier": _identity_barrier_args(tmp_path),
        "rescue-proof": {**_identity_barrier_args(tmp_path), "proof_hubs": ["primary", "secondary"]},
        "standalone": {
            "phase": "decommission",
            "status": "enter",
            "standalone_decommission_identity": True,
            "checkpoint": {"enabled": True, "backend": "file", "path": str(path)},
        },
        "phase-transition": {
            "phase": "activation",
            "status": "fail",
            "error": "phase failed",
            "checkpoint": {"enabled": True, "backend": "file", "path": str(path)},
        },
    }[case]
    action = _make_checkpoint_action(args)
    action._play_context.check_mode = case == "rescue-proof"
    action._task.environment = [
        {"PATH": "/usr/bin"},
        {"K8S_AUTH_HOST": "https://other.example", "K8S_AUTH_API_KEY": SECRET},
    ]
    task_vars = _standalone_task_vars() if case == "standalone" else _task_vars_for_mode("execute")

    result = _run_barrier_with_live_uids(action, task_vars)

    _assert_refused(result, action, ["K8S_AUTH_API_KEY", "K8S_AUTH_HOST"])
    assert not path.exists() and not (tmp_path / "checkpoint.json").exists()
