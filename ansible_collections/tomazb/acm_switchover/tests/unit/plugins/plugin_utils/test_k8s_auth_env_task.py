# SPDX-License-Identifier: MIT
"""#669: the controller-side check sees the controller environment and the environment keyword.

The keyword reaches a dispatched module through the task, inherited from the play, block or role
and templated; the action plugins resolve it as Ansible core does, keep only names, and never
show a value or a resolution error that could quote one.
"""

from __future__ import annotations

from unittest.mock import MagicMock

import pytest
from ansible.parsing.dataloader import DataLoader
from ansible.template import Templar

from ansible_collections.tomazb.acm_switchover.plugins.plugin_utils.k8s_auth_env import (
    UNRESOLVED_ENVIRONMENT_MESSAGE,
    k8s_auth_env_task_refusal,
)

try:
    from ansible.template import trust_as_template
except ImportError:  # ansible-core < 2.19 renders every string

    def trust_as_template(value):
        return value


SECRET = "sha256~keyword-token-must-not-print"
REFUSAL = "Refusing before any Kubernetes request: the environment sets "


def _action(environment, **variables):
    action = MagicMock()
    action._task.environment = environment
    action._templar = Templar(loader=DataLoader(), variables={"secret_token": SECRET, **variables})
    return action


def _refusal(environment, environ=None, **variables):
    return k8s_auth_env_task_refusal(_action(environment, **variables), environ or {})


@pytest.mark.parametrize(
    "environment",
    [
        [{"K8S_AUTH_API_KEY": SECRET}],
        {"K8S_AUTH_API_KEY": SECRET},
        [None, {}, {"PATH": "/usr/bin"}, {"K8S_AUTH_API_KEY": trust_as_template("{{ secret_token }}")}],
        [trust_as_template("{{ keyword_environment }}")],
    ],
    ids=["list", "mapping", "inherited-entries", "whole-variable-template"],
)
def test_a_keyword_name_is_refused_by_name_only(environment):
    result = _refusal(environment, keyword_environment={"K8S_AUTH_API_KEY": SECRET})

    assert result == {"failed": True, "changed": False, "msg": result["msg"]}
    assert result["msg"].startswith(REFUSAL + "K8S_AUTH_API_KEY. ")
    assert SECRET not in result["msg"]


def test_a_later_entry_cannot_hide_an_earlier_name_and_names_are_merged_and_sorted():
    environment = [{"K8S_AUTH_HOST": "https://other.example"}, {"PATH": "/usr/bin"}]

    result = _refusal(environment, {"K8S_AUTH_VERIFY_SSL": ""})

    assert result["msg"].startswith(REFUSAL + "K8S_AUTH_HOST, K8S_AUTH_VERIFY_SSL. ")


@pytest.mark.parametrize(
    "environment",
    [
        [{"K8S_AUTH_API_KEY": trust_as_template("{{ undefined_token }}")}],
        [trust_as_template("{{ undefined_environment }}")],
        [trust_as_template("{{ secret_token }}")],
        ["not-a-mapping"],
        [7],
    ],
    ids=["undefined-value", "undefined-entry", "string-entry", "literal-string", "integer"],
)
def test_an_unresolvable_keyword_refuses_with_a_fixed_message(environment):
    result = _refusal(environment)

    assert result == {"failed": True, "changed": False, "msg": UNRESOLVED_ENVIRONMENT_MESSAGE}
    assert SECRET not in str(result)


@pytest.mark.parametrize("environment", [None, [], [None, {}], [{"PATH": "/usr/bin", "k8s_auth_host": "x"}]])
def test_a_clean_environment_passes(environment):
    assert _refusal(environment) is None


def test_the_controller_environment_alone_is_refused():
    assert _refusal(None, {"K8S_AUTH_KUBECONFIG": "/elsewhere"})["msg"].startswith(REFUSAL + "K8S_AUTH_KUBECONFIG. ")


# --- the check action: refuses before any dispatch; dispatches only off the local connection ---


def _check_action(environment, transport):
    from ansible_collections.tomazb.acm_switchover.plugins.action.acm_k8s_auth_env_check import ActionModule

    task = MagicMock()
    task.async_val = 0
    task.args = {}
    task.environment = environment
    task._parent._get_parent_attribute.return_value = None  # the caller sets no ignore keyword (#742)
    connection = MagicMock()
    connection.transport = transport
    play_context = MagicMock()
    play_context.check_mode = False
    action = ActionModule(
        task=task,
        connection=connection,
        play_context=play_context,
        loader=DataLoader(),
        templar=Templar(loader=DataLoader(), variables={}),
        shared_loader_obj=MagicMock(),
    )
    action._execute_module = MagicMock(return_value={"changed": False, "k8s_auth_env_clean": True})
    return action


@pytest.fixture
def clean_env(monkeypatch):
    import os

    for name in [name for name in os.environ if name.startswith("K8S_AUTH_")]:
        monkeypatch.delenv(name)
    return monkeypatch


@pytest.mark.parametrize("transport", ["local", "ssh"])
def test_the_check_action_refuses_a_keyword_name_before_any_dispatch(clean_env, transport):
    action = _check_action([{"K8S_AUTH_API_KEY": SECRET}], transport)

    result = action.run(task_vars={})

    assert result["failed"] is True and result["msg"].startswith(REFUSAL + "K8S_AUTH_API_KEY. ")
    assert SECRET not in str(result)
    action._execute_module.assert_not_called()


def test_the_check_action_refuses_a_controller_name_before_any_dispatch(clean_env):
    clean_env.setenv("K8S_AUTH_HOST", "https://other.example")
    action = _check_action(None, "local")

    result = action.run(task_vars={})

    assert result["failed"] is True and "K8S_AUTH_HOST" in result["msg"]
    action._execute_module.assert_not_called()


@pytest.mark.parametrize("transport", ["local", "ssh"])
def test_a_clean_check_action_lets_the_module_check_the_environment_it_runs_in(clean_env, transport):
    """The module runs under the task's interpreter, which can add K8S_AUTH_* on any connection."""
    action = _check_action([{"PATH": "/usr/bin"}], transport)

    result = action.run(task_vars={"ansible_python_interpreter": "/opt/launcher"})

    assert result.get("failed") is not True and result["changed"] is False
    action._execute_module.assert_called_once_with(
        module_name="tomazb.acm_switchover.acm_k8s_auth_env_check",
        module_args={},
        task_vars={"ansible_python_interpreter": "/opt/launcher"},
    )


def test_the_check_action_returns_the_module_refusal(clean_env):
    action = _check_action(None, "local")
    refusal = {
        "failed": True,
        "changed": False,
        "msg": "Refusing before any Kubernetes request: the environment sets K8S_AUTH_HOST. Unset it.",
    }
    action._execute_module.return_value = refusal

    result = action.run(task_vars={})

    assert result["failed"] is True and result["msg"] == refusal["msg"]


# --- Round 4: only a positive clean result from the module counts. ---

INCOMPLETE = "Refusing before any Kubernetes request: the K8S_AUTH_* check"
INCOMPLETE_RESULTS = {
    "empty": {},
    "skipped": {"skipped": True, "changed": False},
    "rc": {"rc": 1, "msg": "check unavailable"},
    "failed-int": {"failed": 1, "msg": "check unavailable"},
    "failed-other": {"failed": True, "msg": "check unavailable"},
    "clean-and-skipped": {"k8s_auth_env_clean": True, "skipped": True},
    "clean-not-literal": {"k8s_auth_env_clean": "yes"},
    "not-a-mapping": "check unavailable",
}


@pytest.mark.parametrize("transport", ["local", "ssh"])
@pytest.mark.parametrize("returned", INCOMPLETE_RESULTS)
def test_a_check_result_without_a_positive_clean_flag_fails_closed(clean_env, returned, transport):
    action = _check_action(None, transport)
    action._execute_module.return_value = INCOMPLETE_RESULTS[returned]

    result = action.run(task_vars={})

    assert result.get("failed") is True, result
    assert result["msg"].startswith(INCOMPLETE), result
    assert "check unavailable" not in str(result)
