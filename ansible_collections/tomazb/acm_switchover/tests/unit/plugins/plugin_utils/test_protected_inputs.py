# SPDX-License-Identifier: MIT
"""The reserved-name rule, its lookup, and the decommission confirmation rule (#517)."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from ansible.errors import AnsibleActionFail, AnsibleError
from ansible.parsing.dataloader import DataLoader
from ansible.playbook.role_include import IncludeRole
from ansible.template import Templar

from ansible_collections.tomazb.acm_switchover.plugins.action import acm_decommission_confirm, acm_uid_guarded_delete
from ansible_collections.tomazb.acm_switchover.plugins.lookup.admit_internal_inputs import LookupModule
from ansible_collections.tomazb.acm_switchover.plugins.plugin_utils import protected_inputs
from ansible_collections.tomazb.acm_switchover.plugins.plugin_utils.protected_inputs import (
    COLLECTION_NAME,
    REFUSAL_CONFIRMATION,
    REFUSAL_RESERVED_INPUT,
    REFUSAL_RESULT_KEY,
    ProtectedInputRefusal,
    admission_refusal,
    confirmation_refusal,
    decommission_authorization,
    is_reserved_name,
    rescued_refusal,
)

try:
    from ansible.template import trust_as_template
except ImportError:  # ansible-core < 2.19 renders every string

    def trust_as_template(value):
        return value


SECRET_VALUE = "acm517-secret-value-SV91"


@pytest.fixture
def extra_vars(monkeypatch):
    """Make the engine's extra-vars parser return the given value, or raise it."""

    def _set(parsed):
        def _load(loader):
            if isinstance(parsed, BaseException):
                raise parsed
            return parsed

        monkeypatch.setattr("ansible.utils.vars.load_extra_vars", _load)

    return _set


# --- Reserved names -----------------------------------------------------------------------


@pytest.mark.parametrize(
    "name",
    [
        "_acm_effective_operation",
        "_acm_",
        "_argocd_discover_hub",
        "_checkpoint_enter",
        "_backup_patch_results",
        "acm_switchover_argocd_mock_apps",
        "acm_switchover_standalone_decommission",
        "ansible_failed_result",
    ],
)
def test_the_prefixes_and_the_listed_names_are_reserved(name):
    assert is_reserved_name(name)


@pytest.mark.parametrize(
    "name",
    [
        "acm_switchover_operation",
        "acm_switchover_execution",
        "acm_switchover_hubs",
        "acm_switchover_features",
        "acm_switchover_decommission",
        "acm_switchover_argocd",
        "acm_switchover_test_overrides",
        "acm_switchover_primary_has_observability",
        "acm_primary_prep_mch_info",
        "acm_primary_prep_backup_schedules_info",
        "_acm",
        "_ACM_x",
        "x_acm_y",
        1,
        None,
    ],
)
def test_public_inputs_and_preview_fixtures_are_not_reserved(name):
    assert not is_reserved_name(name)


def test_the_refusal_names_every_reserved_key_and_no_value(extra_vars):
    extra_vars(
        {
            "_checkpoint_enter": None,
            "_acm_embedded_decommission_confirmed": SECRET_VALUE,
            "acm_switchover_primary_prep_result": {"status": SECRET_VALUE},
            "acm_switchover_operation": {"old_hub_action": SECRET_VALUE},
        }
    )
    refusal = admission_refusal(loader=None)
    assert refusal.code == REFUSAL_RESERVED_INPUT
    message = str(refusal)
    assert message.endswith(f"[{REFUSAL_RESERVED_INPUT}]")
    assert "_acm_embedded_decommission_confirmed, _checkpoint_enter, acm_switchover_primary_prep_result." in message
    assert "acm_switchover_operation" not in message
    assert SECRET_VALUE not in message


def test_the_refusal_bounds_the_list_and_prints_no_control_character(extra_vars):
    extra_vars({**{f"_acm_k{index:02d}": index for index in range(25)}, "_acm_\x1b[31mevil": True})
    message = str(admission_refusal(loader=None))
    assert "_acm_k19, and 6 more." in message
    assert "_acm_k20" not in message
    assert "\x1b" not in message


@pytest.mark.parametrize("parsed", [ValueError(f"cannot parse {SECRET_VALUE}"), ["_acm_x"], None])
def test_extra_vars_that_cannot_be_read_are_refused_without_the_engine_text(extra_vars, parsed):
    extra_vars(parsed)
    with pytest.raises(ProtectedInputRefusal) as excinfo:
        protected_inputs.parsed_extra_var_keys(loader=None)
    assert excinfo.value.code == REFUSAL_RESERVED_INPUT
    assert SECRET_VALUE not in str(excinfo.value)
    assert excinfo.value.__suppress_context__ is True


def test_the_lookup_admits_public_names_and_refuses_a_reserved_one(extra_vars):
    extra_vars({"acm_switchover_operation": {}})
    assert LookupModule(loader=None).run([], variables={}) == [True]
    extra_vars({"_argocd_discover_hub": None})
    with pytest.raises(AnsibleError, match=REFUSAL_RESERVED_INPUT):
        LookupModule(loader=None).run([], variables={})


def test_the_name_rule_loads_without_the_engine():
    """The test harness and the root lane read the rule where ansible-core is absent."""
    code = (
        "import importlib.util, sys; sys.modules['ansible'] = None; "
        "spec = importlib.util.spec_from_file_location('names', sys.argv[1]); "
        "module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module); "
        "assert module.is_reserved_name('_acm_x')"
    )
    subprocess.run([sys.executable, "-c", code, str(Path(protected_inputs.__file__))], check=True, timeout=60)


# --- Re-raising a refusal -----------------------------------------------------------------


def test_a_rescued_refusal_keeps_its_code_and_message():
    original = confirmation_refusal()
    rebuilt = rescued_refusal({"code": original.code, "msg": str(original)})
    assert (rebuilt.code, str(rebuilt)) == (original.code, str(original))


@pytest.mark.parametrize(
    "record",
    [
        {"code": "ACM517_SOMETHING_ELSE", "msg": "x"},
        {"code": REFUSAL_CONFIRMATION},
        {"code": REFUSAL_CONFIRMATION, "msg": ""},
        {"code": REFUSAL_CONFIRMATION, "msg": "x", "extra": 1},
        "ACM517_DECOMMISSION_CONFIRMATION",
        None,
    ],
)
def test_nothing_but_a_policy_refusal_can_be_re_raised_as_one(record):
    assert rescued_refusal(record) is None


# --- Decommission confirmation --------------------------------------------------------------


def _role(name, collection=COLLECTION_NAME):
    return SimpleNamespace(
        _role_collection=collection,
        _role_path=f"/roles/{collection}/{name}",
        get_name=lambda include_role_fqcn=True: f"{collection}.{name}" if include_role_fqcn else name,
    )


def _task(*, role="decommission", collection=COLLECTION_NAME, parent=None, tasks_from=None, loads=None, args=None):
    """A task of ``role``, entered through an include_role that ``parent`` made (None: from the play)."""
    current = _role(role, collection)
    include = IncludeRole(role=parent)
    include._role_path = (loads or current)._role_path
    if tasks_from:
        include._from_files = {"tasks": tasks_from}
    return SimpleNamespace(
        _role=current,
        action="under_test",
        _parent=SimpleNamespace(_parent=include),
        args=args or {},
        environment=None,
        async_val=0,
        check_mode=False,
    )


def _templar(task_vars):
    return Templar(loader=DataLoader(), variables=task_vars)


def _authorization(task, task_vars, kind=None):
    return decommission_authorization(task, task_vars, kind=kind, templar=_templar(task_vars))


FINALIZATION = _role("finalization")
DECOMMISSION = {"acm_switchover_operation": {"old_hub_action": "decommission"}}
SECONDARY = {"acm_switchover_operation": {"old_hub_action": "secondary"}}
MCO = "MultiClusterObservability"
OBSERVABILITY = "delete_observability.yml"


@pytest.mark.parametrize("kind", [None, *protected_inputs.DECOMMISSION_KINDS])
def test_the_finalization_include_authorizes_the_decommission_its_operation_selects(kind):
    assert _authorization(_task(parent=FINALIZATION), DECOMMISSION, kind) == "embedded"


@pytest.mark.parametrize("tasks_from", ["delete_observability", OBSERVABILITY])
@pytest.mark.parametrize("task_vars", [SECONDARY, {}, {"acm_switchover_operation": {}}])
def test_the_secondary_disposition_authorizes_the_observability_teardown(tasks_from, task_vars):
    assert _authorization(_task(parent=FINALIZATION, tasks_from=tasks_from), task_vars, MCO) == "embedded"


@pytest.mark.parametrize(
    "task, task_vars, kind",
    [
        (_task(parent=None), DECOMMISSION, None),
        (_task(parent=_role("finalization", "")), DECOMMISSION, None),
        (_task(parent=_role("finalization", "other.collection")), DECOMMISSION, None),
        (_task(parent=_role("activation")), DECOMMISSION, None),
        (_task(parent=FINALIZATION, collection="other.collection"), DECOMMISSION, None),
        (_task(parent=FINALIZATION, role="argocd_manage"), DECOMMISSION, None),
        # A decommission role listed under roles: inside an include that loaded another role.
        (_task(parent=FINALIZATION, loads=_role("argocd_manage")), DECOMMISSION, None),
        (_task(parent=FINALIZATION), {"acm_switchover_operation": {"old_hub_action": "none"}}, None),
        (_task(parent=FINALIZATION), SECONDARY, MCO),
        (_task(parent=FINALIZATION, tasks_from=OBSERVABILITY), SECONDARY, None),
        (_task(parent=FINALIZATION, tasks_from=OBSERVABILITY), SECONDARY, "ManagedCluster"),
        (_task(parent=FINALIZATION, tasks_from="delete_multiclusterhub.yml"), SECONDARY, MCO),
        (_task(parent=None, tasks_from=OBSERVABILITY), SECONDARY, MCO),
    ],
)
def test_any_other_entry_needs_the_public_confirmation(task, task_vars, kind):
    supplied = {
        "ansible_parent_role_names": ["tomazb.acm_switchover.finalization"],
        "_acm_embedded_decommission_confirmed": True,
        "acm_switchover_standalone_decommission": False,
    }
    assert _authorization(task, {**task_vars, **supplied}, kind) is None
    assert _authorization(task, {**task_vars, "acm_switchover_decommission": {"confirmed": True}}, kind) == "confirmed"


def test_a_pinned_effective_operation_decides_before_the_public_one():
    pinned = {**DECOMMISSION, "_acm_effective_operation": {"old_hub_action": "none"}}
    assert _authorization(_task(parent=FINALIZATION), pinned) is None
    templated = {**SECONDARY, "pick": "decommission"}
    templated["_acm_effective_operation"] = {"old_hub_action": trust_as_template("{{ pick }}")}
    assert _authorization(_task(parent=FINALIZATION), templated) == "embedded"


@pytest.mark.parametrize(
    "confirmed, expected",
    [
        (True, True),
        ("true", True),
        ("True", True),
        ("yes", True),
        ("on", True),
        (1, True),
        ("1", True),
        (False, False),
        ("false", False),
        (0, False),
        (2, False),
        (None, False),
        ("", False),
        (" true ", False),
        ("y", False),
        ("confirmed", False),
        ([True], False),
        ({"a": 1}, False),
    ],
)
def test_the_confirmation_reads_the_same_values_as_true_as_the_bool_filter(confirmed, expected):
    from ansible.plugins.filter.core import to_bool

    assert (
        protected_inputs.decommission_confirmed({"acm_switchover_decommission": {"confirmed": confirmed}}, _templar({}))
        is expected
    )
    assert to_bool(confirmed) is expected or (confirmed is None and not to_bool(confirmed))


def test_a_templated_confirmation_is_rendered():
    for decommission in (
        {"confirmed": trust_as_template("{{ answer }}")},
        trust_as_template("{{ {'confirmed': answer} }}"),
    ):
        for answer in (True, False):
            task_vars = {"acm_switchover_decommission": decommission, "answer": answer}
            assert protected_inputs.decommission_confirmed(task_vars, _templar(task_vars)) is answer


# --- The two actions ------------------------------------------------------------------------


def _action(module, task, task_vars, *, check=False):
    action = module.ActionModule(
        task=task,
        connection=MagicMock(),
        play_context=SimpleNamespace(check_mode=check),
        loader=DataLoader(),
        templar=_templar(task_vars),
        shared_loader_obj=None,
    )
    action._execute_module = MagicMock(return_value={"changed": True, "stage": "completed"})
    return action


def _delete_task(module=acm_uid_guarded_delete, **kwargs):
    args = {"kind": "ManagedCluster"}
    if module is acm_uid_guarded_delete:
        args.update(name="never", expected_uid="uid")
    return _task(args=args, **kwargs)


EXECUTE = {"acm_switchover_execution": {"mode": "execute"}}


@pytest.fixture(autouse=True)
def _no_supplied_extra_vars(extra_vars):
    extra_vars({})


def _refusal_of(action, task_vars):
    with pytest.raises(AnsibleActionFail) as excinfo:
        action.run(task_vars=task_vars)
    action._execute_module.assert_not_called()
    return excinfo.value


@pytest.mark.parametrize("module", [acm_decommission_confirm, acm_uid_guarded_delete])
@pytest.mark.parametrize("mode", ["execute", "validate"])
@pytest.mark.parametrize("check", [False, True])
def test_an_unauthorized_step_of_the_decommission_role_is_refused(module, mode, check):
    task_vars = {"acm_switchover_execution": {"mode": mode}}
    refused = _refusal_of(_action(module, _delete_task(module), task_vars, check=check), task_vars)
    assert REFUSAL_CONFIRMATION in str(refused)
    assert refused.result[REFUSAL_RESULT_KEY] == REFUSAL_CONFIRMATION
    assert "reason" not in refused.result


@pytest.mark.parametrize("module", [acm_decommission_confirm, acm_uid_guarded_delete])
def test_an_authorized_step_proceeds(module):
    task_vars = {**EXECUTE, "acm_switchover_decommission": {"confirmed": True}}
    action = _action(module, _delete_task(module), task_vars)
    result = action.run(task_vars=task_vars)
    if module is acm_uid_guarded_delete:
        assert result == {"changed": True, "stage": "completed"}
        action._execute_module.assert_called_once_with(
            module_name="tomazb.acm_switchover.acm_uid_guarded_delete",
            module_args=action._task.args,
            task_vars=task_vars,
            wrap_async=False,
        )
    else:
        assert result == {"changed": False, "authorization": "confirmed"}


def test_a_dry_run_preview_needs_no_confirmation_but_a_delete_must_be_in_check_mode():
    task_vars = {"acm_switchover_execution": {"mode": "dry_run"}}
    confirm = _action(acm_decommission_confirm, _delete_task(acm_decommission_confirm), task_vars)
    assert confirm.run(task_vars=task_vars)["authorization"] == "not_required"
    preview = _action(acm_uid_guarded_delete, _delete_task(), task_vars, check=True)
    assert preview.run(task_vars=task_vars)["stage"] == "completed"
    real = _action(acm_uid_guarded_delete, _delete_task(), task_vars, check=False)
    assert REFUSAL_CONFIRMATION in str(_refusal_of(real, task_vars))


@pytest.mark.parametrize("module", [acm_decommission_confirm, acm_uid_guarded_delete])
@pytest.mark.parametrize("execution", [{"mode": "Dry_Run"}, {"mode": "bogus"}, {"mode": None}, ["dry_run"], "dry_run"])
def test_an_unknown_mode_is_never_taken_for_a_preview(module, execution):
    task_vars = {"acm_switchover_execution": execution}
    refused = _refusal_of(_action(module, _delete_task(module), task_vars, check=True), task_vars)
    assert "acm_switchover_execution" in str(refused)


@pytest.mark.parametrize("module", [acm_decommission_confirm, acm_uid_guarded_delete])
def test_a_templated_mode_is_rendered_before_it_exempts_a_preview(module):
    for execution in ({"mode": trust_as_template("{{ m }}")}, trust_as_template("{{ {'mode': m} }}")):
        task_vars = {"acm_switchover_execution": execution, "m": "execute"}
        refused = _refusal_of(_action(module, _delete_task(module), task_vars, check=True), task_vars)
        assert REFUSAL_CONFIRMATION in str(refused)


@pytest.mark.parametrize("role", ["finalization", None])
def test_a_delete_outside_the_decommission_role_keeps_the_modules_contract(role):
    task = _delete_task(role=role or "decommission")
    if role is None:
        task._role = None
    action = _action(acm_uid_guarded_delete, task, {})
    assert action.run(task_vars={}) == {"changed": True, "stage": "completed"}


@pytest.mark.parametrize("module", [acm_decommission_confirm, acm_uid_guarded_delete])
def test_a_reserved_extra_var_refuses_before_the_confirmation_is_read(module, extra_vars):
    extra_vars({"_acm_effective_operation": {"old_hub_action": "decommission"}})
    task_vars = {**EXECUTE, "acm_switchover_decommission": {"confirmed": True}}
    refused = _refusal_of(_action(module, _delete_task(module), task_vars), task_vars)
    assert refused.result[REFUSAL_RESULT_KEY] == REFUSAL_RESERVED_INPUT


def test_k8s_auth_refuses_first_and_no_module_is_dispatched(extra_vars, monkeypatch):
    extra_vars({"_acm_x": 1})
    monkeypatch.setenv("K8S_AUTH_HOST", SECRET_VALUE)
    action = _action(acm_uid_guarded_delete, _delete_task(role="finalization"), {})
    result = action.run(task_vars={})
    assert result["failed"] is True
    assert "K8S_AUTH_HOST" in result["msg"] and SECRET_VALUE not in result["msg"]
    action._execute_module.assert_not_called()


def test_the_confirm_action_refuses_an_unknown_kind():
    task = _task(args={"kind": "Namespace"})
    result = _action(acm_decommission_confirm, task, EXECUTE).run(task_vars=EXECUTE)
    assert result["failed"] is True and "kind must be one of" in result["msg"]


def test_guarded_delete_preserves_async_wrapping_after_refusal_checks():
    assert acm_uid_guarded_delete.ActionModule._supports_async is True
    task = _delete_task(role="finalization")
    task.async_val = 1800
    action = _action(acm_uid_guarded_delete, task, EXECUTE)
    action._connection.has_native_async = False
    assert action.run(task_vars=EXECUTE) == {"changed": True, "stage": "completed"}
    action._execute_module.assert_called_once_with(
        module_name="tomazb.acm_switchover.acm_uid_guarded_delete",
        module_args=action._task.args,
        task_vars=EXECUTE,
        wrap_async=True,
    )
