# SPDX-License-Identifier: MIT
"""Unit tests for #515: refusing templated hub settings and checkpoint.enabled in extra vars."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from ansible.errors import AnsibleActionFail, AnsibleError
from ansible.parsing.dataloader import DataLoader
from ansible.parsing.vault import VaultLib, VaultSecret
from ansible.template import Templar

from ansible_collections.tomazb.acm_switchover.plugins.action import (
    acm_decommission_confirm,
    acm_k8s_auth_env_check,
    acm_uid_guarded_delete,
    checkpoint_phase,
)
from ansible_collections.tomazb.acm_switchover.plugins.lookup.admit_internal_inputs import LookupModule
from ansible_collections.tomazb.acm_switchover.plugins.plugin_utils import protected_inputs
from ansible_collections.tomazb.acm_switchover.plugins.plugin_utils.protected_inputs import (
    REFUSAL_CODES,
    REFUSAL_RESERVED_INPUT,
    REFUSAL_RESULT_KEY,
    REFUSAL_TEMPLATED_INPUT,
    ProtectedInputRefusal,
    admission_refusal,
    is_template_string,
    refuse_templated_extra_vars,
    rescued_refusal,
    templated_extra_var_paths,
    templated_extra_vars_refusal,
)

SECRET_VALUE = "acm515-secret-token-must-not-leak-XY99"


@pytest.fixture
def extra_vars(monkeypatch):
    """Make the engine's extra-vars parser return the given value, or raise it."""

    def _set(parsed):
        def _load(loader):
            del loader
            if isinstance(parsed, BaseException):
                raise parsed
            return parsed

        monkeypatch.setattr("ansible.utils.vars.load_extra_vars", _load)

    return _set


@pytest.fixture
def clean_k8s_auth_env(monkeypatch):
    import os

    for name in [name for name in os.environ if name.startswith("K8S_AUTH_")]:
        monkeypatch.delenv(name)
    return monkeypatch


# --- Template string detection ---------------------------------------------------------------


@pytest.mark.parametrize(
    "value",
    [
        "{{ hub_path }}",
        "{% if true %}a{% else %}b{% endif %}",
        "{# comment #}plain",
        "prefix {{ hub_path }} suffix",
        "#jinja2: variable_start_string:'[[', variable_end_string:']]'\n[[ hub_path ]]",
        "#jinja2: trim_blocks: True\nplain",
        "{{ unclosed_template",
        "multiline\nvalue\n{{ hub_path }}",
        "non-ascii {{ café_hub }}",
        "{{}}",
    ],
)
def test_template_strings_are_detected(value):
    assert is_template_string(value) is True


@pytest.mark.parametrize(
    "value",
    [
        "",
        "plain",
        "/var/run/acm/primary.kubeconfig",
        "primary-hub",
        "single { brace }",
        "not-at-start #jinja2: trim_blocks: True",
        True,
        False,
        None,
        0,
        42,
        [],
        {},
    ],
)
def test_non_template_values_are_not_flagged(value):
    assert is_template_string(value) is False


# --- Path extraction for acm_switchover_hubs and acm_switchover_execution.checkpoint.enabled --


@pytest.mark.parametrize(
    ("parsed", "expected"),
    [
        ({"acm_switchover_hubs": "{{ my_hubs }}"}, ["acm_switchover_hubs"]),
        ({"acm_switchover_hubs": "{% if x %}a{% endif %}"}, ["acm_switchover_hubs"]),
        ({"acm_switchover_hubs": "{# c #}a"}, ["acm_switchover_hubs"]),
        (
            {"acm_switchover_hubs": "#jinja2: variable_start_string:'[[', variable_end_string:']]'\n[[ h ]]"},
            ["acm_switchover_hubs"],
        ),
        (
            {"acm_switchover_hubs": {"primary": "{{ primary_hub }}"}},
            ["acm_switchover_hubs.primary"],
        ),
        (
            {
                "acm_switchover_hubs": {
                    "primary": {"kubeconfig": "{{ primary_kc }}", "context": "primary-hub"},
                    "secondary": {"kubeconfig": "/etc/sec.kc", "context": "{{ sec_ctx }}"},
                }
            },
            ["acm_switchover_hubs.primary.kubeconfig", "acm_switchover_hubs.secondary.context"],
        ),
        (
            {"acm_switchover_hubs": {"primary": {"extra": ["ok", "{{ secret }}"]}}},
            ["acm_switchover_hubs.primary.extra[1]"],
        ),
        (
            {"acm_switchover_hubs": ["{{ secret }}"]},
            ["acm_switchover_hubs[0]"],
        ),
        (
            {"acm_switchover_hubs": {"{{ secret_key }}": {"kubeconfig": "/ok", "context": "ok"}}},
            ["acm_switchover_hubs.<key>"],
        ),
        (
            {"acm_switchover_hubs": {123: {"kubeconfig": "{{ secret }}"}}},
            ["acm_switchover_hubs.<key>.kubeconfig"],
        ),
        (
            {"acm_switchover_execution": "{{ my_exec }}"},
            ["acm_switchover_execution"],
        ),
        (
            {"acm_switchover_execution": {"mode": "{{ my_mode }}", "checkpoint": "{{ my_cp }}"}},
            ["acm_switchover_execution.checkpoint"],
        ),
        (
            {
                "acm_switchover_execution": {
                    "mode": "{{ my_mode }}",
                    "checkpoint": {"enabled": "{{ flag }}", "backend": "file", "path": "/tmp/cp.json"},
                }
            },
            ["acm_switchover_execution.checkpoint.enabled"],
        ),
        (
            {
                "acm_switchover_execution": {
                    "checkpoint": {"enabled": "{% if a %}true{% else %}false{% endif %}"},
                }
            },
            ["acm_switchover_execution.checkpoint.enabled"],
        ),
        (
            {
                "acm_switchover_execution": {
                    "checkpoint": {
                        "enabled": "#jinja2: variable_start_string:'[[', variable_end_string:']]'\n[[ flag ]]"
                    },
                }
            },
            ["acm_switchover_execution.checkpoint.enabled"],
        ),
        (
            {
                "acm_switchover_hubs": {"primary": {"kubeconfig": "{{ kc }}"}},
                "acm_switchover_execution": {"checkpoint": {"enabled": "{{ flag }}"}},
            },
            ["acm_switchover_execution.checkpoint.enabled", "acm_switchover_hubs.primary.kubeconfig"],
        ),
    ],
)
def test_templated_extra_var_paths_detects_all_disallowed_targets(parsed, expected):
    assert templated_extra_var_paths(parsed) == expected


@pytest.mark.parametrize(
    "parsed",
    [
        {},
        {
            "acm_switchover_hubs": {
                "primary": {"kubeconfig": "/etc/primary.kc", "context": "primary-hub"},
                "secondary": {"kubeconfig": "/etc/secondary.kc", "context": "secondary-hub"},
            },
            "acm_switchover_execution": {
                "mode": "execute",
                "checkpoint": {"enabled": True, "backend": "file", "path": "/var/tmp/cp.json"},
            },
        },
        # #718 control: templated mode (and other non-enabled execution fields) with literal checkpoint.enabled.
        {
            "acm_switchover_execution": {
                "mode": "{{ target_mode }}",
                "report_dir": "{{ report_root }}/artifacts",
                "checkpoint": {"enabled": True, "backend": "file", "path": "{{ cp_dir }}/cp.json"},
            }
        },
        # Unrelated templated execution without checkpoint.enabled key.
        {"acm_switchover_execution": {"mode": "{{ target_mode }}", "checkpoint": {"path": "{{ cp_dir }}/cp.json"}}},
        # Unrelated top-level templated variables.
        {"acm_switchover_operation": "{{ op }}", "other_var": "{{ anything }}"},
    ],
)
def test_templated_extra_var_paths_admits_literal_and_unrelated_templated_fields(parsed):
    assert templated_extra_var_paths(parsed) == []


def test_vault_encrypted_hub_value_is_not_treated_as_template():
    loader = DataLoader()
    secret = VaultSecret(b"unit-pass")
    loader.set_vault_secrets([("default", secret)])
    encrypted = VaultLib([("default", secret)]).encrypt(b"{{ not_templated_by_ansible }}").decode()
    raw = (
        "acm_switchover_hubs:\n"
        "  primary:\n"
        "    kubeconfig: !vault |\n" + "\n".join(f"      {line}" for line in encrypted.splitlines()) + "\n"
    )
    parsed = loader.load(raw)
    assert templated_extra_var_paths(parsed) == []


# --- Refusal message, secret hygiene, bounding, rescue reconstruction -------------------------


def test_refusal_code_message_and_secret_hygiene(extra_vars):
    extra_vars(
        {
            "acm_switchover_hubs": {
                "primary": {"kubeconfig": f"{{{{ {SECRET_VALUE} }}}}", "context": "primary-hub"},
                f"{{{{ {SECRET_VALUE}_key }}}}": {"context": "x"},
            },
            "acm_switchover_execution": {
                "mode": "{{ allowed_mode }}",
                "checkpoint": {"enabled": f"{{{{ {SECRET_VALUE}_flag }}}}"},
            },
        }
    )
    refusal = templated_extra_vars_refusal(loader=None)
    assert refusal is not None
    assert refusal.code == REFUSAL_TEMPLATED_INPUT
    assert REFUSAL_TEMPLATED_INPUT == "ACM515_TEMPLATED_EXTRA_VARS"
    assert REFUSAL_TEMPLATED_INPUT in REFUSAL_CODES
    message = str(refusal)
    assert message.endswith(f"[{REFUSAL_TEMPLATED_INPUT}]")
    assert "acm_switchover_hubs.primary.kubeconfig" in message
    assert "acm_switchover_hubs.<key>" in message
    assert "acm_switchover_execution.checkpoint.enabled" in message
    assert "mode" not in message
    assert SECRET_VALUE not in message
    assert "literal" in message and "inventory" in message


def test_refusal_bounds_many_paths_and_sanitizes_unprintable_keys(extra_vars):
    hubs = {f"hub_{index:02d}": {"kubeconfig": f"{{{{ {SECRET_VALUE}_{index} }}}}"} for index in range(25)}
    hubs["bad\x1b[31mkey"] = {"kubeconfig": "{{ evil }}"}
    extra_vars({"acm_switchover_hubs": hubs})
    message = str(templated_extra_vars_refusal(loader=None))
    assert "and 6 more" in message
    assert "hub_20" not in message
    assert "\x1b" not in message
    assert SECRET_VALUE not in message


@pytest.mark.parametrize("parsed", [ValueError(f"cannot parse {SECRET_VALUE}"), ["acm_switchover_hubs"], None])
def test_unreadable_extra_vars_fail_closed_without_leaking_engine_text(extra_vars, parsed):
    extra_vars(parsed)
    with pytest.raises(ProtectedInputRefusal) as excinfo:
        refuse_templated_extra_vars(loader=None)
    assert excinfo.value.code == REFUSAL_TEMPLATED_INPUT
    assert SECRET_VALUE not in str(excinfo.value)
    assert excinfo.value.__suppress_context__ is True


def test_rescued_refusal_rebuilds_templated_extra_vars_code():
    original = ProtectedInputRefusal(REFUSAL_TEMPLATED_INPUT, "Refusing templated extra vars at acm_switchover_hubs.")
    rebuilt = rescued_refusal({"code": original.code, "msg": str(original)})
    assert rebuilt is not None
    assert (rebuilt.code, str(rebuilt)) == (original.code, str(original))


def test_admission_refusal_reports_reserved_before_templated_and_templated_alone(extra_vars):
    extra_vars({"_acm_x": 1, "acm_switchover_hubs": "{{ h }}"})
    assert admission_refusal(loader=None).code == REFUSAL_RESERVED_INPUT

    extra_vars({"acm_switchover_hubs": "{{ h }}"})
    assert admission_refusal(loader=None).code == REFUSAL_TEMPLATED_INPUT

    extra_vars({"acm_switchover_execution": {"mode": "{{ m }}", "checkpoint": {"enabled": True}}})
    assert admission_refusal(loader=None) is None


def test_templated_rule_loads_without_ansible_engine():
    code = (
        "import importlib.util, sys; sys.modules['ansible'] = None; "
        "spec = importlib.util.spec_from_file_location('pi', sys.argv[1]); "
        "module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module); "
        "assert module.templated_extra_var_paths({'acm_switchover_hubs': '{{ x }}'}) == ['acm_switchover_hubs']"
    )
    subprocess.run([sys.executable, "-c", code, str(Path(protected_inputs.__file__))], check=True, timeout=60)


# --- Lookup and action plugin wiring + #669 / #742 ordering ----------------------------------


def test_admit_internal_inputs_lookup_refuses_templated_and_admits_mode_template(extra_vars):
    extra_vars({"acm_switchover_execution": {"mode": "{{ target_mode }}", "checkpoint": {"enabled": True}}})
    assert LookupModule(loader=None).run([], variables={}) == [True]

    extra_vars({"acm_switchover_execution": {"checkpoint": {"enabled": "{{ flag }}"}}})
    with pytest.raises(AnsibleError, match=REFUSAL_TEMPLATED_INPUT):
        LookupModule(loader=None).run([], variables={})


def _make_check_action(environment=None, *, inherited_ignore=None):
    task = MagicMock()
    task.async_val = 0
    task.args = {}
    task.environment = environment
    task._parent._get_parent_attribute.side_effect = lambda kw: True if kw == inherited_ignore else None
    play_context = MagicMock()
    play_context.check_mode = False
    action = acm_k8s_auth_env_check.ActionModule(
        task=task,
        connection=MagicMock(),
        play_context=play_context,
        loader=DataLoader(),
        templar=Templar(loader=DataLoader(), variables={}),
        shared_loader_obj=MagicMock(),
    )
    action._execute_module = MagicMock(return_value={"changed": False, "k8s_auth_env_clean": True})
    return action


def test_entry_check_action_refuses_templated_extra_vars_after_clean_env_and_ignore(clean_k8s_auth_env, extra_vars):
    extra_vars({"acm_switchover_hubs": {"primary": {"kubeconfig": f"{{{{ {SECRET_VALUE} }}}}"}}})
    action = _make_check_action()

    with pytest.raises(AnsibleActionFail) as excinfo:
        action.run(task_vars={})

    assert excinfo.value.result[REFUSAL_RESULT_KEY] == REFUSAL_TEMPLATED_INPUT
    assert REFUSAL_TEMPLATED_INPUT in str(excinfo.value)
    assert "acm_switchover_hubs.primary.kubeconfig" in str(excinfo.value)
    assert SECRET_VALUE not in str(excinfo.value)


def test_entry_check_action_fires_k8s_auth_and_inherited_ignore_before_515(clean_k8s_auth_env, extra_vars):
    extra_vars({"acm_switchover_hubs": "{{ evil }}"})

    # 1. Controller K8S_AUTH_* fires first (no module dispatch).
    clean_k8s_auth_env.setenv("K8S_AUTH_HOST", "https://override.example")
    action_env = _make_check_action()
    result_env = action_env.run(task_vars={})
    assert result_env["failed"] is True and "K8S_AUTH_HOST" in result_env["msg"]
    action_env._execute_module.assert_not_called()
    clean_k8s_auth_env.delenv("K8S_AUTH_HOST")

    # 2. Inherited ignore_errors fires before module dispatch and before #515.
    action_ignore = _make_check_action(inherited_ignore="ignore_errors")
    result_ignore = action_ignore.run(task_vars={})
    assert result_ignore["failed"] is True and "ignore_errors is true here" in result_ignore["msg"]
    action_ignore._execute_module.assert_not_called()

    # 3. Module-interpreter K8S_AUTH_* fires before #515.
    action_mod = _make_check_action()
    action_mod._execute_module.return_value = {
        "failed": True,
        "changed": False,
        "msg": "Refusing before any Kubernetes request: the environment sets K8S_AUTH_TOKEN.",
    }
    result_mod = action_mod.run(task_vars={})
    assert result_mod["failed"] is True and "K8S_AUTH_TOKEN" in result_mod["msg"]


def test_entry_check_action_admits_templated_execution_mode_with_literal_checkpoint_enabled(
    clean_k8s_auth_env, extra_vars
):
    extra_vars({"acm_switchover_execution": {"mode": "{{ target_mode }}", "checkpoint": {"enabled": True}}})
    action = _make_check_action()

    result = action.run(task_vars={})

    assert result.get("failed") is not True and result["k8s_auth_env_clean"] is True


@pytest.mark.parametrize("action_mod", [checkpoint_phase, acm_decommission_confirm, acm_uid_guarded_delete])
def test_controller_actions_refuse_templated_extra_vars_before_work(clean_k8s_auth_env, extra_vars, action_mod):
    extra_vars({"acm_switchover_execution": {"checkpoint": {"enabled": "{{ flag }}"}}})
    task = SimpleNamespace(
        _role=None,
        _parent=None,
        action="under_test",
        args={"phase": "preflight", "status": "enter"} if action_mod is checkpoint_phase else {},
        environment=None,
        async_val=0,
        check_mode=False,
    )
    action = action_mod.ActionModule(
        task=task,
        connection=MagicMock(),
        play_context=SimpleNamespace(check_mode=False),
        loader=DataLoader(),
        templar=Templar(loader=DataLoader(), variables={}),
        shared_loader_obj=None,
    )
    action._execute_module = MagicMock()

    with pytest.raises(AnsibleActionFail) as excinfo:
        action.run(task_vars={})

    assert excinfo.value.result[REFUSAL_RESULT_KEY] == REFUSAL_TEMPLATED_INPUT
    action._execute_module.assert_not_called()
