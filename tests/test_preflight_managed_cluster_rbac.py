"""Python spoke RBAC preflight over the validated kubeconfig path."""

import logging
from concurrent.futures import wait
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest
import yaml
from kubernetes import client
from kubernetes.client.rest import ApiException
from urllib3.exceptions import MaxRetryError

from lib.kubeconfig_merge import load_merged_kubeconfig_with_sources
from lib.kubeconfig_snapshot import SnapshotError
from modules.preflight.reporter import ValidationReporter

CHECK = "RBAC Permissions (managed clusters)"
API_SENTINEL = "fake secret in a raw API response"
REMEDIATION = (
    "Use the diff-first procedure in docs/deployment/rbac-requirements.md#managed-cluster-spoke-rbac "
    "to grant get on the agent Namespace."
)


def _cluster(name, url):
    return {"metadata": {"name": name}, "spec": {"managedClusterClientConfigs": [{"url": url}]}}


def _url(name, port=6443):
    return f"https://{name}.example:{port}"


def _context(name, url, *, user_fields=None):
    return (
        {"name": name, "cluster": {"server": url}},
        {"name": name, "context": {"cluster": name, "user": name}},
        {"name": name, "user": user_fields or {"token": "synthetic-fixture-token"}},
    )


@pytest.fixture
def run_spoke_check(tmp_path, monkeypatch):
    from modules.preflight import managed_cluster_rbac

    private_dir = tmp_path / "private"
    path = tmp_path / "fixture.kubeconfig"
    reporter = ValidationReporter()

    def create_private_dir():
        private_dir.mkdir(mode=0o700)
        return str(private_dir)

    monkeypatch.setattr(managed_cluster_rbac, "new_private_dir", create_private_dir)

    def run(clusters, contexts):
        clusters_config, contexts_config, users_config = zip(*contexts) if contexts else ([], [], [])
        path.write_text(
            yaml.safe_dump(
                {"clusters": list(clusters_config), "contexts": list(contexts_config), "users": list(users_config)}
            ),
            encoding="utf-8",
        )
        merged, sources = load_merged_kubeconfig_with_sources(str(path), 8192)
        managed_cluster_rbac.ManagedClusterRbacValidator(reporter).run(merged, sources, clusters)
        (result,) = reporter.results
        assert result["check"] == CHECK
        return result

    return run, private_dir


@pytest.fixture
def fake_api():
    permissions = {}
    namespace_reads = []
    reviews = []

    def read_namespace(host, _name, **_kwargs):
        namespace_reads.append(host)
        logging.getLogger("kubernetes.client.rest").debug(API_SENTINEL)
        outcome = permissions.get(host)
        if isinstance(outcome, int):
            raise ApiException(status=outcome, reason=API_SENTINEL)
        if outcome == "unreachable":
            raise MaxRetryError(None, "/api")
        return SimpleNamespace(metadata=SimpleNamespace(name="open-cluster-management-agent"))

    def review(host, body, **_kwargs):
        attrs = body.spec.resource_attributes
        reviews.append((host, attrs.verb, attrs.resource))
        outcome = permissions.get(host)
        allowed = not (outcome == "denied" and attrs.verb == "patch" and attrs.resource == "deployments")
        return SimpleNamespace(
            status=None if outcome == "no-status" else SimpleNamespace(allowed=allowed, reason=API_SENTINEL)
        )

    with (
        patch.object(
            client,
            "CoreV1Api",
            side_effect=lambda api: SimpleNamespace(
                read_namespace=lambda *args, **kwargs: read_namespace(api.configuration.host, *args, **kwargs)
            ),
        ),
        patch.object(
            client,
            "AuthorizationV1Api",
            side_effect=lambda api: SimpleNamespace(
                create_self_subject_access_review=lambda *args, **kwargs: review(
                    api.configuration.host, *args, **kwargs
                )
            ),
        ),
    ):
        yield permissions, namespace_reads, reviews


def test_spoke_rbac_passes_and_names_unmapped_cluster(run_spoke_check, fake_api):
    run, private_dir = run_spoke_check
    _, namespace_reads, reviews = fake_api
    all_names = ("c1", "c2", "c3", "c4", "c5", "local-cluster")
    checked = ("c1", "c2", "c4", "c5")
    result = run(
        [_cluster(name, _url(name)) for name in all_names],
        [_context(name, _url(name)) for name in (*checked, "local-cluster")],
    )

    assert result == {
        "check": CHECK,
        "message": "validated on 4 managed cluster(s). Skipped (no kubeconfig context): c3",
        "passed": True,
        "critical": False,
    }
    assert set(namespace_reads) == {_url(name) for name in checked}
    assert sorted(host for host, _, _ in reviews) == sorted(_url(name) for name in checked for _ in range(6))
    assert not private_dir.exists()


@pytest.mark.parametrize(
    ("outcome", "reason"),
    [
        (404, "agent_namespace_missing"),
        (500, "http_500"),
        ("unreachable", "unreachable"),
        ("no-status", "review_failed"),
    ],
)
def test_spoke_rbac_api_failures_keep_fixed_reasons(run_spoke_check, fake_api, caplog, outcome, reason):
    caplog.set_level(logging.DEBUG)
    run, private_dir = run_spoke_check
    permissions, _, _ = fake_api
    permissions[_url("spoke")] = outcome
    result = run([_cluster("spoke", _url("spoke"))], [_context("spoke", _url("spoke"))])

    assert result["passed"] is False and result["critical"] is True
    assert result["message"] == f"not proven on 1 of 1 managed cluster(s): spoke ({reason})"
    assert API_SENTINEL not in caplog.text
    assert not private_dir.exists()


def test_spoke_rbac_aggregates_failed_spokes_and_checks_the_others(run_spoke_check, fake_api, caplog):
    caplog.set_level(logging.DEBUG)
    run, private_dir = run_spoke_check
    permissions, namespace_reads, reviews = fake_api
    permissions.update({_url("c1"): "denied", _url("c4"): 403})
    result = run(
        [_cluster(name, _url(name)) for name in ("c5", "c4", "c3", "c2", "c1")],
        [
            _context(name, _url(endpoint))
            for name, endpoint in (("ctx1", "c1"), ("a", "c2"), ("b", "c2"), ("ctx4", "c4"), ("ctx5", "c5"))
        ],
    )

    assert result == {
        "check": CHECK,
        "message": (
            "not proven on 3 of 5 managed cluster(s): c1 (permission_denied: patch apps/deployments); "
            f"c2 (context_ambiguous); c4 (agent_namespace_forbidden: get namespaces). {REMEDIATION}"
            " Skipped (no kubeconfig context): c3"
        ),
        "passed": False,
        "critical": True,
    }
    assert set(namespace_reads) == {_url(name) for name in ("c1", "c4", "c5")}
    assert {host for host, _, _ in reviews} == {_url("c1"), _url("c5")}
    assert API_SENTINEL not in caplog.text
    assert not private_dir.exists()


@pytest.mark.parametrize(
    ("cluster_url", "context_url", "user_fields", "reason"),
    [
        (None, _url("spoke"), None, "endpoint_unavailable"),
        ("not-a-url", _url("spoke"), None, "endpoint_malformed"),
        (_url("spoke"), _url("spoke", 443), None, "endpoint_mismatch_unverified"),
        (_url("spoke"), _url("spoke"), {"exec": {"command": API_SENTINEL}}, "exec_credential_unsupported"),
    ],
)
def test_spoke_rbac_refuses_unproven_context_before_probe(
    run_spoke_check, fake_api, caplog, cluster_url, context_url, user_fields, reason
):
    caplog.set_level(logging.DEBUG)
    run, private_dir = run_spoke_check
    _, namespace_reads, reviews = fake_api

    result = run([_cluster("spoke", cluster_url)], [_context("fixture-context", context_url, user_fields=user_fields)])

    assert result["passed"] is False and result["critical"] is True
    assert result["message"] == f"not proven on 1 of 1 managed cluster(s): spoke ({reason})"
    assert namespace_reads == reviews == []
    assert API_SENTINEL not in caplog.text
    assert "fixture-context" not in caplog.text
    assert not private_dir.exists()


def test_spoke_rbac_deadline_classifies_running_worker_before_waiting_for_cleanup(run_spoke_check, monkeypatch):
    from modules.preflight import managed_cluster_rbac

    run, private_dir = run_spoke_check
    started, release, finished = Event(), Event(), Event()

    def probe(*_args):
        started.set()
        if release.wait(timeout=5) and private_dir.is_dir():
            finished.set()
        return "validated", []

    def classify(futures, timeout):
        try:
            assert timeout == 0
            assert started.wait(timeout=5)
            return wait(futures, timeout=timeout)
        finally:
            release.set()

    monkeypatch.setattr(managed_cluster_rbac, "probe_managed_cluster_rbac", probe)
    monkeypatch.setattr(managed_cluster_rbac, "wait", classify)
    monkeypatch.setattr(managed_cluster_rbac, "KLUSTERLET_WORKER_TIMEOUT", 0)

    result = run([_cluster("spoke", _url("spoke"))], [_context("spoke", _url("spoke"))])

    assert result["passed"] is False and result["critical"] is True
    assert result["message"] == "not proven on 1 of 1 managed cluster(s): spoke (worker_timeout)"
    assert finished.is_set()
    assert not private_dir.exists()


def test_spoke_rbac_credential_cleanup_failure_is_critical(run_spoke_check, fake_api, monkeypatch):
    from modules.preflight import managed_cluster_rbac

    run, private_dir = run_spoke_check
    cleanup = Mock(side_effect=SnapshotError("credential_cleanup_failed"))
    monkeypatch.setattr(managed_cluster_rbac, "remove_private_dir", cleanup)

    result = run([_cluster("spoke", _url("spoke"))], [_context("spoke", _url("spoke"))])

    assert result["passed"] is False and result["critical"] is True
    assert "credential_cleanup_failed" in result["message"]
    cleanup.assert_called_once_with(str(private_dir))


def test_spoke_rbac_empty_inventory_does_not_create_credentials(run_spoke_check):
    run, private_dir = run_spoke_check
    result = run([], [])
    assert result["message"] == "validated on 0 managed cluster(s)"
    assert result["passed"] is True and result["critical"] is False
    assert not Path(private_dir).exists()


def test_spoke_rbac_restore_only_reports_no_inventory():
    from modules.preflight import ManagedClusterRbacValidator

    reporter = ValidationReporter()
    ManagedClusterRbacValidator(reporter).record_restore_only()
    assert reporter.results == [
        {"check": CHECK, "message": "not run in restore-only (no_inventory)", "passed": True, "critical": False}
    ]
