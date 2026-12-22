"""#669: the one helper that refuses K8S_AUTH_* connection overrides, by name only.

kubernetes.core fills every connection option a task does not pass from ``K8S_AUTH_<OPTION>``.
The collection refuses any such name, whatever its value, before a Kubernetes client exists.
The values hold bearer tokens, passwords and private keys, so no test here lets a value
reach the message.
"""

from __future__ import annotations

import pytest

from ansible_collections.tomazb.acm_switchover.plugins.module_utils import k8s_auth_env

SECRET = "sha256~do-not-print-this-bearer-token"

# Every name kubernetes.core 6.5.0 reads (plugins/module_utils/k8s/client.py, args_common.py):
# each connection option by its own name and by its alias, the proxy header names it builds,
# and the impersonation headers. The unit lane does not expose Galaxy collections, so they are
# listed here; the prefix is the contract, so a name added upstream is refused all the same.
_KUBERNETES_CORE_NAMES = sorted(
    f"K8S_AUTH_{name.upper()}"
    for name in (
        "kubeconfig",
        "context",
        "host",
        "api_key",
        "username",
        "password",
        "verify_ssl",
        "validate_certs",
        "ssl_ca_cert",
        "ca_cert",
        "cert_file",
        "client_cert",
        "key_file",
        "client_key",
        "proxy",
        "no_proxy",
        "proxy_headers",
        "persist_config",
        "impersonate_user",
        "impersonate_groups",
        "proxy_headers_proxy_basic_auth",
        "proxy_headers_basic_auth",
        "proxy_headers_user_agent",
    )
)
_LISTED_NAMES = [
    "K8S_AUTH_HOST",
    "K8S_AUTH_API_KEY",
    "K8S_AUTH_VERIFY_SSL",
    "K8S_AUTH_KUBECONFIG",
    "K8S_AUTH_CONTEXT",
    "K8S_AUTH_PROXY_HEADERS_BASIC_AUTH",
    "K8S_AUTH_PROXY_HEADERS_PROXY_BASIC_AUTH",
    "K8S_AUTH_PROXY_HEADERS_USER_AGENT",
    "K8S_AUTH_IMPERSONATE_USER",
    "K8S_AUTH_IMPERSONATE_GROUPS",
    # A name kubernetes.core does not read today still counts: the prefix is the contract.
    "K8S_AUTH_SOMETHING_NEW",
]


def test_the_name_list_covers_the_connection_options():
    """Control: the list holds the names the issue and the AAP credential name."""
    assert {"K8S_AUTH_HOST", "K8S_AUTH_API_KEY", "K8S_AUTH_VERIFY_SSL", "K8S_AUTH_KUBECONFIG"} <= set(
        _KUBERNETES_CORE_NAMES
    )
    assert "K8S_AUTH_PROXY_HEADERS_BASIC_AUTH" in _KUBERNETES_CORE_NAMES


@pytest.mark.parametrize("name", sorted(set(_KUBERNETES_CORE_NAMES + _LISTED_NAMES)))
def test_every_k8s_auth_name_is_refused_by_name_only(name):
    environ = {"PATH": "/usr/bin", name: SECRET}

    assert k8s_auth_env.k8s_auth_env_names(environ) == [name]
    message = k8s_auth_env.k8s_auth_env_refusal(environ)
    assert message is not None
    assert name in message
    assert SECRET not in message


@pytest.mark.parametrize("value", ["", "false", "0", " "], ids=["empty", "false", "zero", "blank"])
def test_presence_alone_is_refused_whatever_the_value(value):
    """kubernetes.core applies an empty K8S_AUTH_HOST as an empty host, so no value is harmless."""
    environ = {"K8S_AUTH_VERIFY_SSL": value}

    assert k8s_auth_env.k8s_auth_env_names(environ) == ["K8S_AUTH_VERIFY_SSL"]
    assert k8s_auth_env.k8s_auth_env_refusal(environ) is not None


def test_the_message_names_every_variable_sorted_and_no_value():
    environ = {
        "K8S_AUTH_VERIFY_SSL": "no-ssl-secret-1",
        "K8S_AUTH_HOST": "https://other-hub.example:6443",
        "K8S_AUTH_API_KEY": SECRET,
        "HOME": "/home/operator",
    }

    message = k8s_auth_env.k8s_auth_env_refusal(environ)

    assert message is not None
    assert "K8S_AUTH_API_KEY, K8S_AUTH_HOST, K8S_AUTH_VERIFY_SSL" in message
    for value in environ.values():
        assert value not in message
    assert k8s_auth_env.k8s_auth_env_names(environ) == ["K8S_AUTH_API_KEY", "K8S_AUTH_HOST", "K8S_AUTH_VERIFY_SSL"]


def test_the_message_says_why_and_what_to_do():
    message = k8s_auth_env.k8s_auth_env_refusal({"K8S_AUTH_HOST": SECRET})

    assert message is not None
    assert message.startswith("Refusing before any Kubernetes request")
    # Why.
    assert "kubernetes.core" in message
    assert "acm_switchover_hubs" in message
    assert "UID-guarded deletes" in message
    # What to do.
    assert "Unset" in message
    assert "OpenShift or Kubernetes API Bearer Token" in message
    assert "kubeconfig" in message


@pytest.mark.parametrize(
    "environ",
    [
        {},
        {"PATH": "/usr/bin", "KUBECONFIG": "/dev/null", "HOME": "/root"},
        # Neither a lower-case spelling nor another prefix is a kubernetes.core connection name.
        {"k8s_auth_host": SECRET, "K8S_AUTHHOST": SECRET, "XK8S_AUTH_HOST": SECRET, "K8S_HOST": SECRET},
    ],
    ids=["empty", "unrelated", "near-misses"],
)
def test_an_environment_without_k8s_auth_names_passes(environ):
    assert k8s_auth_env.k8s_auth_env_names(environ) == []
    assert k8s_auth_env.k8s_auth_env_refusal(environ) is None


def test_the_process_environment_is_read_by_default(monkeypatch):
    for name in [name for name in __import__("os").environ if name.startswith("K8S_AUTH_")]:
        monkeypatch.delenv(name)
    assert k8s_auth_env.k8s_auth_env_names() == []

    monkeypatch.setenv("K8S_AUTH_API_KEY", SECRET)

    assert k8s_auth_env.k8s_auth_env_names() == ["K8S_AUTH_API_KEY"]


class _Refused(Exception):
    pass


class _FakeModule:
    def __init__(self):
        self.failures: list[dict] = []

    def fail_json(self, **kwargs):
        self.failures.append(kwargs)
        raise _Refused(kwargs["msg"])


def test_refuse_fails_the_module_with_the_message_and_changed_false():
    module = _FakeModule()

    with pytest.raises(_Refused):
        k8s_auth_env.refuse_k8s_auth_env(module, {"K8S_AUTH_HOST": SECRET, "K8S_AUTH_API_KEY": SECRET})

    (failure,) = module.failures
    assert failure["changed"] is False
    assert failure["msg"] == k8s_auth_env.k8s_auth_env_refusal({"K8S_AUTH_HOST": "x", "K8S_AUTH_API_KEY": "y"})
    assert SECRET not in repr(failure)


def test_refuse_returns_quietly_without_k8s_auth_names():
    module = _FakeModule()

    k8s_auth_env.refuse_k8s_auth_env(module, {"KUBECONFIG": "/dev/null"})

    assert module.failures == []
