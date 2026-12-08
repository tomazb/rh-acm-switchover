"""Run both preflight import Secret read checks against the same loopback secondary hub (#628)."""

from types import SimpleNamespace

import pytest
from kubernetes import client

from ansible_collections.tomazb.acm_switchover.tests.integration.conftest import run_preflight_fixture  # noqa: F401
from ansible_collections.tomazb.acm_switchover.tests.integration.test_preflight_role import (
    IMPORT_SECRET_READ_ID,
    SPOKE_NAME,
    _allow_all_ssar,
    _deny_import_secret_reads,
    _secret_reviews,
    _write_spoke_kubeconfig,
    connectivity_api_factory,
    run_spoke_rbac_preflight,
)
from lib.kubeconfig_merge import load_spoke_kubeconfig
from modules.preflight import ImportSecretReadValidator, ValidationReporter


def _secondary_client(url):
    """The one attribute the access review uses: a core API client bound to the fake secondary hub."""
    configuration = client.Configuration()
    configuration.host = url
    return SimpleNamespace(core_v1=client.CoreV1Api(client.ApiClient(configuration)))


@pytest.mark.parametrize("granted", [True, False], ids=["granted", "denied"])
def test_import_secret_read_preflights_agree(
    run_preflight_fixture,  # noqa: F811
    connectivity_api_factory,  # noqa: F811
    tmp_path,
    granted,
):
    spoke = connectivity_api_factory(ssar_handler=_allow_all_ssar, agent_namespace_status=200)
    kubeconfig = tmp_path / "parity.kubeconfig"
    _write_spoke_kubeconfig(kubeconfig, spoke.url)
    secondary = connectivity_api_factory(ssar_handler=_allow_all_ssar if granted else _deny_import_secret_reads)

    merged, _ = load_spoke_kubeconfig(str(kubeconfig))
    reporter = ValidationReporter()
    ImportSecretReadValidator(reporter).run(
        _secondary_client(secondary.url),
        merged,
        [{"metadata": {"name": SPOKE_NAME}, "spec": {"managedClusterClientConfigs": [{"url": spoke.url}]}}],
    )
    python_reviews = _secret_reviews(secondary, SPOKE_NAME)

    completed, report = run_spoke_rbac_preflight(
        run_preflight_fixture, connectivity_api_factory, kubeconfig, secondary=secondary
    )

    (python_result,) = reporter.results
    collection = {result["id"]: result for result in report["results"]}[IMPORT_SECRET_READ_ID]
    assert python_reviews == [("get", "", "secrets", SPOKE_NAME)]
    assert _secret_reviews(secondary, SPOKE_NAME) == 2 * python_reviews
    assert (collection["status"] == "pass") is python_result["passed"] is granted
    assert (collection["severity"] == "critical") is python_result["critical"] is (not granted)
    assert (completed.returncode == 0) is granted
    if not granted:
        for message in (python_result["message"], collection["message"]):
            assert f"does not grant get on Secrets in {SPOKE_NAME}" in message
            assert "ClusterRole acm-switchover-import-secret-read" in message
