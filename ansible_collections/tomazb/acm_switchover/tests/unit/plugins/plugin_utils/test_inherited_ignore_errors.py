# SPDX-License-Identifier: MIT
"""#742: the ``ignore_errors`` value a role inherits from its caller, and when it refuses the run.

The value is read on real plays, so a change in how Ansible core stores or inherits the keyword
shows here. Everything that is not provably "errors are not ignored" refuses, with a fixed message.
"""

from __future__ import annotations

import sys
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from ansible.parsing.dataloader import DataLoader
from ansible.playbook.play import Play
from ansible.template import Templar

from ansible_collections.tomazb.acm_switchover.plugins.plugin_utils.inherited_ignore_errors import (
    IGNORED_MESSAGE,
    UNRESOLVED_MESSAGE,
    inherited_ignore_errors_refusal,
)

try:
    from ansible.template import trust_as_template
except ImportError:  # ansible-core < 2.19 renders every string

    def trust_as_template(value):
        return value


SECRET = "sha256~keyword-value-must-not-print"
NOT_SET = object()


def _refused(message: str) -> dict:
    return {"failed": True, "changed": False, "msg": message}


def _entry_task(play_value=NOT_SET, block_value=NOT_SET):
    """The entry check's task, with its own ``ignore_errors: false``, in a real play and block."""
    # The short name: a unit test process has no collection finder to resolve ansible.builtin.*.
    block = {"block": [{"name": "entry check", "debug": {}, "ignore_errors": False}]}
    play = {"name": "caller", "hosts": "localhost", "gather_facts": False, "tasks": [block]}
    if play_value is not NOT_SET:
        play["ignore_errors"] = play_value
    if block_value is not NOT_SET:
        block["ignore_errors"] = block_value
    loaded = Play.load(play, loader=DataLoader(), variable_manager=MagicMock())
    (task,) = loaded.tasks[0].block
    assert task.ignore_errors is False
    return task


def _action(task, **variables):
    templar = Templar(loader=DataLoader(), variables={"secret_token": SECRET, **variables})
    return SimpleNamespace(_task=task, _templar=templar)


@pytest.mark.parametrize(
    ("play_value", "block_value"),
    [
        (NOT_SET, NOT_SET),
        (None, NOT_SET),
        (False, NOT_SET),
        (True, False),
        (trust_as_template("{{ off }}"), NOT_SET),
        (trust_as_template("{{ no_text }}"), NOT_SET),
        (NOT_SET, trust_as_template("{{ not true }}")),
    ],
    ids=["not-set", "null", "false", "false-inside-true", "false-template", "no-template", "false-expression"],
)
def test_a_value_that_does_not_ignore_errors_passes(play_value, block_value):
    task = _entry_task(play_value, block_value)

    assert inherited_ignore_errors_refusal(_action(task, off=False, no_text="no")) is None


@pytest.mark.parametrize(
    ("play_value", "block_value"),
    [
        (True, NOT_SET),
        (NOT_SET, True),
        (False, True),
        (trust_as_template("{{ on }}"), NOT_SET),
        (trust_as_template("{{ yes_text }}"), NOT_SET),
    ],
    ids=["play", "block", "true-inside-false", "true-template", "yes-template"],
)
def test_a_value_that_ignores_errors_is_refused(play_value, block_value):
    task = _entry_task(play_value, block_value)

    assert inherited_ignore_errors_refusal(_action(task, on=True, yes_text="yes")) == _refused(IGNORED_MESSAGE)


@pytest.mark.parametrize(
    "value",
    ["{{ undefined_name }}", "{{ secret_token }}", "{{ [] }}", "{{ 1 +", "{{ secret_token | no_such_filter }}"],
    ids=["undefined", "not-a-boolean", "list", "syntax-error", "unknown-filter"],
)
def test_a_value_that_cannot_be_resolved_is_refused_without_quoting_it(value):
    # Set on the loaded block: core can reject a malformed keyword before any collection code runs.
    task = _entry_task()
    task._parent._ignore_errors = trust_as_template(value)

    result = inherited_ignore_errors_refusal(_action(task))

    assert result == _refused(UNRESOLVED_MESSAGE)
    assert SECRET not in str(result)


def _raising(*_args, **_kwargs):
    raise KeyError(SECRET)


@pytest.mark.parametrize(
    "task",
    [
        SimpleNamespace(),
        SimpleNamespace(_parent=None),
        SimpleNamespace(_parent=SimpleNamespace()),
        SimpleNamespace(_parent=SimpleNamespace(_get_parent_attribute=lambda: False)),
        SimpleNamespace(_parent=SimpleNamespace(_get_parent_attribute=_raising)),
        SimpleNamespace(_parent=SimpleNamespace(_get_parent_attribute=lambda _name: object())),
    ],
    ids=["no-parent-attribute", "no-parent", "no-method", "other-signature", "raises", "other-marker"],
)
def test_a_missing_or_changed_core_interface_is_refused(task):
    result = inherited_ignore_errors_refusal(_action(task))

    assert result == _refused(UNRESOLVED_MESSAGE)
    assert SECRET not in str(result)


def test_a_core_without_its_not_set_marker_is_refused(monkeypatch):
    task = _entry_task()
    monkeypatch.setitem(sys.modules, "ansible.utils.sentinel", None)

    assert inherited_ignore_errors_refusal(_action(task)) == _refused(UNRESOLVED_MESSAGE)


def test_the_messages_name_the_keyword_the_reason_and_the_remedy():
    for message in (IGNORED_MESSAGE, UNRESOLVED_MESSAGE):
        assert message.startswith("Refusing before any Kubernetes request: ")
        assert "ignore_errors" in message
    for text in ("play", "block", "import_role", "apply", "rescue", "safety refusals"):
        assert text in IGNORED_MESSAGE, text


# --- the check action ---


def _check_action(task):
    from ansible_collections.tomazb.acm_switchover.plugins.action.acm_k8s_auth_env_check import ActionModule

    play_context = MagicMock()
    play_context.check_mode = False
    action = ActionModule(
        task=task,
        connection=MagicMock(),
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


def test_the_check_action_refuses_before_it_dispatches_a_module(clean_env):
    action = _check_action(_entry_task(play_value=True))

    result = action.run(task_vars={})

    assert result["failed"] is True and result["changed"] is False and result["msg"] == IGNORED_MESSAGE
    assert "k8s_auth_env_clean" not in result
    action._execute_module.assert_not_called()


def test_the_check_action_names_k8s_auth_variables_first(clean_env):
    clean_env.setenv("K8S_AUTH_HOST", "https://other.example")
    action = _check_action(_entry_task(play_value=True))

    result = action.run(task_vars={})

    assert result["failed"] is True and "K8S_AUTH_HOST" in result["msg"]
    action._execute_module.assert_not_called()


def test_the_check_action_passes_an_ordinary_caller(clean_env):
    action = _check_action(_entry_task())

    result = action.run(task_vars={})

    assert result.get("failed") is not True and result["k8s_auth_env_clean"] is True
    action._execute_module.assert_called_once()
