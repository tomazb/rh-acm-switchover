"""Unit tests for the acm_hub_connection filter (#714)."""

import pytest
from ansible.errors import AnsibleFilterError

from ansible_collections.tomazb.acm_switchover.plugins.filter.hub_connection import FilterModule, acm_hub_connection

HUBS = {"primary": {"kubeconfig": "/work/admin.kubeconfig", "context": "admin/api-hub.example.com:6443"}}


class _Vaulted:
    """Stand-in for ansible-core 2.16's AnsibleVaultEncryptedUnicode: not a str, decrypts on str()."""

    __ENCRYPTED__ = True

    def __init__(self, plaintext):
        self._plaintext = plaintext

    def __str__(self):
        return self._plaintext


@pytest.mark.parametrize("field", ["kubeconfig", "context"])
def test_returns_the_named_value_unchanged(field):
    assert acm_hub_connection(HUBS, "primary", field) == HUBS["primary"][field]


def test_keeps_surrounding_whitespace_of_an_accepted_value():
    hubs = {"primary": {"kubeconfig": "/k", "context": " hub "}}
    assert acm_hub_connection(hubs, "primary", "context") == " hub "


def test_accepts_a_vaulted_string_and_returns_its_text():
    hubs = {"primary": {"kubeconfig": _Vaulted("/vaulted/kubeconfig"), "context": "hub"}}
    assert acm_hub_connection(hubs, "primary", "kubeconfig") == "/vaulted/kubeconfig"


@pytest.mark.parametrize(
    "value",
    [None, "", "   ", "\t\n", 42, True, ["hub"], {"clusters": []}, _Vaulted("  ")],
    ids=["null", "empty", "spaces", "tab-newline", "int", "bool", "list", "dict", "vaulted-blank"],
)
@pytest.mark.parametrize("field", ["kubeconfig", "context"])
def test_refuses_a_value_that_is_not_a_non_empty_string_and_names_the_field(field, value):
    hubs = {"primary": {**HUBS["primary"], field: value}}
    with pytest.raises(AnsibleFilterError) as raised:
        acm_hub_connection(hubs, "primary", field)
    message = str(raised.value)
    assert f"acm_switchover_hubs.primary.{field} must be a non-empty string" in message
    assert "current-context" in message


@pytest.mark.parametrize("field", ["kubeconfig", "context"])
def test_refuses_a_missing_field(field):
    hubs = {"primary": {key: value for key, value in HUBS["primary"].items() if key != field}}
    with pytest.raises(AnsibleFilterError, match=rf"acm_switchover_hubs\.primary\.{field} must be"):
        acm_hub_connection(hubs, "primary", field)


@pytest.mark.parametrize("hubs", [None, {}, {"primary": None}, {"primary": "hub"}, "primary", []])
def test_refuses_a_missing_or_malformed_hub_entry(hubs):
    with pytest.raises(AnsibleFilterError, match=r"acm_switchover_hubs\.primary\.context must be"):
        acm_hub_connection(hubs, "primary", "context")


def test_never_echoes_the_refused_value():
    secret = {"users": [{"user": {"token": "sentinel-token-714"}}]}
    with pytest.raises(AnsibleFilterError) as raised:
        acm_hub_connection({"primary": {"kubeconfig": secret, "context": "hub"}}, "primary", "kubeconfig")
    assert "sentinel-token-714" not in str(raised.value)


def test_refuses_an_unknown_field_name():
    with pytest.raises(AnsibleFilterError, match="field must be one of kubeconfig, context"):
        acm_hub_connection(HUBS, "primary", "server")


def test_filter_module_exposes_acm_hub_connection():
    assert FilterModule().filters()["acm_hub_connection"] is acm_hub_connection
