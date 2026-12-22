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
from unittest.mock import MagicMock

import pytest

from ansible_collections.tomazb.acm_switchover.tests.unit.plugins.action.test_checkpoint_phase_runtime import (
    _identity_barrier_args,
    _make_checkpoint_action,
    _namespace_result,
    _run_barrier_with_live_uids,
    _standalone_task_vars,
    _task_vars_for_mode,
)

SECRET = "sha256~action-refusal-token-must-not-print"
REFUSAL = "Refusing before any Kubernetes request"
CHECK_MODULE = "tomazb.acm_switchover.acm_k8s_auth_env_check"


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
    action._execute_module = _module_fake({"changed": False})

    result = action.run(task_vars=_task_vars_for_mode("execute"))

    assert result.get("failed") is not True, result
    # Each live read is preceded by the module-environment check (#669 round 3).
    assert [c.kwargs["module_name"] for c in action._execute_module.call_args_list] == [
        CHECK_MODULE,
        "kubernetes.core.k8s_info",
        CHECK_MODULE,
        "kubernetes.core.k8s_info",
    ]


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


# --- Round 3: the environment the nested read's module actually runs in. ---


def _module_fake(check_result, uids=("LIVE-PRIMARY", "LIVE-SECONDARY")):
    """``_execute_module`` by module name: the check module's result, then a namespace per read."""
    reads = iter(uids)

    def execute(module_name, module_args, task_vars, tmp=None):
        if module_name == CHECK_MODULE:
            return dict(check_result)
        return _namespace_result(next(reads))

    return MagicMock(side_effect=execute)


MODULE_REFUSAL = {
    "failed": True,
    "changed": False,
    "msg": REFUSAL + ": the environment sets K8S_AUTH_API_KEY, K8S_AUTH_HOST. Unset every K8S_AUTH_* variable.",
}
INTERPRETER_VARS = {"ansible_python_interpreter": "/opt/private/launcher"}


def _barrier_or_standalone(tmp_path, case):
    path = tmp_path / "checkpoint.json"
    if case == "standalone":
        args = {
            "phase": "decommission",
            "status": "enter",
            "standalone_decommission_identity": True,
            "checkpoint": {"enabled": True, "backend": "file", "path": str(path)},
        }
        return _make_checkpoint_action(args), {**_standalone_task_vars(), **INTERPRETER_VARS}, path
    args = _identity_barrier_args(tmp_path)
    if case == "rescue-proof":
        args = {**args, "proof_hubs": ["primary", "secondary"]}
    action = _make_checkpoint_action(args)
    # The shipped rescue proof runs with check_mode: true; the action requires it.
    action._play_context.check_mode = case == "rescue-proof"
    return action, {**_task_vars_for_mode("execute"), **INTERPRETER_VARS}, path


@pytest.mark.parametrize("case", ["barrier", "rescue-proof", "standalone"])
def test_a_module_environment_refusal_stops_the_live_read(tmp_path, clean_env, case):
    """An interpreter can add K8S_AUTH_* the controller lacks: the module's refusal stops the read."""
    action, task_vars, path = _barrier_or_standalone(tmp_path, case)
    action._execute_module = _module_fake(MODULE_REFUSAL)

    result = action.run(task_vars=task_vars)

    assert result == {"failed": True, "changed": False, "msg": MODULE_REFUSAL["msg"]}, result
    assert [c.kwargs["module_name"] for c in action._execute_module.call_args_list] == [CHECK_MODULE]
    assert not path.exists() and not (tmp_path / "checkpoint.json").exists()


@pytest.mark.parametrize("case", ["barrier", "standalone"])
def test_the_check_runs_with_exactly_the_task_vars_of_the_read(tmp_path, clean_env, case):
    action, task_vars, _ = _barrier_or_standalone(tmp_path, case)
    action._execute_module = _module_fake({"changed": False})

    action.run(task_vars=task_vars)

    calls = action._execute_module.call_args_list
    assert [c.kwargs["module_name"] for c in calls[:2]] == [CHECK_MODULE, "kubernetes.core.k8s_info"]
    assert calls[0].kwargs["task_vars"] == calls[1].kwargs["task_vars"]
    assert calls[0].kwargs["task_vars"]["ansible_python_interpreter"] == "/opt/private/launcher"


@pytest.mark.parametrize(
    "check_result",
    [{"failed": True, "msg": "module interpreter failure"}, "not a mapping"],
    ids=["other-failure", "malformed"],
)
@pytest.mark.parametrize("case", ["barrier", "standalone"])
def test_a_check_that_cannot_run_fails_closed_as_an_identity_failure(tmp_path, clean_env, case, check_result):
    action, task_vars, path = _barrier_or_standalone(tmp_path, case)
    action._execute_module = MagicMock(return_value=check_result)

    result = action.run(task_vars=task_vars)

    assert result.get("failed") is True and not result["msg"].startswith(REFUSAL), result
    assert "identity" in result["msg"], result
    assert [c.kwargs["module_name"] for c in action._execute_module.call_args_list] == [CHECK_MODULE]
    assert not path.exists()
