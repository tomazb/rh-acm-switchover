"""#611: the HTTP client under KubeClient repeats reads, and never a request that may have changed the hub."""

import ssl
from unittest.mock import patch

import pytest
import urllib3
from kubernetes.client import ApiClient, Configuration

from ansible_collections.tomazb.acm_switchover.tests.integration.transport_fake_api import (
    SENDS,
    WRITES,
    CountingApi,
    assert_only_reads_are_repeated,
    send,
)
from lib.kube_client import KubeClient

_RESTORE = {
    "group": "cluster.open-cluster-management.io",
    "version": "v1beta1",
    "plural": "restores",
    "name": "restore-acm-passive-sync",
    "namespace": "open-cluster-management-backup",
}


def _client(url):
    configuration = Configuration()
    configuration.host = url
    with patch("lib.kube_client.config.new_client_from_config", return_value=ApiClient(configuration=configuration)):
        return KubeClient(context="hub")


def _api_client(url):
    return _client(url)._api_client


def test_only_reads_are_repeated_by_the_transport():
    assert_only_reads_are_repeated(_api_client)


@pytest.mark.parametrize("method", SENDS)
def test_a_refused_connection_is_still_retried_because_nothing_was_sent(method):
    connects = []

    def refuse(*_args, **_kwargs):
        connects.append(1)
        raise ConnectionRefusedError("refused")

    with patch("urllib3.util.connection.create_connection", side_effect=refuse):
        send(_api_client("http://127.0.0.1:9"), method, "http://127.0.0.1:9/restores")

    assert len(connects) == 4


@pytest.mark.parametrize("method", SENDS)
def test_a_tls_failure_is_not_retried_by_the_transport(method):
    """urllib3 raises one also after a request was sent, and its counter for it ignores the method."""
    api_client = _api_client("http://fake.invalid")
    pool = api_client.rest_client.pool_manager.connection_from_url("http://fake.invalid")
    connects = []

    class Failing(urllib3.connection.HTTPConnection):
        def connect(self):
            connects.append(1)
            raise ssl.SSLError("synthetic")

    pool.ConnectionCls = Failing
    send(api_client, method, "http://fake.invalid/restores")

    assert len(connects) == 1


def test_callers_with_a_retry_layer_keep_its_attempts():
    """The five attempts of @retry_api_call are its own; the transport multiplies only the reads."""
    with patch("tenacity.nap.time.sleep"):
        for call, requests in (
            (lambda client: client.delete_custom_resource(**_RESTORE), [("DELETE", 5)]),
            (lambda client: client.patch_custom_resource(**_RESTORE, patch={"spec": {}}), [("PATCH", 5)]),
            (lambda client: client.get_custom_resource(**_RESTORE), [("GET", 20)]),
        ):
            with CountingApi("drop") as api:
                with pytest.raises(urllib3.exceptions.HTTPError):
                    call(_client(api.url))
                methods = [method for method, _path in api.requests]
                assert [(method, methods.count(method)) for method in dict.fromkeys(methods)] == requests


def test_a_guarded_restore_write_reaches_the_hub_once():
    """No retry layer wraps these two, so the transport was the only thing that repeated them."""
    body = {
        "apiVersion": "cluster.open-cluster-management.io/v1beta1",
        "kind": "Restore",
        "metadata": {"name": _RESTORE["name"], "namespace": _RESTORE["namespace"]},
    }
    for call in (
        lambda client: client.delete_restore_guarded(
            _RESTORE["name"], namespace=_RESTORE["namespace"], uid="uid-1", resource_version="11"
        ),
        lambda client: client.create_restore_guarded(body, namespace=_RESTORE["namespace"]),
    ):
        with CountingApi("drop") as api:
            result = call(_client(api.url))
            assert result["accepted"] is False and result["conflict"] is False
            assert len(api.requests) == 1 and api.requests[0][0] in WRITES
