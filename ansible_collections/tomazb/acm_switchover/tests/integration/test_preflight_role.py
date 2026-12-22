"""Integration tests for the preflight role contract."""

from __future__ import annotations

import json
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from ssl import SSLContext
from threading import Thread

import pytest

BACKUP_LIST_PATH = "/apis/velero.io/v1/namespaces/open-cluster-management-backup/backups"
AGENT_NAMESPACE = "open-cluster-management-agent"
AGENT_NAMESPACE_PATH = f"/api/v1/namespaces/{AGENT_NAMESPACE}"
_STATUS_REASONS = {401: "Unauthorized", 403: "Forbidden", 500: "InternalError"}

ARGOCD_FAILURE_SENTINELS = (
    "nested-bearer-token",
    "api.nested-secret.example",
    "nested-production-context",
    "nested-system-admin",
    "INJECTED-NESTED-DISCOVERY-LINE",
    "\x1b",
    "arbitrary nested discovery detail",
)
ARGOCD_FAILURE_MESSAGE = (
    "Authorization: Bearer nested-bearer-token "
    "api=https://api.nested-secret.example:6443 "
    "context=nested-production-context user=nested-system-admin\n"
    "INJECTED-NESTED-DISCOVERY-LINE\x1b[31m arbitrary nested discovery detail"
)


class _FixtureKubernetesHandler(BaseHTTPRequestHandler):
    def log_message(self, _format, *_args):
        return

    def do_GET(self):
        path = self.path.split("?")[0]
        requests = getattr(self.server, "fixture_requests", None)
        if isinstance(requests, list):
            requests.append({"method": "GET", "path": path})
        if path == "/api/v1":
            advertise_namespace = getattr(
                self.server,
                "fixture_advertise_namespace",
                True,
            )
            self._write_json(
                {
                    "kind": "APIResourceList",
                    "groupVersion": "v1",
                    "resources": (
                        [
                            {
                                "name": "namespaces",
                                "singularName": "",
                                "namespaced": False,
                                "kind": "Namespace",
                                "verbs": ["get", "list"],
                            }
                        ]
                        if advertise_namespace
                        else []
                    ),
                }
            )
            return
        if path == "/api/v1/namespaces/default":
            status = getattr(
                self.server,
                "fixture_default_namespace_status",
                200,
            )
            payload = getattr(
                self.server,
                "fixture_default_namespace_body",
                None,
            )
            if payload is None:
                payload = {
                    "apiVersion": "v1",
                    "kind": "Namespace",
                    "metadata": {"name": "default"},
                }
            self._write_json(payload, status=status)
            return
        if path == AGENT_NAMESPACE_PATH:
            # A spoke's managed-cluster agent namespace. None keeps the generic 404 below.
            agent_status = getattr(self.server, "fixture_agent_namespace_status", None)
            if agent_status == 200:
                self._write_json({"apiVersion": "v1", "kind": "Namespace", "metadata": {"name": AGENT_NAMESPACE}})
                return
            if agent_status in _STATUS_REASONS:
                reason = _STATUS_REASONS[agent_status]
                self._write_json(
                    {
                        "kind": "Status",
                        "apiVersion": "v1",
                        "status": "Failure",
                        "message": f"fixture {reason.lower()} namespace read",
                        "reason": reason,
                        "code": agent_status,
                    },
                    status=agent_status,
                )
                return
        api_groups = [
            {
                "name": "authorization.k8s.io",
                "versions": [
                    {
                        "groupVersion": "authorization.k8s.io/v1",
                        "version": "v1",
                    }
                ],
                "preferredVersion": {
                    "groupVersion": "authorization.k8s.io/v1",
                    "version": "v1",
                },
            }
        ]
        responses = {
            "/version": {
                "major": "1",
                "minor": "28",
                "gitVersion": "v1.28.0",
            },
            "/api": {
                "kind": "APIVersions",
                "versions": ["v1"],
                "serverAddressByClientCIDRs": [],
            },
            "/apis": {
                "kind": "APIGroupList",
                "groups": api_groups,
            },
            "/apis/authorization.k8s.io/v1": {
                "kind": "APIResourceList",
                "groupVersion": "authorization.k8s.io/v1",
                "resources": [
                    {
                        "name": "selfsubjectaccessreviews",
                        "singularName": "",
                        "namespaced": False,
                        "kind": "SelfSubjectAccessReview",
                        "verbs": ["create"],
                    }
                ],
            },
        }
        backup_lists = getattr(self.server, "fixture_backup_lists", None)
        if backup_lists is not None:
            api_groups.append(
                {
                    "name": "velero.io",
                    "versions": [{"groupVersion": "velero.io/v1", "version": "v1"}],
                    "preferredVersion": {"groupVersion": "velero.io/v1", "version": "v1"},
                }
            )
            responses["/apis/velero.io/v1"] = {
                "kind": "APIResourceList",
                "groupVersion": "velero.io/v1",
                "resources": [
                    {
                        "name": "backups",
                        "singularName": "backup",
                        "namespaced": True,
                        "kind": "Backup",
                        "verbs": ["list"],
                    },
                ],
            }
            if path == BACKUP_LIST_PATH and backup_lists:
                self._write_json(
                    {
                        "apiVersion": "velero.io/v1",
                        "kind": "BackupList",
                        "metadata": {"resourceVersion": "1"},
                        "items": backup_lists.pop(0),
                    }
                )
                return
        payload = responses.get(path)
        if payload is None:
            self.send_response(404)
            self.end_headers()
            return
        self._write_json(payload)

    def do_POST(self):
        if self.path != "/apis/authorization.k8s.io/v1/selfsubjectaccessreviews":
            self.send_response(404)
            self.end_headers()
            return
        content_length = int(self.headers.get("Content-Length", "0"))
        body = json.loads(self.rfile.read(content_length).decode("utf-8")) if content_length else {}
        spec = body.get("spec") or {}
        attrs = spec.get("resourceAttributes") or {}
        ssar_requests = getattr(self.server, "fixture_ssar_requests", None)
        if isinstance(ssar_requests, list):
            ssar_requests.append(attrs)
        ssar_handler = getattr(self.server, "fixture_ssar_handler", None)
        if ssar_handler is not None:
            allowed, reason = ssar_handler(attrs)
        else:
            allowed, reason = False, "fixture denied permission"
        status_payload = {"allowed": allowed}
        if not allowed and reason:
            status_payload["reason"] = reason
        self._write_json(
            {
                "apiVersion": "authorization.k8s.io/v1",
                "kind": "SelfSubjectAccessReview",
                "metadata": {"name": "fixture-ssar"},
                "spec": spec,
                "status": status_payload,
            },
            status=201,
        )

    def _write_json(self, payload, status=200):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class _ConnectivityHTTPServer(ThreadingHTTPServer):
    fixture_default_namespace_status: int
    fixture_default_namespace_body: dict | None
    fixture_advertise_namespace: bool
    fixture_requests: list[dict[str, str]]
    fixture_backup_lists: list[list[dict]] | None
    fixture_ssar_requests: list[dict]
    fixture_ssar_handler: Callable[[dict], tuple[bool, str | None]] | None
    fixture_agent_namespace_status: int | None


class _ConnectivityAPIServer:
    def __init__(
        self,
        *,
        status: int = 200,
        body: dict | None = None,
        advertise_namespace: bool = True,
        backup_lists: list[list[dict]] | None = None,
        ssar_handler=None,
        agent_namespace_status: int | None = None,
        tls_context: SSLContext | None = None,
    ):
        self._server = _ConnectivityHTTPServer(
            ("127.0.0.1", 0),
            _FixtureKubernetesHandler,
        )
        self._server.fixture_default_namespace_status = status
        self._server.fixture_default_namespace_body = body
        self._server.fixture_advertise_namespace = advertise_namespace
        self._server.fixture_requests = []
        self._server.fixture_backup_lists = backup_lists
        self._server.fixture_ssar_requests = []
        self._server.fixture_ssar_handler = ssar_handler
        self._server.fixture_agent_namespace_status = agent_namespace_status
        self._scheme = "https" if tls_context else "http"
        if tls_context:
            self._server.socket = tls_context.wrap_socket(self._server.socket, server_side=True)
        self._thread = Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()

    @property
    def url(self) -> str:
        return f"{self._scheme}://127.0.0.1:{self._server.server_port}"

    @property
    def requests(self) -> list[dict[str, str]]:
        return list(self._server.fixture_requests)

    @property
    def ssar_requests(self) -> list[dict]:
        return list(self._server.fixture_ssar_requests)

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()
        self._thread.join(timeout=5)


class _ArgoFailureKubernetesHandler(_FixtureKubernetesHandler):
    def do_GET(self):
        path = self.path.split("?")[0]
        if path == "/apis":
            self._write_json(
                {
                    "kind": "APIGroupList",
                    "groups": [
                        {
                            "name": "argoproj.io",
                            "versions": [
                                {
                                    "groupVersion": "argoproj.io/v1alpha1",
                                    "version": "v1alpha1",
                                }
                            ],
                            "preferredVersion": {
                                "groupVersion": "argoproj.io/v1alpha1",
                                "version": "v1alpha1",
                            },
                        }
                    ],
                }
            )
            return
        if path == "/apis/argoproj.io/v1alpha1":
            self._write_json(
                {
                    "kind": "APIResourceList",
                    "groupVersion": "argoproj.io/v1alpha1",
                    "resources": [
                        {
                            "name": "applications",
                            "singularName": "application",
                            "namespaced": True,
                            "kind": "Application",
                            "verbs": ["get", "list"],
                        }
                    ],
                }
            )
            return
        if path == "/apis/argoproj.io/v1alpha1/applications":
            self._write_json(
                {
                    "apiVersion": "v1",
                    "kind": "Status",
                    "status": "Failure",
                    "message": ARGOCD_FAILURE_MESSAGE,
                    "reason": "Forbidden",
                    "code": 403,
                },
                status=403,
            )
            return
        super().do_GET()


@pytest.fixture
def fixture_kubernetes_api_server():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _FixtureKubernetesHandler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


@pytest.fixture
def fixture_argocd_failure_api_server():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _ArgoFailureKubernetesHandler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


@pytest.fixture
def connectivity_api_factory():
    servers: list[_ConnectivityAPIServer] = []

    def _create(**kwargs) -> _ConnectivityAPIServer:
        server = _ConnectivityAPIServer(**kwargs)
        servers.append(server)
        return server

    try:
        yield _create
    finally:
        for server in servers:
            server.close()


def test_preflight_input_failure_writes_report_and_fails(run_preflight_fixture):
    completed, report = run_preflight_fixture("input_failure.yml")
    assert completed.returncode != 0
    assert report["phase"] == "preflight"
    assert report["status"] == "fail"
    assert any(item["id"] == "preflight-input-secondary-context" for item in report["results"])


def test_preflight_success_fixture_passes(
    run_preflight_fixture,
    fixture_kubernetes_api_server,
):
    completed, report = run_preflight_fixture(
        "passive_success.yml",
        overrides={
            "acm_switchover_test_overrides": {
                "fixture_kubeconfig_server": fixture_kubernetes_api_server,
            },
        },
    )
    assert completed.returncode == 0
    assert report["status"] == "pass"
    assert any(item["id"] == "preflight-version-compatibility" for item in report["results"])


def _velero_backup(name: str, phase: str | None) -> dict:
    backup = {"apiVersion": "velero.io/v1", "kind": "Backup", "metadata": {"name": name}}
    if phase is not None:  # None: Velero has not written a status yet
        backup["status"] = {"phase": phase}
    return backup


@pytest.mark.parametrize("playbook", ["switchover", "restore_only"])
@pytest.mark.parametrize(
    ("backup_lists", "expected_count", "expected_name", "expected_phase"),
    [
        pytest.param([[_velero_backup("discovered", "Completed")]], 1, "discovered", "Completed", id="settled"),
        pytest.param(
            [
                [_velero_backup("discovered", "InProgress")],
                [_velero_backup("waited", "Completed")],
                [_velero_backup("refreshed", "Completed")],
            ],
            1,
            "refreshed",
            "Completed",
            id="refresh",
        ),
        pytest.param(
            [
                [_velero_backup("discovered", "InProgress")],
                [_velero_backup("waited", "InProgress")],
                [_velero_backup("waited", "Completed")],
                [_velero_backup("still-running", "InProgress")],
            ],
            1,
            "still-running",
            "InProgress",
            id="stuck",
        ),
        pytest.param(
            [
                [_velero_backup("discovered", "Queued")],
                [_velero_backup("waited", "Completed")],
                [_velero_backup("refreshed", "Completed")],
            ],
            1,
            "refreshed",
            "Completed",
            id="queued-refresh",
        ),
        pytest.param(
            [
                [_velero_backup("discovered", "Queued")],
                [_velero_backup("waited", "Queued")],
                [_velero_backup("waited", "Completed")],
                [_velero_backup("still-running", "ReadyToStart")],
            ],
            1,
            "still-running",
            "ReadyToStart",
            id="queued-stuck",
        ),
        pytest.param(
            [
                [_velero_backup("discovered", "Queued")],
                [_velero_backup("waited", "Queued"), _velero_backup("phaseless", None)],
                [_velero_backup("waited", "Completed"), _velero_backup("phaseless", None)],
                [_velero_backup("phaseless", None), _velero_backup("refreshed", "Completed")],
            ],
            2,
            "phaseless",
            "missing",
            id="queued-beside-phaseless",
        ),
        pytest.param(
            [
                [_velero_backup("discovered", "InProgress")],
                [_velero_backup("waited", "Completed")],
                [],
            ],
            0,
            None,
            "missing",
            id="removed",
        ),
    ],
)
def test_preflight_uses_active_velero_backup_inventory(
    run_preflight_fixture,
    connectivity_api_factory,
    playbook,
    backup_lists,
    expected_count,
    expected_name,
    expected_phase,
):
    restore_only = playbook == "restore_only"
    hub = "secondary" if restore_only else "primary"
    active = connectivity_api_factory(backup_lists=list(backup_lists))
    inactive = connectivity_api_factory()
    completed, report = run_preflight_fixture(
        "passive_success.yml",
        overrides={
            "acm_switchover_hubs": {"primary": {"context": "", "kubeconfig": ""}} if restore_only else {},
            "acm_switchover_features": {"skip_gitops_check": True},
            "acm_switchover_operation": {"method": "full", "old_hub_action": "none"},
            "acm_switchover_backup_wait_retries": 1,
            "acm_switchover_backup_wait_delay": 0,
            "acm_switchover_test_overrides": {
                "fixture_kubeconfig_servers": {
                    "primary": inactive.url if restore_only else active.url,
                    "secondary": active.url if restore_only else inactive.url,
                },
            },
        },
        playbook=playbook,
        discover_backups_on=hub,
    )

    assert report, completed.stdout + completed.stderr
    expected_get = {"method": "GET", "path": BACKUP_LIST_PATH}
    assert active.requests.count(expected_get) == len(backup_lists)
    assert expected_get not in inactive.requests

    results = {item["id"]: item for item in report["results"]}
    suffix = "-restore-only" if restore_only else ""
    inactive_suffix = "" if restore_only else "-restore-only"
    artifact = results[f"preflight-backup-latest{suffix}"]
    completion = results[f"preflight-backup-latest-completed{suffix}"]
    assert artifact["details"]["backup_count"] == expected_count
    assert artifact["status"] == ("pass" if expected_count else "fail")
    assert completion["details"] == {"backup_name": expected_name, "phase": expected_phase}
    expected_status = "pass" if expected_phase == "Completed" else "fail"
    assert completion["status"] == expected_status
    # These synthetic inventories exercise the legacy progress and latest-Backup checks.
    # A restore-only run also needs a complete destination set for activation.
    eligibility = results["preflight-activation-backup-eligibility"]
    assert eligibility["status"] == ("fail" if restore_only else "pass")
    overall_status = "fail" if restore_only else expected_status
    assert report["status"] == overall_status
    assert (completed.returncode == 0) == (overall_status == "pass"), completed.stdout + completed.stderr
    assert f"preflight-backup-latest{inactive_suffix}" not in results

    progress = results.get(f"preflight-backup-in-progress-after-wait{suffix}")
    if expected_phase in ("InProgress", "ReadyToStart"):
        assert progress["severity"] == "critical"
        assert progress["status"] == "fail"
        assert progress["details"] == {"backup_names": ["still-running"], "attempts": 2}
    else:
        assert progress is None


def _connectivity_results(report: dict) -> dict[str, dict]:
    return {
        item["id"]: item
        for item in report["results"]
        if item["id"].startswith("preflight-kubeconfig-") and item["id"].endswith("-connectivity")
    }


@pytest.mark.parametrize("failed_hub", ["primary", "secondary"])
def test_connectivity_bad_request_fails_only_the_intended_hub_and_reaches_report(
    run_preflight_fixture,
    connectivity_api_factory,
    failed_hub,
):
    primary = connectivity_api_factory(
        status=400 if failed_hub == "primary" else 200,
        body=(
            {
                "apiVersion": "v1",
                "kind": "Status",
                "status": "Failure",
                "reason": "BadRequest",
                "message": "fixture bad request",
                "code": 400,
            }
            if failed_hub == "primary"
            else None
        ),
    )
    secondary = connectivity_api_factory(
        status=400 if failed_hub == "secondary" else 200,
        body=(
            {
                "apiVersion": "v1",
                "kind": "Status",
                "status": "Failure",
                "reason": "BadRequest",
                "message": "fixture bad request",
                "code": 400,
            }
            if failed_hub == "secondary"
            else None
        ),
    )
    completed, report = run_preflight_fixture(
        "passive_success.yml",
        overrides={
            "acm_switchover_test_overrides": {
                "fixture_kubeconfig_servers": {
                    "primary": primary.url,
                    "secondary": secondary.url,
                },
            },
        },
    )

    assert completed.returncode != 0
    assert report["status"] == "fail"
    connectivity = _connectivity_results(report)
    assert connectivity[f"preflight-kubeconfig-{failed_hub}-connectivity"]["status"] == "fail"
    passing_hub = "secondary" if failed_hub == "primary" else "primary"
    assert connectivity[f"preflight-kubeconfig-{passing_hub}-connectivity"]["status"] == "pass"
    assert "See the structured preflight report artifact for details." in (completed.stdout + completed.stderr)


def test_connectivity_forbidden_is_sanitized_in_callback_and_report(
    run_preflight_fixture,
    connectivity_api_factory,
):
    sentinel = "R302-SENTINEL-HTTP-BODY"
    primary = connectivity_api_factory(
        status=403,
        body={
            "apiVersion": "v1",
            "kind": "Status",
            "status": "Failure",
            "reason": "Forbidden",
            "message": f"token={sentinel}",
            "code": 403,
        },
    )
    secondary = connectivity_api_factory()
    completed, report = run_preflight_fixture(
        "passive_success.yml",
        overrides={
            "acm_switchover_test_overrides": {
                "fixture_kubeconfig_servers": {
                    "primary": primary.url,
                    "secondary": secondary.url,
                },
            },
        },
    )

    output = completed.stdout + completed.stderr
    assert completed.returncode != 0
    assert _connectivity_results(report)["preflight-kubeconfig-primary-connectivity"]["status"] == "fail"
    assert sentinel not in output
    assert sentinel not in json.dumps(report)


@pytest.mark.parametrize(
    "primary_kwargs",
    [
        {"status": 404},
        {"advertise_namespace": False},
        {
            "body": {
                "apiVersion": "v1",
                "kind": "Namespace",
                "metadata": {"name": "wrong-name"},
            }
        },
        {
            "body": {
                "apiVersion": "v1",
                "kind": "ConfigMap",
                "metadata": {"name": "default"},
            }
        },
        {
            "body": {
                "apiVersion": "v1",
                "kind": "NamespaceList",
                "items": [
                    {
                        "apiVersion": "v1",
                        "kind": "Namespace",
                        "metadata": {"name": "default"},
                    },
                    {
                        "apiVersion": "v1",
                        "kind": "Namespace",
                        "metadata": {"name": "extra"},
                    },
                ],
            }
        },
    ],
    ids=[
        "not-found",
        "api-unmappable",
        "wrong-name",
        "wrong-kind",
        "wrong-cardinality",
    ],
)
def test_connectivity_rejects_missing_or_wrong_namespace_evidence(
    run_preflight_fixture,
    connectivity_api_factory,
    primary_kwargs,
):
    primary = connectivity_api_factory(**primary_kwargs)
    secondary = connectivity_api_factory()
    completed, report = run_preflight_fixture(
        "passive_success.yml",
        overrides={
            "acm_switchover_test_overrides": {
                "fixture_kubeconfig_servers": {
                    "primary": primary.url,
                    "secondary": secondary.url,
                },
            },
        },
    )

    assert completed.returncode != 0
    connectivity = _connectivity_results(report)
    assert connectivity["preflight-kubeconfig-primary-connectivity"]["status"] == "fail"
    assert connectivity["preflight-kubeconfig-secondary-connectivity"]["status"] == "pass"


def test_preflight_version_mismatch_fails(run_preflight_fixture):
    completed, report = run_preflight_fixture("version_mismatch.yml")
    assert completed.returncode != 0
    assert report["status"] == "fail"
    assert any(
        item["id"] == "preflight-version-compatibility" and item["status"] == "fail" for item in report["results"]
    )


def _mch_override(version: str) -> dict:
    mch = {"resources": [{"metadata": {"name": "multiclusterhub"}, "status": {"currentVersion": version}}]}
    return {"acm_primary_mch_info": mch, "acm_secondary_mch_info": mch}


def _contract_results(report: dict) -> dict[str, dict]:
    return {
        item["id"]: item for item in report["results"] if item["id"].startswith("preflight-acm-controller-contract-")
    }


# "2" has no minor, so it does not parse. A version with non-numeric parts is not used here:
# validate_auto_import.yml's version test aborts on it before the report is written.
@pytest.mark.parametrize(
    "version",
    ["5.1.0", "2.13.7", "2.12.9", "2.11.3", "2"],
    ids=["acm-5.1", "acm-2.13", "acm-2.12", "acm-2.11", "unparseable"],
)
def test_preflight_refuses_an_acm_minor_without_a_pinned_controller_contract(
    run_preflight_fixture,
    fixture_kubernetes_api_server,
    version,
):
    """#418: fixture-backed, validate mode: the refusal fails preflight and the report carries its code.

    A fresh run stops at this result (static pins in tests/unit/test_preflight_acm_minor_contract.py);
    a resumed run or a direct primary_prep entry is refused by primary_prep's own entry gate, run in
    execute mode against fake hubs in test_acm_minor_contract_gate_runtime.py.
    """
    completed, report = run_preflight_fixture(
        "passive_success.yml",
        overrides={
            "acm_switchover_test_overrides": {"fixture_kubeconfig_server": fixture_kubernetes_api_server},
            **_mch_override(version),
        },
    )

    assert completed.returncode != 0
    assert report["status"] == "fail"
    contract = _contract_results(report)
    assert set(contract) == {"preflight-acm-controller-contract-primary", "preflight-acm-controller-contract-secondary"}
    for item in contract.values():
        assert item["severity"] == "critical" and item["status"] == "fail"
        assert item["details"]["code"] == "unknown_acm_minor"
        assert item["message"].startswith("unknown_acm_minor: ")
    # No other critical check fails. Warnings stay out: preflight-tooling-cluster-cli warns when no
    # oc/kubectl is on PATH, which depends on the runner, not on the contract.
    failed = {
        item["id"]
        for item in report["results"]
        if item["severity"] == "critical" and item["status"] in ("fail", "error")
    }
    assert failed == set(contract)


def test_preflight_refuses_a_second_multiclusterhub_instead_of_reading_the_first(
    run_preflight_fixture,
    fixture_kubernetes_api_server,
):
    """#418 review round 1: the first MultiClusterHub is accepted, the second is on 5.1.0."""
    secondary = {
        "resources": [
            {"metadata": {"name": "multiclusterhub"}, "status": {"currentVersion": "2.14.2"}},
            {"metadata": {"name": "other-hub"}, "status": {"currentVersion": "5.1.0"}},
        ]
    }
    completed, report = run_preflight_fixture(
        "passive_success.yml",
        overrides={
            "acm_switchover_test_overrides": {"fixture_kubeconfig_server": fixture_kubernetes_api_server},
            "acm_secondary_mch_info": secondary,
        },
    )

    assert completed.returncode != 0
    assert report["status"] == "fail"
    contract = _contract_results(report)
    secondary_result = contract["preflight-acm-controller-contract-secondary"]
    assert secondary_result["severity"] == "critical" and secondary_result["status"] == "fail"
    assert secondary_result["details"]["code"] == "multiclusterhub_not_unique"
    assert "found 2" in secondary_result["message"]
    assert contract["preflight-acm-controller-contract-primary"]["status"] == "pass"


def test_preflight_rejects_multiple_backup_schedules_even_when_msa_enabled(
    run_preflight_fixture,
    fixture_kubernetes_api_server,
):
    """#478: Collection preflight must fail closed when >1 BackupSchedule exists."""
    completed, report = run_preflight_fixture(
        "passive_success.yml",
        overrides={
            "acm_switchover_test_overrides": {"fixture_kubeconfig_server": fixture_kubernetes_api_server},
            "acm_primary_backup_schedules_info": {
                "resources": [
                    {"metadata": {"name": "schedule-b"}, "spec": {"useManagedServiceAccount": True}},
                    {"metadata": {"name": "schedule-a"}, "spec": {"useManagedServiceAccount": True}},
                ]
            },
        },
    )

    assert completed.returncode != 0
    assert report["status"] == "fail"
    by_id = {item["id"]: item for item in report["results"]}
    presence = by_id["preflight-backup-schedule"]
    msa = by_id["preflight-backup-schedule-use-managed-service-account"]

    assert presence["severity"] == "critical"
    assert presence["status"] == "fail"
    assert "schedule-a, schedule-b" in presence["message"]
    assert "refusing to choose one automatically" in presence["message"]
    assert presence["details"]["schedule_count"] == 2
    assert presence["details"]["schedule_names"] == ["schedule-a", "schedule-b"]

    assert msa["severity"] == "critical"
    assert msa["status"] == "fail"
    assert "multiple BackupSchedule resources found" in msa["message"]
    assert msa["details"]["schedule_count"] == 2
    assert msa["details"]["useManagedServiceAccount"] is None


def test_preflight_missing_backup_schedule_preserves_false_msa_detail(
    run_preflight_fixture,
    fixture_kubernetes_api_server,
):
    """#478: Zero BackupSchedules must preserve useManagedServiceAccount=False (None is only for >1)."""
    completed, report = run_preflight_fixture(
        "passive_success.yml",
        overrides={
            "acm_switchover_test_overrides": {"fixture_kubeconfig_server": fixture_kubernetes_api_server},
            "acm_primary_backup_schedules_info": {"resources": []},
        },
    )

    assert completed.returncode != 0
    assert report["status"] == "fail"
    by_id = {item["id"]: item for item in report["results"]}
    presence = by_id["preflight-backup-schedule"]
    msa = by_id["preflight-backup-schedule-use-managed-service-account"]

    assert presence["severity"] == "critical"
    assert presence["status"] == "fail"
    assert "missing" in presence["message"]
    assert presence["details"]["schedule_count"] == 0
    assert presence["details"]["schedule_names"] == []

    assert msa["severity"] == "critical"
    assert msa["status"] == "fail"
    assert "not enabled" in msa["message"]
    assert msa["details"]["schedule_count"] == 0
    assert msa["details"]["useManagedServiceAccount"] is False


def test_preflight_accepts_an_acm_minor_with_a_pinned_controller_contract(
    run_preflight_fixture,
    fixture_kubernetes_api_server,
):
    completed, report = run_preflight_fixture(
        "passive_success.yml",
        overrides={"acm_switchover_test_overrides": {"fixture_kubeconfig_server": fixture_kubernetes_api_server}},
    )

    assert completed.returncode == 0
    contract = _contract_results(report)
    assert set(contract) == {"preflight-acm-controller-contract-primary", "preflight-acm-controller-contract-secondary"}
    for item in contract.values():
        assert item["status"] == "pass" and item["details"]["code"] is None
        assert item["details"]["acm_minor"] == "2.14"
        assert item["details"]["controller_contract"] == "legacy_2_12_2_16"


def test_preflight_backup_failure_is_reported(run_preflight_fixture):
    completed, report = run_preflight_fixture("backup_failure.yml")
    assert completed.returncode != 0
    assert report["status"] == "fail"
    result_ids = {item["id"] for item in report["results"]}
    assert "preflight-backup-latest" in result_ids
    assert "preflight-backup-schedule" in result_ids
    assert "preflight-backup-storage-location-primary" in result_ids
    assert "preflight-backup-storage-location-secondary" in result_ids
    assert "preflight-passive-restore-secondary" in result_ids
    assert "preflight-clusterdeployments" in result_ids
    assert "preflight-managed-cluster-backups" in result_ids


def test_preflight_rbac_failure_still_reports_backup_findings(
    run_preflight_fixture,
    fixture_kubernetes_api_server,
):
    completed, report = run_preflight_fixture(
        "rbac_and_backup_failure.yml",
        overrides={
            "acm_switchover_test_overrides": {
                "fixture_kubeconfig_server": fixture_kubernetes_api_server,
            },
        },
    )
    assert completed.returncode != 0
    assert report, completed.stdout + completed.stderr
    assert report["status"] == "fail"
    results_by_id = {item["id"]: item for item in report["results"]}
    assert results_by_id["preflight-rbac-primary"]["status"] == "fail"
    assert results_by_id["preflight-rbac-secondary"]["status"] == "fail"
    assert results_by_id["preflight-backup-latest"]["status"] == "fail"
    assert results_by_id["preflight-backup-schedule"]["status"] == "fail"
    assert results_by_id["preflight-backup-storage-location-primary"]["status"] == "fail"
    assert results_by_id["preflight-passive-restore-secondary"]["status"] == "fail"


def test_restore_only_rbac_with_secondary_only_hub_reports_secondary_validation(
    run_preflight_fixture,
    fixture_kubernetes_api_server,
):
    completed, report = run_preflight_fixture(
        "restore_only_rbac_secondary_only.yml",
        overrides={
            "acm_switchover_test_overrides": {
                "fixture_kubeconfig_server": fixture_kubernetes_api_server,
            },
        },
    )
    assert completed.returncode != 0
    assert report, completed.stdout + completed.stderr
    results_by_id = {item["id"]: item for item in report["results"]}
    assert "preflight-rbac-primary" not in results_by_id
    assert results_by_id["preflight-rbac-secondary"]["status"] == "fail"
    assert "preflight-kubeconfig-primary-connectivity" not in results_by_id
    assert results_by_id["preflight-kubeconfig-secondary-connectivity"]["status"] == "pass"


def test_preflight_refuses_partly_supplied_settings_naming_every_missing_key(
    run_preflight_fixture,
):
    # #630: the fixture supplies operation and features in part and the runner supplies an
    # execution dictionary holding only report_dir. Each is refused before the first read,
    # with every missing key named, instead of being read as if the gaps held defaults.
    completed, report = run_preflight_fixture("partial_settings.yml")
    output = completed.stdout + completed.stderr

    assert completed.returncode != 0
    assert (
        "acm_switchover_operation is missing restore_only, old_hub_action, min_managed_clusters, "
        "skip_managed_cluster_expectations, managed_cluster_expectation_waiver.scope,"
    ) in output
    assert "acm_switchover_features is missing manage_auto_import_strategy, token_expiry_warning_hours," in output
    assert "acm_switchover_execution is missing mode, verbose, force, checkpoint.enabled," in output
    assert "Unable to verify the primary hub physical identity" not in output
    assert report == {}


def test_preflight_invalid_report_dir_fails_without_writing_report(
    run_preflight_fixture,
):
    completed, report = run_preflight_fixture("invalid_report_dir.yml")
    assert completed.returncode != 0
    assert report == {}
    assert "Path traversal attempt" in completed.stdout or "Path traversal attempt" in completed.stderr


def test_preflight_nested_argocd_failure_is_callback_safe_and_advisory(
    run_preflight_fixture,
    fixture_argocd_failure_api_server,
):
    completed, report = run_preflight_fixture(
        "passive_success.yml",
        overrides={
            "acm_switchover_test_overrides": {
                "fixture_kubeconfig_server": fixture_argocd_failure_api_server,
            },
        },
    )

    output = completed.stdout + completed.stderr
    assert completed.returncode == 0, output
    assert report["status"] == "pass"
    assert "[primary] Unable to complete Argo CD check" in output
    assert "[secondary] Unable to complete Argo CD check" in output
    assert not any(
        sentinel in output for sentinel in ARGOCD_FAILURE_SENTINELS
    ), "callback output disclosed protected sentinel data"


def test_strict_argocd_discovery_failure_is_callback_safe_and_fails(
    run_argocd_discovery_fixture,
    fixture_argocd_failure_api_server,
):
    completed = run_argocd_discovery_fixture(
        server=fixture_argocd_failure_api_server,
        advisory=False,
    )

    output = completed.stdout + completed.stderr
    assert completed.returncode != 0
    assert "Argo CD discovery failed; verify controller access and input, then retry." in output
    assert not any(
        sentinel in output for sentinel in ARGOCD_FAILURE_SENTINELS
    ), "callback output disclosed protected sentinel data"


@pytest.mark.parametrize(
    ("advisory", "expected_returncode", "expected_status"),
    [
        (True, 0, "error"),
        (False, 2, None),
    ],
)
def test_mock_filter_failure_preserves_advisory_and_strict_semantics(
    run_argocd_discovery_fixture,
    advisory,
    expected_returncode,
    expected_status,
):
    completed = run_argocd_discovery_fixture(
        advisory=advisory,
        mock_apps=[
            # Not a mapping, so the filter fails. A malformed status.resources entry is judged, not
            # a failure (#638).
            {"metadata": "Bearer mock-filter-secret\n\x1b[31m", "status": {"resources": []}}
        ],
    )

    output = completed.stdout + completed.stderr
    assert completed.returncode == expected_returncode, output
    assert "mock-filter-secret" not in output
    assert "\x1b" not in output
    if expected_status is None:
        assert "Argo CD discovery failed; verify controller access and input, then retry." in output
    else:
        assert f"DISCOVERY_STATUS={expected_status} COUNT=0" in output
        assert "changed=0" in output


@pytest.mark.parametrize("check_mode", [False, True])
def test_argocd_discovery_success_preserves_facts_without_changed_reporting(
    run_argocd_discovery_fixture,
    check_mode,
):
    completed = run_argocd_discovery_fixture(
        advisory=True,
        mock_apps=[
            {
                "metadata": {
                    "namespace": "openshift-gitops",
                    "name": "acm-policy",
                },
                "spec": {"syncPolicy": {"automated": {"prune": True}}},
                "status": {
                    "resources": [
                        {
                            "kind": "Policy",
                            "namespace": "open-cluster-management",
                        }
                    ]
                },
            }
        ],
        check_mode=check_mode,
    )

    output = completed.stdout + completed.stderr
    assert completed.returncode == 0, output
    assert "DISCOVERY_STATUS=ok COUNT=1" in output
    assert "changed=0" in output


def test_preflight_requires_the_sync_flag_even_with_the_conventional_fallback(
    run_preflight_fixture,
    fixture_kubernetes_api_server,
):
    """Review finding 6: activation discovers only syncRestoreWithNewBackups: true Restores,
    as the Python preflight requires, so preflight refuses a conventionally named one."""
    completed, report = run_preflight_fixture(
        "passive_success.yml",
        overrides={
            "acm_switchover_test_overrides": {"fixture_kubeconfig_server": fixture_kubernetes_api_server},
            "acm_switchover_operation": {"allow_conventional_passive_restore_fallback": True},
            "acm_secondary_restore_info": {
                "resources": [
                    {"metadata": {"name": "restore-acm-passive-sync"}, "spec": {}, "status": {"phase": "Enabled"}}
                ]
            },
        },
    )
    assert completed.returncode != 0
    (result,) = [item for item in report["results"] if item["id"] == "preflight-passive-restore-secondary"]
    assert result["status"] == "fail"
    assert result["message"] == "secondary hub has no sync-enabled passive restore"


@pytest.mark.parametrize(
    ("mc_read", "code"),
    [
        pytest.param(
            {"read_status": "error", "resources": [], "resource_version": None}, "inventory_unreadable", id="unreadable"
        ),
        pytest.param(
            {"read_status": "kind_not_served", "resources": [], "resource_version": None},
            "inventory_unreadable",
            id="api-not-served",
        ),
        pytest.param(
            {"read_status": "ok", "resources": [{"metadata": {}}], "resource_version": "1"},
            "malformed_inventory",
            id="nameless-member",
        ),
    ],
)
def test_an_unprovable_primary_inventory_fails_preflight_instead_of_deriving_zero(
    run_preflight_fixture,
    fixture_kubernetes_api_server,
    mc_read,
    code,
):
    """#340 E1: the derivation refuses a read that does not prove a complete inventory."""
    completed, report = run_preflight_fixture(
        "passive_success.yml",
        overrides={
            "acm_switchover_test_overrides": {
                "fixture_kubeconfig_server": fixture_kubernetes_api_server,
                "migration_reads": {"primary_managedclusters": mc_read},
            },
        },
    )
    assert completed.returncode != 0
    assert report["status"] == "fail"
    (result,) = [item for item in report["results"] if item["id"] == "preflight-managed-cluster-inventory"]
    assert result["status"] == "fail" and result["severity"] == "critical"
    assert code in result["message"]
    results = {item["id"]: item for item in report["results"]}
    for check_id in (
        "preflight-managed-clusters-backup-completed",
        "preflight-managed-clusters-after-latest-backup",
    ):
        check = results[check_id]
        assert check["status"] == "error" and check["severity"] == "critical"
        assert check["details"]["code"] == code
        assert "re-run preflight" in check["recommended_action"]


def test_a_complete_primary_inventory_derives_the_expectation_in_preflight(
    run_preflight_fixture,
    fixture_kubernetes_api_server,
):
    completed, report = run_preflight_fixture(
        "passive_success.yml",
        overrides={
            "acm_switchover_test_overrides": {
                "fixture_kubeconfig_server": fixture_kubernetes_api_server,
                "migration_reads": {
                    "primary_managedclusters": {
                        "read_status": "ok",
                        "resources": [{"metadata": {"name": "cluster-a"}}, {"metadata": {"name": "local-cluster"}}],
                        "resource_version": "1",
                    }
                },
            },
        },
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
    (result,) = [item for item in report["results"] if item["id"] == "preflight-managed-cluster-inventory"]
    assert result["status"] == "pass"
    assert result["details"] == {"expected_managed_cluster_names": ["cluster-a"], "expected_managed_cluster_count": 1}
    results = {item["id"]: item for item in report["results"]}
    for check_id in (
        "preflight-managed-clusters-backup-completed",
        "preflight-managed-clusters-after-latest-backup",
    ):
        assert results[check_id]["status"] == "pass"


def _is_observability_ssar(attrs: dict) -> bool:
    return (
        attrs.get("namespace") == "open-cluster-management-observability"
        or attrs.get("group") == "observability.open-cluster-management.io"
    )


def _allow_all_ssar(_attrs: dict) -> tuple[bool, str | None]:
    return (True, None)


def _deny_observability_ssar(attrs: dict) -> tuple[bool, str | None]:
    if _is_observability_ssar(attrs):
        return (False, "observability denied")
    return (True, None)


@pytest.mark.parametrize("obs_hub", ["primary", "secondary"])
def test_preflight_asymmetric_observability_skips_missing_hub_rbac(
    run_preflight_fixture,
    connectivity_api_factory,
    obs_hub,
):
    """#455: When only one hub has Observability, RBAC validation checks Observability only on that hub."""
    primary = connectivity_api_factory(
        ssar_handler=_allow_all_ssar if obs_hub == "primary" else _deny_observability_ssar
    )
    secondary = connectivity_api_factory(
        ssar_handler=_allow_all_ssar if obs_hub == "secondary" else _deny_observability_ssar
    )
    missing_obs_namespaces = [
        {"metadata": {"name": "open-cluster-management"}},
        {"metadata": {"name": "open-cluster-management-backup"}},
    ]
    missing_hub = "secondary" if obs_hub == "primary" else "primary"
    completed, report = run_preflight_fixture(
        "passive_success.yml",
        overrides={
            "acm_switchover_features": {
                "skip_rbac_validation": False,
                "skip_observability_checks": False,
                "skip_gitops_check": True,
            },
            f"acm_{missing_hub}_namespace_info": {"resources": missing_obs_namespaces},
            "acm_switchover_test_overrides": {
                "fixture_kubeconfig_servers": {
                    "primary": primary.url,
                    "secondary": secondary.url,
                },
            },
        },
    )

    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert report["status"] == "pass"
    results = {item["id"]: item for item in report["results"]}
    assert results["preflight-rbac-primary"]["status"] == "pass"
    assert results["preflight-rbac-secondary"]["status"] == "pass"
    obs_server = primary if obs_hub == "primary" else secondary
    missing_server = secondary if obs_hub == "primary" else primary
    assert any(_is_observability_ssar(attrs) for attrs in obs_server.ssar_requests)
    assert not [attrs for attrs in missing_server.ssar_requests if _is_observability_ssar(attrs)]


@pytest.mark.parametrize("obs_hub", ["primary", "secondary"])
def test_preflight_asymmetric_observability_enforces_present_hub_rbac(
    run_preflight_fixture,
    connectivity_api_factory,
    obs_hub,
):
    """#455: Observability RBAC grants remain enforced on whichever hub has Observability."""
    primary = connectivity_api_factory(
        ssar_handler=_deny_observability_ssar if obs_hub == "primary" else _allow_all_ssar
    )
    secondary = connectivity_api_factory(
        ssar_handler=_deny_observability_ssar if obs_hub == "secondary" else _allow_all_ssar
    )
    missing_obs_namespaces = [
        {"metadata": {"name": "open-cluster-management"}},
        {"metadata": {"name": "open-cluster-management-backup"}},
    ]
    missing_hub = "secondary" if obs_hub == "primary" else "primary"
    completed, report = run_preflight_fixture(
        "passive_success.yml",
        overrides={
            "acm_switchover_features": {
                "skip_rbac_validation": False,
                "skip_observability_checks": False,
                "skip_gitops_check": True,
            },
            f"acm_{missing_hub}_namespace_info": {"resources": missing_obs_namespaces},
            "acm_switchover_test_overrides": {
                "fixture_kubeconfig_servers": {
                    "primary": primary.url,
                    "secondary": secondary.url,
                },
            },
        },
    )

    assert completed.returncode != 0
    assert report["status"] == "fail"
    results = {item["id"]: item for item in report["results"]}
    assert results[f"preflight-rbac-{obs_hub}"]["status"] == "fail"
    assert results[f"preflight-rbac-{missing_hub}"]["status"] == "pass"


def _shipped_hub_rbac_ssar(attrs: dict) -> tuple[bool, str | None]:
    """#694: Kubernetes answers for the shipped hub Roles.

    Neither Role grants a Secret or ConfigMap in the backup namespace, and the observability
    Secret rule carries resourceNames, so only a review that names thanos-object-storage is allowed.
    """
    if attrs.get("namespace") == "open-cluster-management-backup" and attrs.get("resource") in {
        "secrets",
        "configmaps",
    }:
        return (False, "not granted in the backup namespace")
    if attrs.get("namespace") == "open-cluster-management-observability" and attrs.get("resource") == "secrets":
        if attrs.get("name") == "thanos-object-storage":
            return (True, None)
        return (False, "rule is restricted by resourceNames")
    return (True, None)


def test_preflight_rbac_passes_on_the_narrowed_hub_secret_grants(run_preflight_fixture, connectivity_api_factory):
    """#694: preflight RBAC passes on both hubs against the shipped grants, and names the Thanos Secret."""
    primary = connectivity_api_factory(ssar_handler=_shipped_hub_rbac_ssar)
    secondary = connectivity_api_factory(ssar_handler=_shipped_hub_rbac_ssar)
    completed, report = run_preflight_fixture(
        "passive_success.yml",
        overrides={
            "acm_switchover_features": {
                "skip_rbac_validation": False,
                "skip_observability_checks": False,
                "skip_gitops_check": True,
            },
            "acm_switchover_test_overrides": {
                "fixture_kubeconfig_servers": {
                    "primary": primary.url,
                    "secondary": secondary.url,
                },
            },
        },
    )

    results = {item["id"]: item for item in report["results"]}
    assert results["preflight-rbac-primary"]["status"] == "pass", results["preflight-rbac-primary"]
    assert results["preflight-rbac-secondary"]["status"] == "pass", results["preflight-rbac-secondary"]
    for server in (primary, secondary):
        secret_reviews = [attrs for attrs in server.ssar_requests if attrs.get("resource") == "secrets"]
        assert [(attrs.get("namespace"), attrs.get("name")) for attrs in secret_reviews] == [
            ("open-cluster-management-observability", "thanos-object-storage")
        ]
        assert not [
            attrs
            for attrs in server.ssar_requests
            if attrs.get("namespace") == "open-cluster-management-backup"
            and attrs.get("resource") in {"secrets", "configmaps"}
        ]


# --- #433: managed-cluster (spoke) RBAC preflight against a loopback spoke ---------------

SPOKE_NAME = "spoke-a"
SPOKE_PROBE_TASK = "Verify managed cluster agent namespace exists"


def _write_spoke_kubeconfig(path, server: str, *, ca_cert: Path | None = None) -> None:
    """A single-context kubeconfig for the fake spoke (JSON is valid kubeconfig YAML)."""
    tls = {"certificate-authority": str(ca_cert)} if ca_cert else {"insecure-skip-tls-verify": True}
    path.write_text(
        json.dumps(
            {
                "apiVersion": "v1",
                "kind": "Config",
                "clusters": [{"name": f"{SPOKE_NAME}-cluster", "cluster": {"server": server, **tls}}],
                "contexts": [
                    {"name": SPOKE_NAME, "context": {"cluster": f"{SPOKE_NAME}-cluster", "user": f"{SPOKE_NAME}-user"}}
                ],
                "current-context": SPOKE_NAME,
                "users": [{"name": f"{SPOKE_NAME}-user", "user": {"username": "fixture", "password": "fixture"}}],
            }
        ),
        encoding="utf-8",
    )


def _run_spoke_rbac_preflight(
    run_preflight_fixture, connectivity_api_factory, tmp_path, agent_namespace_status, advertise_namespace=True
):
    """Run passive preflight with hub RBAC allowed and one mapped spoke on a fake API."""
    spoke = connectivity_api_factory(
        ssar_handler=_allow_all_ssar,
        agent_namespace_status=agent_namespace_status,
        advertise_namespace=advertise_namespace,
    )
    spoke_kubeconfig = tmp_path / f"{SPOKE_NAME}.kubeconfig"
    _write_spoke_kubeconfig(spoke_kubeconfig, spoke.url)
    completed, report = run_spoke_rbac_preflight(run_preflight_fixture, connectivity_api_factory, spoke_kubeconfig)
    return completed, report, spoke


def run_spoke_rbac_preflight(
    run_preflight_fixture, connectivity_api_factory, spoke_kubeconfig, *, extra_clusters=None, secondary=None
):
    """Run the shipped preflight playbook in validate mode with fake hubs and spoke credentials."""
    primary = connectivity_api_factory(ssar_handler=_allow_all_ssar)
    secondary = secondary or connectivity_api_factory(ssar_handler=_allow_all_ssar)
    return run_preflight_fixture(
        "passive_success.yml",
        overrides={
            "acm_switchover_execution": {"mode": "validate"},
            "acm_switchover_features": {
                "skip_rbac_validation": False,
                "skip_observability_checks": True,
                "skip_gitops_check": True,
            },
            "acm_switchover_managed_clusters": {
                SPOKE_NAME: {"kubeconfig": str(spoke_kubeconfig), "context": SPOKE_NAME},
                **(extra_clusters or {}),
            },
            "acm_switchover_test_overrides": {
                "fixture_kubeconfig_servers": {
                    "primary": primary.url,
                    "secondary": secondary.url,
                },
            },
        },
    )


_DENIAL_KEYS = ("target", "api_group", "resource", "verb", "namespace", "reason")


def _agent_namespace_denial(reason: str) -> dict:
    """The one denial the spoke probe records when the agent Namespace read gives no object."""
    return {
        "target": SPOKE_NAME,
        "api_group": "",
        "resource": "namespaces",
        "verb": "get",
        "namespace": None,
        "reason": reason,
    }


def _results_by_id(report: dict) -> dict[str, dict]:
    return {item["id"]: item for item in report.get("results", [])}


def test_spoke_rbac_passes_when_the_agent_namespace_is_readable_and_reviews_allow(
    run_preflight_fixture, connectivity_api_factory, tmp_path
):
    completed, report, spoke = _run_spoke_rbac_preflight(
        run_preflight_fixture, connectivity_api_factory, tmp_path, agent_namespace_status=200
    )

    assert completed.returncode == 0, completed.stdout + completed.stderr
    result = _results_by_id(report)["preflight-rbac-managed-clusters"]
    assert result["status"] == "pass"
    assert spoke.ssar_requests
    assert {attrs.get("namespace") for attrs in spoke.ssar_requests} == {AGENT_NAMESPACE}


def test_spoke_rbac_missing_agent_namespace_is_a_critical_rbac_failure(
    run_preflight_fixture, connectivity_api_factory, tmp_path
):
    completed, report, spoke = _run_spoke_rbac_preflight(
        run_preflight_fixture, connectivity_api_factory, tmp_path, agent_namespace_status=None
    )

    assert completed.returncode != 0
    result = _results_by_id(report)["preflight-rbac-managed-clusters"]
    assert (result["status"], result["severity"]) == ("fail", "critical")
    denied = result["details"]["denied_permissions"]
    assert [{key: entry[key] for key in _DENIAL_KEYS} for entry in denied] == [
        _agent_namespace_denial("agent_namespace_missing")
    ]
    assert spoke.ssar_requests == []
    assert {"method": "GET", "path": AGENT_NAMESPACE_PATH} in spoke.requests


def test_spoke_rbac_unserved_namespace_kind_is_not_reported_as_a_missing_namespace(
    run_preflight_fixture, connectivity_api_factory, tmp_path
):
    """A spoke whose discovery does not serve the Namespace kind gets its own reason (#433).

    kubernetes.core returns api_found false with no resources and makes no read. On the base
    branch the missing-namespace record took kubernetes.core's free text as its reason
    ('Failed to find API for resource with apiVersion "v1" and kind "Namespace"'); after the
    fixed reasons came in, and before this case had its own, it was agent_namespace_missing.
    """
    completed, report, spoke = _run_spoke_rbac_preflight(
        run_preflight_fixture,
        connectivity_api_factory,
        tmp_path,
        agent_namespace_status=200,
        advertise_namespace=False,
    )

    assert completed.returncode != 0
    results = _results_by_id(report)
    assert "preflight-runtime-error" not in results
    result = results["preflight-rbac-managed-clusters"]
    assert (result["status"], result["severity"]) == ("fail", "critical")
    denied = result["details"]["denied_permissions"]
    assert [{key: entry[key] for key in _DENIAL_KEYS} for entry in denied] == [
        _agent_namespace_denial("agent_namespace_api_unavailable")
    ]
    assert spoke.ssar_requests == []
    assert {"method": "GET", "path": AGENT_NAMESPACE_PATH} not in spoke.requests


def test_spoke_rbac_forbidden_agent_namespace_read_is_a_named_rbac_failure(
    run_preflight_fixture, connectivity_api_factory, tmp_path
):
    """A Role applied before the Namespace read was granted gets a named RBAC failure (#433).

    Before #433 this stopped preflight with preflight-runtime-error (reason runtime_error).
    """
    completed, report, spoke = _run_spoke_rbac_preflight(
        run_preflight_fixture, connectivity_api_factory, tmp_path, agent_namespace_status=403
    )

    assert completed.returncode != 0
    results = _results_by_id(report)
    assert "preflight-runtime-error" not in results
    result = results["preflight-rbac-managed-clusters"]
    assert (result["status"], result["severity"]) == ("fail", "critical")
    assert result["recommended_action"].startswith("On the hub that governs the managed cluster, apply ")
    assert "re-apply it only where the policy there is that file, unchanged" in result["recommended_action"]
    denied = result["details"]["denied_permissions"]
    assert [{key: entry[key] for key in _DENIAL_KEYS} for entry in denied] == [
        _agent_namespace_denial("agent_namespace_forbidden")
    ]
    assert spoke.ssar_requests == []
    assert {"method": "GET", "path": AGENT_NAMESPACE_PATH} in spoke.requests


@pytest.mark.parametrize("status", [401, 500])
def test_spoke_rbac_other_agent_namespace_read_errors_stay_a_runtime_error(
    run_preflight_fixture, connectivity_api_factory, tmp_path, status
):
    """Only a 403 is an RBAC answer; an expired token or a server error is not (#433)."""
    completed, report, spoke = _run_spoke_rbac_preflight(
        run_preflight_fixture, connectivity_api_factory, tmp_path, agent_namespace_status=status
    )

    assert completed.returncode != 0
    results = _results_by_id(report)
    runtime_error = results["preflight-runtime-error"]
    assert runtime_error["details"] == {"failed_task": SPOKE_PROBE_TASK, "reason": "runtime_error"}
    assert "preflight-rbac-managed-clusters" not in results
    assert spoke.ssar_requests == []
    assert {"method": "GET", "path": AGENT_NAMESPACE_PATH} in spoke.requests


def test_spoke_rbac_validate_checks_only_mapped_clusters_with_kubeconfigs(
    run_preflight_fixture, connectivity_api_factory, tmp_path
):
    spoke = connectivity_api_factory(ssar_handler=_allow_all_ssar, agent_namespace_status=200)
    kubeconfig = tmp_path / "validate.kubeconfig"
    _write_spoke_kubeconfig(kubeconfig, spoke.url)
    completed, report = run_spoke_rbac_preflight(
        run_preflight_fixture,
        connectivity_api_factory,
        kubeconfig,
        extra_clusters={"without-kubeconfig": {"context": SPOKE_NAME}},
    )

    assert completed.returncode == 0, completed.stdout + completed.stderr
    result = _results_by_id(report)["preflight-rbac-managed-clusters"]
    assert (result["status"], result["severity"]) == ("pass", "info")
    assert len(spoke.ssar_requests) == 6
    assert spoke.requests.count({"method": "GET", "path": AGENT_NAMESPACE_PATH}) == 1


@pytest.mark.parametrize(
    ("playbook", "mode", "method", "backup_type", "problems", "reason"),
    [
        ("switchover", "validate", "passive", "resources", {"phase": "PartiallyFailed"}, "backup_not_completed"),
        ("switchover", "dry_run", "passive", "resources", {"errors": 1}, "backup_has_errors"),
        ("restore_only", "validate", "full", "resources", {"phase": "PartiallyFailed"}, "backup_not_completed"),
    ],
)
def test_preflight_refuses_the_backup_activation_would_select(
    run_preflight_fixture, fixture_kubernetes_api_server, playbook, mode, method, backup_type, problems, reason
):
    from copy import deepcopy

    from ansible_collections.tomazb.acm_switchover.plugins.module_utils import migration_activation
    from ansible_collections.tomazb.acm_switchover.tests.integration.migration_fake_api import (
        LEGACY_INVENTORY,
        passive_restore,
    )

    inventory = deepcopy(LEGACY_INVENTORY)
    failing = next(item for item in inventory if item["metadata"]["name"].startswith(f"acm-{backup_type}-schedule-"))
    # Put the unrelated fifth Backup first and leave all creation timestamps tied.
    unrelated = deepcopy(inventory[0])
    unrelated["metadata"]["name"] = "unrelated-backup"
    inventory.insert(0, unrelated)
    for item in inventory:
        item["metadata"]["creationTimestamp"] = "2024-01-02T12:00:00Z"
    failing["status"].update(problems)
    restore = passive_restore()
    kind = "full_restore" if method == "full" else "passive_patch"
    with pytest.raises(migration_activation.ActivationRefused, match=reason) as refusal:
        migration_activation.freeze(
            kind=kind,
            acm_minor="2.14",
            inventory_read={"read_status": "ok", "resources": inventory},
            target_read={"read_status": "not_found"},
            restores_read={"read_status": "ok", "resources": [restore]},
            live_read={"read_status": "ok", "resources": [restore]},
            run_id="0f8a1c2e-3b4d-4e5f-8a9b-0c1d2e3f4a5b",
            resolved_at="2026-10-01T00:00:00+00:00",
        )

    completed, report = run_preflight_fixture(
        "passive_success.yml",
        overrides={
            "acm_switchover_hubs": {"primary": {"context": "", "kubeconfig": ""}} if playbook == "restore_only" else {},
            "acm_switchover_execution": {"mode": mode},
            "acm_switchover_operation": {"method": method, "old_hub_action": "none"},
            "acm_secondary_backups_info": {"resources": inventory},
            "acm_switchover_test_overrides": {"fixture_kubeconfig_server": fixture_kubernetes_api_server},
        },
        playbook=playbook,
    )
    results = {item["id"]: item for item in report["results"]}
    suffix = "-restore-only" if playbook == "restore_only" else ""
    assert results[f"preflight-backup-latest-completed{suffix}"]["status"] == "pass"
    assert "preflight-activation-backup-eligibility" in results, [
        (item["id"], item["message"]) for item in report["results"] if item["status"] in {"fail", "error"}
    ]
    check = results["preflight-activation-backup-eligibility"]
    assert report["status"] == "fail"
    assert completed.returncode != 0
    assert check["status"] == "fail"
    assert check["severity"] == "critical"
    assert failing["metadata"]["name"] in check["message"]
    assert reason in check["message"]
    assert "Unpause the BackupSchedule" in str(refusal.value)
    assert "roll back" in str(refusal.value)


IMPORT_SECRET_READ_ID = "preflight-rbac-import-secret-read"


def _deny_import_secret_reads(attrs: dict) -> tuple[bool, str | None]:
    if (attrs.get("verb"), attrs.get("resource"), attrs.get("namespace")) == ("get", "secrets", SPOKE_NAME):
        return (False, "import Secret read denied")
    return (True, None)


def _secret_reviews(server, namespace: str) -> list[tuple]:
    return [
        (attrs.get("verb"), attrs.get("group") or "", attrs.get("resource"), attrs.get("namespace"))
        for attrs in server.ssar_requests
        if attrs.get("resource") == "secrets" and attrs.get("namespace") == namespace
    ]


@pytest.mark.parametrize("granted", [True, False], ids=["granted", "denied"])
def test_import_secret_read_is_reviewed_on_the_secondary_hub_for_mapped_clusters(
    run_preflight_fixture, connectivity_api_factory, tmp_path, granted
):
    """#628: post-activation reads <cluster>-import there; the baseline role does not grant it."""
    spoke = connectivity_api_factory(ssar_handler=_allow_all_ssar, agent_namespace_status=200)
    kubeconfig = tmp_path / f"{SPOKE_NAME}.kubeconfig"
    _write_spoke_kubeconfig(kubeconfig, spoke.url)
    secondary = connectivity_api_factory(ssar_handler=_allow_all_ssar if granted else _deny_import_secret_reads)

    completed, report = run_spoke_rbac_preflight(
        run_preflight_fixture,
        connectivity_api_factory,
        kubeconfig,
        extra_clusters={"without-kubeconfig": {"context": SPOKE_NAME}},
        secondary=secondary,
    )

    result = _results_by_id(report)[IMPORT_SECRET_READ_ID]
    assert _secret_reviews(secondary, SPOKE_NAME) == [("get", "", "secrets", SPOKE_NAME)]
    assert _secret_reviews(secondary, "without-kubeconfig") == []
    # The spoke reviews its own agent-namespace Secrets; the import Secret is never reviewed there.
    assert _secret_reviews(spoke, SPOKE_NAME) == []
    if granted:
        assert completed.returncode == 0, completed.stdout + completed.stderr
        assert (result["status"], result["severity"]) == ("pass", "info")
        return
    assert completed.returncode != 0
    assert (result["status"], result["severity"]) == ("fail", "critical")
    assert SPOKE_NAME in result["message"]
    assert "acm-switchover-import-secret-read" in result["message"]
    assert "include_import_secret_read true" in result["recommended_action"]
    assert [
        (entry["namespace"], entry["verb"], entry["resource"]) for entry in result["details"]["denied_permissions"]
    ] == [(SPOKE_NAME, "get", "secrets")]


def test_import_secret_read_is_not_reviewed_without_a_mapped_cluster(run_preflight_fixture, connectivity_api_factory):
    """No managed cluster with a kubeconfig: no review, no result, no change."""
    primary = connectivity_api_factory(ssar_handler=_allow_all_ssar)
    secondary = connectivity_api_factory(ssar_handler=_deny_import_secret_reads)

    completed, report = run_preflight_fixture(
        "passive_success.yml",
        overrides={
            "acm_switchover_execution": {"mode": "validate"},
            "acm_switchover_features": {
                "skip_rbac_validation": False,
                "skip_observability_checks": True,
                "skip_gitops_check": True,
            },
            "acm_switchover_managed_clusters": {SPOKE_NAME: {"context": SPOKE_NAME}},
            "acm_switchover_test_overrides": {
                "fixture_kubeconfig_servers": {"primary": primary.url, "secondary": secondary.url},
            },
        },
    )

    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert IMPORT_SECRET_READ_ID not in _results_by_id(report)
    assert _secret_reviews(secondary, SPOKE_NAME) == []
