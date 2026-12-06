"""Preflight request and result selection contracts against two loopback hubs."""

import json
import subprocess
from pathlib import Path
from urllib.parse import parse_qs

import pytest
import yaml

from ansible_collections.tomazb.acm_switchover.tests.conftest import _ansible_env, _seed_fixture_defaults
from ansible_collections.tomazb.acm_switchover.tests.integration.argocd_fake_api import FakeArgoCDHub, write_kubeconfig
from ansible_collections.tomazb.acm_switchover.tests.integration.preflight_fake_api import (
    PREFLIGHT_RESOURCES,
    resource_path,
    take_preflight_inventory,
)

_ROOT = Path(__file__).resolve().parents[5]
_PATHS = {key: resource_path(api, plural, namespace) for key, api, _kind, plural, namespace in PREFLIGHT_RESOURCES}
_PRIMARY = (
    "namespace",
    "mch",
    "backups",
    "velero_pods",
    "backup_schedules",
    "bsl",
    "dpa",
    "cluster_deployments",
    "managed_clusters",
    "managed_cluster_backups",
)
_SECONDARY = ("namespace", "mch", "backups", "velero_pods", "dpa", "bsl", "restore")


@pytest.fixture
def preflight_hubs():
    fixture = Path(__file__).parent / "fixtures/preflight/passive_success.yml"
    variables = yaml.safe_load(fixture.read_text())
    _seed_fixture_defaults(variables)
    hubs = {
        name: FakeArgoCDHub(cluster_uid=f"fixture-{name}-uid", applications=[]) for name in ("primary", "secondary")
    }
    try:
        for name, hub in hubs.items():
            hub.preflight_inventory = take_preflight_inventory(variables, name)
        yield hubs
    finally:
        for hub in hubs.values():
            hub.close()


def _overrides(hubs, mode):
    return {
        "acm_switchover_execution": {"mode": mode},
        "acm_switchover_test_overrides": {"fixture_kubeconfig_servers": {name: hub.url for name, hub in hubs.items()}},
    }


def _inventory_requests(hub, keys=_PRIMARY + _SECONDARY):
    paths = {_PATHS[key] for key in keys}
    return [request["path"] for request in hub.requests if request["path"] in paths]


@pytest.mark.parametrize(("native_check", "omit_mode"), [(False, False), (True, False), (False, True)])
def test_execute_preflight_uses_current_discovery(run_preflight_fixture, preflight_hubs, native_check, omit_mode):
    primary = preflight_hubs["primary"]
    secondary = preflight_hubs["secondary"]
    primary.preflight_inventory["backups"].append({"metadata": {"name": "from-api"}, "status": {"phase": "Completed"}})
    completed, report = run_preflight_fixture(
        "passive_success.yml",
        overrides=_overrides(preflight_hubs, "execute"),
        native_check=native_check,
        omit_execution_mode=omit_mode,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert _inventory_requests(primary) == [_PATHS[key] for key in _PRIMARY]
    assert _inventory_requests(secondary, _SECONDARY) == [_PATHS[key] for key in _SECONDARY]
    for hub in (primary, secondary):
        (pod_list,) = [request for request in hub.queries if request["path"] == _PATHS["velero_pods"]]
        assert parse_qs(pod_list["query"])["labelSelector"] == ["app.kubernetes.io/name=velero"]
        assert not hub.writes
    if not native_check:
        (check,) = [item for item in report["results"] if item["id"] == "preflight-backup-latest"]
        assert check["details"]["backup_count"] == 2


def test_preview_reads_only_the_unspecified_discovery_input(run_preflight_fixture, preflight_hubs):
    primary = preflight_hubs["primary"]
    primary.preflight_inventory["backups"].append({"metadata": {"name": "from-api"}, "status": {"phase": "Completed"}})
    completed, report = run_preflight_fixture(
        "passive_success.yml",
        overrides=_overrides(preflight_hubs, "validate"),
        discover_backups_on="primary",
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert _inventory_requests(primary) == [_PATHS["backups"]]
    assert _inventory_requests(preflight_hubs["secondary"], _SECONDARY) == []
    (check,) = [item for item in report["results"] if item["id"] == "preflight-backup-latest"]
    assert check["details"]["backup_count"] == 2


def test_execute_read_failure_stops_before_the_next_discovery_request(run_preflight_fixture, preflight_hubs):
    primary = preflight_hubs["primary"]
    primary.preflight_failures.add(_PATHS["namespace"])
    completed, report = run_preflight_fixture("passive_success.yml", overrides=_overrides(preflight_hubs, "execute"))
    output = completed.stdout + completed.stderr
    assert completed.returncode != 0
    assert "fixture LIST failed" in output
    assert "Phase preflight failed" in output
    assert report
    assert report["status"] == "fail"
    results_by_id = {item["id"]: item for item in report["results"]}
    for kubeconfig_check_id in (
        "preflight-kubeconfig-primary-connectivity",
        "preflight-kubeconfig-primary-token-expiry",
        "preflight-kubeconfig-secondary-connectivity",
        "preflight-kubeconfig-secondary-token-expiry",
    ):
        assert kubeconfig_check_id in results_by_id
    runtime_error = results_by_id["preflight-runtime-error"]
    assert runtime_error["severity"] == "critical"
    assert runtime_error["status"] == "error"
    assert runtime_error["details"]["failed_task"]
    assert runtime_error["details"]["failed_task"] in runtime_error["message"]
    assert runtime_error["details"]["reason"] in {
        "runtime_error",
        "error",
        "forbidden",
        "not_found",
        "timeout",
        "unreachable",
        "unverified",
        "invalid",
    } or runtime_error["details"]["reason"].startswith("http_")
    report_json = json.dumps(report)
    assert "fixture LIST failed" not in report_json
    assert "HTTP response headers" not in report_json
    assert "Traceback" not in report_json
    assert "InternalError" not in report_json
    assert set(_inventory_requests(primary)) == {_PATHS["namespace"]}
    assert _inventory_requests(preflight_hubs["secondary"], _SECONDARY) == []


@pytest.mark.parametrize(
    ("conditions", "timing_status", "code"),
    [
        pytest.param(None, "error", "inventory_unreadable", id="unreadable"),
        pytest.param({}, "error", "malformed_inventory", id="malformed-conditions"),
        pytest.param([{"type": "ManagedClusterJoined", "status": True}], "error", "malformed_inventory", id="boolean"),
        pytest.param([{"status": "True"}], "error", "malformed_inventory", id="missing-type"),
        pytest.param(
            [{"type": "ManagedClusterJoined", "status": "true"}], "error", "malformed_inventory", id="invalid"
        ),
        pytest.param([{"type": "ManagedClusterJoined", "status": "False"}], "pass", None, id="not-joined"),
        pytest.param([{"type": "ManagedClusterJoined", "status": "Unknown"}], "pass", None, id="unknown"),
        pytest.param([{"type": "ManagedClusterJoined", "status": "True"}], "fail", None, id="joined-after-backup"),
    ],
)
def test_execute_preflight_reports_backup_checks_from_the_strict_inventory(
    run_preflight_fixture, preflight_hubs, conditions, timing_status, code
):
    primary = preflight_hubs["primary"]
    if conditions is None:
        primary.preflight_failures.add(_PATHS["managed_clusters"])
    else:
        primary.preflight_inventory["managed_clusters"] = [
            {
                "metadata": {"name": "cluster-a", "creationTimestamp": "2025-12-15T10:00:00Z"},
                "status": {"conditions": conditions},
            }
        ]
        primary.preflight_inventory["backups"].append(
            {
                "metadata": {
                    "name": "managed-clusters-backup",
                    "creationTimestamp": "2025-12-10T10:00:00Z",
                    "labels": {"cluster.open-cluster-management.io/backup-schedule-type": "managedClusters"},
                },
                "status": {"phase": "Completed", "completionTimestamp": "2025-12-10T10:05:00Z"},
            }
        )

    completed, report = run_preflight_fixture("passive_success.yml", overrides=_overrides(preflight_hubs, "execute"))

    passed = timing_status == "pass"
    assert (completed.returncode == 0) is passed, completed.stdout + completed.stderr
    assert report["status"] == ("pass" if passed else "fail")
    assert _inventory_requests(primary, ("managed_clusters",)) == [_PATHS["managed_clusters"]]
    assert not primary.writes
    assert not preflight_hubs["secondary"].writes
    results = {item["id"]: item for item in report["results"]}
    completion = results["preflight-managed-clusters-backup-completed"]
    timing = results["preflight-managed-clusters-after-latest-backup"]
    assert timing["status"] == timing_status
    if code:
        for check in (completion, timing):
            assert check["status"] == "error" and check["severity"] == "critical"
            assert check["details"]["code"] == code
            assert "re-run preflight" in check["recommended_action"]
    else:
        joined = [] if passed else ["cluster-a"]
        assert completion["status"] == "pass"
        assert completion["details"]["joined_clusters"] == joined
        assert timing["details"]["clusters_after_latest_backup"] == joined


def test_restore_only_execute_reads_secondary_and_reports_empty_backup_list(
    run_preflight_fixture, preflight_hubs, tmp_path
):
    overrides = _overrides(preflight_hubs, "execute")
    overrides["acm_switchover_hubs"] = {"primary": {"context": "", "kubeconfig": ""}}
    overrides["acm_switchover_execution"]["checkpoint"] = {
        "enabled": True,
        "backend": "file",
        "path": str(tmp_path / "restore-checkpoint.json"),
    }
    completed, report = run_preflight_fixture("passive_success.yml", overrides=overrides, playbook="restore_only")
    assert completed.returncode != 0, completed.stdout + completed.stderr
    assert report["status"] == "fail"
    assert _inventory_requests(preflight_hubs["secondary"], _SECONDARY) == [_PATHS[key] for key in _SECONDARY], report
    assert preflight_hubs["primary"].requests == []
    (check,) = [item for item in report["results"] if item["id"] == "preflight-backup-latest-restore-only"]
    assert check["status"] == "fail"
    assert check["details"]["backup_count"] == 0
    check_ids = {item["id"] for item in report["results"]}
    assert "preflight-managed-clusters-backup-completed" not in check_ids
    assert "preflight-managed-clusters-after-latest-backup" not in check_ids
    assert not preflight_hubs["secondary"].writes


def test_following_restore_only_discovery_drops_previous_primary_results(preflight_hubs, tmp_path):
    hubs = {}
    for name, hub in preflight_hubs.items():
        kubeconfig = tmp_path / f"{name}.kubeconfig"
        write_kubeconfig(kubeconfig, context=name, server=hub.url)
        hubs[name] = {"kubeconfig": str(kubeconfig), "context": name}

    tasks = []
    for restore_only in (False, True):
        tasks.append(
            {
                "ansible.builtin.include_role": {
                    "name": "tomazb.acm_switchover.preflight",
                    "tasks_from": "discover_resources",
                },
                "vars": {"acm_switchover_operation": {"restore_only": restore_only}},
            }
        )
        checks = (
            [
                "_acm_preflight_discovery.primary_namespace.resources == []",
                "_acm_preflight_discovery.primary_managed_clusters is not defined",
            ]
            if restore_only
            else [
                "_acm_preflight_discovery.primary_namespace.resources | length > 0",
                "_acm_preflight_discovery.primary_managed_clusters.read_status == 'ok'",
            ]
        )
        tasks.append({"ansible.builtin.assert": {"that": checks}})
    playbook = tmp_path / "repeat-discovery.yml"
    playbook.write_text(
        yaml.safe_dump(
            [
                {
                    "hosts": "localhost",
                    "connection": "local",
                    "gather_facts": False,
                    "vars": {"acm_switchover_hubs": hubs, "acm_switchover_execution": {"mode": "execute"}},
                    "tasks": tasks,
                }
            ]
        ),
        encoding="utf-8",
    )
    completed = subprocess.run(
        ["ansible-playbook", str(playbook), "-i", "localhost,"],
        cwd=_ROOT,
        env=_ansible_env(_ROOT, tmp_path),
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert _inventory_requests(preflight_hubs["primary"]) == [_PATHS[key] for key in _PRIMARY]
    assert _inventory_requests(preflight_hubs["secondary"]) == [_PATHS[key] for key in _SECONDARY] * 2
