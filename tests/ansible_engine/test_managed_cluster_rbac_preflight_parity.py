"""Run both preflight spoke checks against the same loopback Kubernetes API."""

import logging
import socket
import ssl
import subprocess

import pytest

from ansible_collections.tomazb.acm_switchover.tests.integration.conftest import run_preflight_fixture  # noqa: F401
from ansible_collections.tomazb.acm_switchover.tests.integration.test_preflight_role import (
    AGENT_NAMESPACE_PATH,
    SPOKE_NAME,
    _allow_all_ssar,
    _write_spoke_kubeconfig,
    connectivity_api_factory,
    run_spoke_rbac_preflight,
)
from lib.kubeconfig_merge import load_spoke_kubeconfig
from modules.preflight import ManagedClusterRbacValidator, ValidationReporter

_RAW_REVIEW_REASON = "synthetic raw review reason"


@pytest.fixture
def spoke_tls(tmp_path):
    cert = tmp_path / "ca.pem"
    key = tmp_path / "server-key.pem"
    subprocess.run(
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-days",
            "1",
            "-subj",
            "/CN=127.0.0.1",
            "-addext",
            "subjectAltName=IP:127.0.0.1",
            "-keyout",
            str(key),
            "-out",
            str(cert),
        ],
        check=True,
        capture_output=True,
        timeout=30,
    )
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain(cert, key)
    return tls, cert


@pytest.mark.parametrize(
    ("case", "namespace_status", "collection_id", "collection_status", "python_reason"),
    [
        ("allowed", 200, "preflight-rbac-managed-clusters", "pass", None),
        ("denied", 200, "preflight-rbac-managed-clusters", "fail", "permission_denied: patch apps/deployments"),
        ("missing", None, "preflight-rbac-managed-clusters", "fail", "agent_namespace_missing"),
        ("forbidden", 403, "preflight-rbac-managed-clusters", "fail", "agent_namespace_forbidden"),
        ("unreachable", None, "preflight-runtime-error", "error", "unreachable"),
    ],
)
def test_spoke_rbac_preflights_agree_on_shared_outcomes(
    run_preflight_fixture,  # noqa: F811
    connectivity_api_factory,  # noqa: F811
    spoke_tls,
    tmp_path,
    caplog,
    case,
    namespace_status,
    collection_id,
    collection_status,
    python_reason,
):
    def review(attrs):
        if case == "denied" and (attrs.get("verb"), attrs.get("resource")) == ("patch", "deployments"):
            return False, _RAW_REVIEW_REASON
        return _allow_all_ssar(attrs)

    tls, cert = spoke_tls
    with socket.socket() as offline:
        # Keep the refused address bound without listening for both preflights.
        if case == "unreachable":
            offline.bind(("127.0.0.1", 0))
            server_url = f"https://127.0.0.1:{offline.getsockname()[1]}"
            spoke = None
        else:
            spoke = connectivity_api_factory(
                ssar_handler=review, agent_namespace_status=namespace_status, tls_context=tls
            )
            server_url = spoke.url
        kubeconfig = tmp_path / "parity.kubeconfig"
        _write_spoke_kubeconfig(kubeconfig, server_url, ca_cert=cert)

        caplog.set_level(logging.DEBUG)
        merged, sources = load_spoke_kubeconfig(str(kubeconfig))
        reporter = ValidationReporter()
        ManagedClusterRbacValidator(reporter).run(
            merged,
            sources,
            [
                {
                    "metadata": {"name": SPOKE_NAME},
                    "spec": {"managedClusterClientConfigs": [{"url": server_url}]},
                }
            ],
        )
        python_gets = spoke.requests.count({"method": "GET", "path": AGENT_NAMESPACE_PATH}) if spoke else None
        python_reviews = len(spoke.ssar_requests) if spoke else None

        completed, report = run_spoke_rbac_preflight(
            run_preflight_fixture,
            connectivity_api_factory,
            kubeconfig,
        )

    (python_result,) = reporter.results
    results = {result["id"]: result for result in report["results"]}
    collection = results[collection_id]
    assert collection["status"] == collection_status
    assert (completed.returncode == 0) is (collection["status"] == "pass") is python_result["passed"]
    assert (collection["severity"] == "critical") is python_result["critical"]
    if python_reason:
        assert f"{SPOKE_NAME} ({python_reason}" in python_result["message"]
    assert _RAW_REVIEW_REASON not in python_result["message"] and _RAW_REVIEW_REASON not in caplog.text

    if spoke is not None:
        assert python_gets == 1
        assert spoke.requests.count({"method": "GET", "path": AGENT_NAMESPACE_PATH}) == 2
        expected_reviews = 6 if case in {"allowed", "denied"} else 0
        assert python_reviews == expected_reviews
        assert len(spoke.ssar_requests) == 2 * expected_reviews
