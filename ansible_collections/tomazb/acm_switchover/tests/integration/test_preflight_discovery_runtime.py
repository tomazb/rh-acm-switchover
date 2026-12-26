"""Preflight request and result selection contracts against two loopback hubs."""

import copy
import json
import subprocess
from pathlib import Path
from urllib.parse import parse_qs

import pytest
import yaml

from ansible_collections.tomazb.acm_switchover.tests.conftest import _ansible_env, _seed_fixture_defaults
from ansible_collections.tomazb.acm_switchover.tests.integration.argocd_fake_api import FakeArgoCDHub, write_kubeconfig
from ansible_collections.tomazb.acm_switchover.tests.integration.migration_fake_api import backup as migration_backup
from ansible_collections.tomazb.acm_switchover.tests.integration.preflight_fake_api import (
    OBJECT_STORAGE_SECRET,
    OBJECT_STORAGE_SECRET_PATH,
    OBSERVABILITY_NS,
    PREFLIGHT_RESOURCES,
    SECRET_CANARY,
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


@pytest.mark.parametrize("native_check", [False, True])
def test_execute_preflight_uses_current_discovery(run_preflight_fixture, preflight_hubs, native_check):
    primary = preflight_hubs["primary"]
    secondary = preflight_hubs["secondary"]
    primary.preflight_inventory["backups"].append({"metadata": {"name": "from-api"}, "status": {"phase": "Completed"}})
    completed, report = run_preflight_fixture(
        "passive_success.yml",
        overrides=_overrides(preflight_hubs, "execute"),
        native_check=native_check,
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


def test_an_execution_dictionary_without_mode_is_refused_before_any_discovery_read(
    run_preflight_fixture, preflight_hubs
):
    """#630: an omitted mode is refused instead of read as execute, so no hub is read at all."""
    completed, report = run_preflight_fixture(
        "passive_success.yml",
        overrides=_overrides(preflight_hubs, "execute"),
        omit_execution_mode=True,
    )
    output = completed.stdout + completed.stderr
    assert completed.returncode != 0, output
    assert "acm_switchover_execution is missing mode." in output
    assert report == {}
    for hub in preflight_hubs.values():
        assert hub.requests == []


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


@pytest.mark.parametrize(
    ("playbook", "hub", "check_id"),
    [
        ("preflight", "primary", "preflight-backup-latest-completed"),
        ("restore_only", "secondary", "preflight-backup-latest-completed-restore-only"),
    ],
)
def test_latest_backup_creation_time_tie_selects_the_first_inventory_entry(
    run_preflight_fixture, preflight_hubs, playbook, hub, check_id
):
    backups = preflight_hubs["secondary"].preflight_inventory["backups"]
    for backup in backups:
        backup["metadata"]["creationTimestamp"] = "2024-01-02T12:00:00Z"
    overrides = _overrides(preflight_hubs, "validate")
    overrides[f"acm_{hub}_backups_info"] = {"resources": backups}
    if playbook == "restore_only":
        overrides["acm_switchover_hubs"] = {"primary": {"context": "", "kubeconfig": ""}}

    completed, report = run_preflight_fixture("passive_success.yml", overrides=overrides, playbook=playbook)

    assert report["status"] == "pass", completed.stdout + completed.stderr
    (check,) = [item for item in report["results"] if item["id"] == check_id]
    assert check["status"] == "pass"
    assert check["details"]["backup_name"] == backups[0]["metadata"]["name"]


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
    preflight_hubs["secondary"].preflight_inventory["backups"].clear()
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


# --- #432: the thanos-object-storage Secret check -------------------------------------------

_SECRET_CHECK = "preflight-observability-object-storage-secret"
_SECRET_READ_KEY = "secondary_observability_object_storage_secret"


def _secret_requests(hub):
    return [request["path"] for request in hub.requests if "/secrets" in request["path"]]


def _secret_checks(report):
    return [item for item in report.get("results", []) if item["id"] == _SECRET_CHECK]


def _assert_secret_check(report, status, message, read_status):
    (check,) = _secret_checks(report)
    assert check["severity"] == "critical"
    assert check["status"] == status
    assert check["message"] == message
    assert check["details"] == {
        "namespace": OBSERVABILITY_NS,
        "secret": "thanos-object-storage",
        "read_status": read_status,
    }
    return check


def test_execute_secret_present_passes(run_preflight_fixture, preflight_hubs):
    completed, report = run_preflight_fixture("passive_success.yml", overrides=_overrides(preflight_hubs, "execute"))
    assert completed.returncode == 0, completed.stdout + completed.stderr
    check = _assert_secret_check(report, "pass", "thanos-object-storage present on secondary hub", "ok")
    assert check["recommended_action"] is None
    assert _secret_requests(preflight_hubs["secondary"]) == [OBJECT_STORAGE_SECRET_PATH]
    assert _secret_requests(preflight_hubs["primary"]) == []


@pytest.mark.parametrize("skip_flag", [False, True], ids=["flag-off", "flag-on"])
def test_execute_secret_absent_fails(run_preflight_fixture, preflight_hubs, skip_flag):
    preflight_hubs["secondary"].preflight_inventory["object_storage_secret"] = []
    overrides = _overrides(preflight_hubs, "execute")
    overrides["acm_switchover_features"] = {"skip_observability_checks": skip_flag}
    completed, report = run_preflight_fixture("passive_success.yml", overrides=overrides)
    assert completed.returncode != 0, completed.stdout + completed.stderr
    assert report["status"] == "fail"
    check = _assert_secret_check(report, "fail", "thanos-object-storage missing on secondary hub", "not_found")
    assert "Create the thanos-object-storage Secret" in check["recommended_action"]
    critical = {item["id"] for item in report["results"] if item["severity"] == "critical" and item["status"] != "pass"}
    assert critical == {_SECRET_CHECK}
    assert _secret_requests(preflight_hubs["secondary"]) == [OBJECT_STORAGE_SECRET_PATH]
    assert not preflight_hubs["primary"].writes
    assert not preflight_hubs["secondary"].writes


@pytest.mark.parametrize("refusal", ["denied", "server_error"])
def test_execute_unreadable_secret_is_error(run_preflight_fixture, preflight_hubs, refusal):
    secondary = preflight_hubs["secondary"]
    (secondary.preflight_denials if refusal == "denied" else secondary.preflight_failures).add(
        OBJECT_STORAGE_SECRET_PATH
    )
    completed, report = run_preflight_fixture("passive_success.yml", overrides=_overrides(preflight_hubs, "execute"))
    assert completed.returncode != 0, completed.stdout + completed.stderr
    assert report["status"] == "fail"
    check = _assert_secret_check(report, "error", "thanos-object-storage could not be read on secondary hub", "error")
    assert "may get Secrets" in check["recommended_action"]
    report_json = json.dumps(report)
    for leaked in ("fixture GET forbidden", "fixture LIST failed", "Forbidden", "InternalError"):
        assert leaked not in report_json
    assert _secret_requests(secondary) == [OBJECT_STORAGE_SECRET_PATH]


def test_namespace_absent_sends_no_secret_request(run_preflight_fixture, preflight_hubs):
    secondary = preflight_hubs["secondary"]
    secondary.preflight_inventory["namespace"] = [
        namespace
        for namespace in secondary.preflight_inventory["namespace"]
        if namespace["metadata"]["name"] != OBSERVABILITY_NS
    ]
    secondary.preflight_inventory["object_storage_secret"] = []
    completed, report = run_preflight_fixture("passive_success.yml", overrides=_overrides(preflight_hubs, "execute"))
    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert _secret_checks(report) == []
    assert _secret_requests(secondary) == []


def test_restore_only_secret_absent_fails(run_preflight_fixture, preflight_hubs, tmp_path):
    preflight_hubs["secondary"].preflight_inventory["object_storage_secret"] = []
    overrides = _overrides(preflight_hubs, "execute")
    overrides["acm_switchover_hubs"] = {"primary": {"context": "", "kubeconfig": ""}}
    overrides["acm_switchover_execution"]["checkpoint"] = {
        "enabled": True,
        "backend": "file",
        "path": str(tmp_path / "restore-checkpoint.json"),
    }
    completed, report = run_preflight_fixture("passive_success.yml", overrides=overrides, playbook="restore_only")
    assert completed.returncode != 0, completed.stdout + completed.stderr
    _assert_secret_check(report, "fail", "thanos-object-storage missing on secondary hub", "not_found")
    assert _secret_requests(preflight_hubs["secondary"]) == [OBJECT_STORAGE_SECRET_PATH]
    assert preflight_hubs["primary"].requests == []


def test_native_check_reads_the_secret(run_preflight_fixture, preflight_hubs):
    preflight_hubs["secondary"].preflight_inventory["object_storage_secret"] = []
    completed, _report = run_preflight_fixture(
        "passive_success.yml", overrides=_overrides(preflight_hubs, "execute"), native_check=True
    )
    assert completed.returncode != 0, completed.stdout + completed.stderr
    assert _secret_requests(preflight_hubs["secondary"]) == [OBJECT_STORAGE_SECRET_PATH]


def test_validate_honours_a_seeded_secret_read(run_preflight_fixture, preflight_hubs):
    overrides = _overrides(preflight_hubs, "validate")
    overrides["acm_switchover_test_overrides"]["migration_reads"] = {
        _SECRET_READ_KEY: {"read_status": "not_found", "resources": [], "resource_version": None}
    }
    completed, report = run_preflight_fixture("passive_success.yml", overrides=overrides)
    assert completed.returncode != 0, completed.stdout + completed.stderr
    _assert_secret_check(report, "fail", "thanos-object-storage missing on secondary hub", "not_found")
    assert _secret_requests(preflight_hubs["secondary"]) == []


def test_execute_ignores_a_seeded_secret_read(run_preflight_fixture, preflight_hubs):
    preflight_hubs["secondary"].preflight_inventory["object_storage_secret"] = []
    overrides = _overrides(preflight_hubs, "execute")
    overrides["acm_switchover_test_overrides"]["migration_reads"] = {
        _SECRET_READ_KEY: {"read_status": "ok", "resources": [], "resource_version": "1"}
    }
    completed, report = run_preflight_fixture("passive_success.yml", overrides=overrides)
    assert completed.returncode != 0, completed.stdout + completed.stderr
    _assert_secret_check(report, "fail", "thanos-object-storage missing on secondary hub", "not_found")
    assert _secret_requests(preflight_hubs["secondary"]) == [OBJECT_STORAGE_SECRET_PATH]


def test_secret_content_never_reaches_output(run_preflight_fixture, preflight_hubs):
    completed, report = run_preflight_fixture(
        "passive_success.yml", overrides=_overrides(preflight_hubs, "execute"), verbosity=3
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert _secret_requests(preflight_hubs["secondary"]) == [OBJECT_STORAGE_SECRET_PATH]
    _assert_secret_check(report, "pass", "thanos-object-storage present on secondary hub", "ok")
    for output in (completed.stdout, completed.stderr, json.dumps(report)):
        assert SECRET_CANARY not in output


def test_omitted_mode_is_refused_before_a_seeded_secret_read(run_preflight_fixture, preflight_hubs):
    """The seam alone would take an omitted mode as dry_run; #630 refuses the omitted mode before any read."""
    preflight_hubs["secondary"].preflight_inventory["object_storage_secret"] = []
    overrides = _overrides(preflight_hubs, "execute")
    overrides["acm_switchover_test_overrides"]["migration_reads"] = {
        _SECRET_READ_KEY: {"read_status": "ok", "resources": [], "resource_version": "1"}
    }
    completed, report = run_preflight_fixture("passive_success.yml", overrides=overrides, omit_execution_mode=True)
    output = completed.stdout + completed.stderr
    assert completed.returncode != 0, output
    assert "acm_switchover_execution is missing mode." in output
    assert report == {}
    assert _secret_requests(preflight_hubs["secondary"]) == []


_PRESENT = "thanos-object-storage present on secondary hub"
_UNREADABLE = "thanos-object-storage could not be read on secondary hub"


@pytest.mark.parametrize(
    ("seed", "status"),
    [
        pytest.param(
            {"read_status": "ok", "resources": [OBJECT_STORAGE_SECRET], "resource_version": "11"},
            "pass",
            id="mapping-with-resources",
        ),
        pytest.param(
            {"read_status": "ok", "resources": [], "resource_version": "11", "data": {"thanos.yaml": SECRET_CANARY}},
            "pass",
            id="mapping-with-extra-keys",
        ),
        pytest.param([{"read_status": "ok", "data": SECRET_CANARY}], "error", id="list"),
        pytest.param(SECRET_CANARY, "error", id="string"),
        pytest.param(
            "{'read_status': 'ok', 'resources': [], 'resource_version': '1', 'data': '%s'}" % SECRET_CANARY,
            "error",
            id="string-like-a-mapping",
        ),
        pytest.param(
            {"read_status": ["ok", SECRET_CANARY], "resources": [], "resource_version": "1"},
            "error",
            id="list-valued-status",
        ),
    ],
)
def test_preview_fixture_secret_content_is_withheld(run_preflight_fixture, preflight_hubs, seed, status):
    """In validate the seam publishes the seeded fixture; with return_resources: false it publishes only
    the outcome, and only a well-formed ok passes."""
    overrides = _overrides(preflight_hubs, "validate")
    overrides["acm_switchover_test_overrides"]["migration_reads"] = {_SECRET_READ_KEY: seed}
    completed, report = run_preflight_fixture("passive_success.yml", overrides=overrides, verbosity=3)
    output = completed.stdout + completed.stderr
    assert (completed.returncode == 0) is (status == "pass"), output
    if status == "pass":
        _assert_secret_check(report, "pass", _PRESENT, "ok")
    else:
        _assert_secret_check(report, "error", _UNREADABLE, "error")
    assert _secret_requests(preflight_hubs["secondary"]) == []
    for text in (completed.stdout, completed.stderr, json.dumps(report)):
        assert SECRET_CANARY not in text


def test_execute_refuses_the_destination_backup_before_primary_preparation(
    run_preflight_fixture, preflight_hubs, tmp_path
):
    secondary = preflight_hubs["secondary"]
    failing = next(
        item
        for item in secondary.preflight_inventory["backups"]
        if item["metadata"]["name"].startswith("acm-resources-schedule-")
    )
    failing["status"]["phase"] = "PartiallyFailed"
    overrides = _overrides(preflight_hubs, "execute")
    overrides["acm_switchover_execution"]["checkpoint"] = {
        "enabled": True,
        "backend": "file",
        "path": str(tmp_path / "switchover-checkpoint.json"),
    }
    completed, report = run_preflight_fixture("passive_success.yml", overrides=overrides, playbook="switchover")
    assert completed.returncode != 0, completed.stdout + completed.stderr
    results = {item["id"]: item for item in report["results"]}
    assert results["preflight-backup-latest-completed"]["status"] == "pass"
    check = results["preflight-activation-backup-eligibility"]
    assert check["status"] == "fail"
    assert failing["metadata"]["name"] in check["message"]
    assert "backup_not_completed" in check["message"]
    assert not preflight_hubs["primary"].writes
    assert not secondary.writes


def test_execute_refuses_a_denied_secondary_backup_list_before_primary_preparation(
    run_preflight_fixture, preflight_hubs, tmp_path
):
    primary = preflight_hubs["primary"]
    secondary = preflight_hubs["secondary"]
    secondary.preflight_denials.add(_PATHS["backups"])
    overrides = _overrides(preflight_hubs, "execute")
    overrides["acm_switchover_execution"]["checkpoint"] = {
        "enabled": True,
        "backend": "file",
        "path": str(tmp_path / "switchover-checkpoint.json"),
    }

    completed, report = run_preflight_fixture("passive_success.yml", overrides=overrides, playbook="switchover")

    results = {item["id"]: item for item in report["results"]}
    assert results["preflight-backup-latest-completed"]["status"] == "pass"
    check = results["preflight-activation-backup-eligibility"]
    assert (check["status"], check["severity"]) == ("fail", "critical")
    assert check["message"] == "Secondary hub Velero Backup inventory read failed (error)"
    assert report["status"] == "fail"
    assert completed.returncode != 0, completed.stdout + completed.stderr
    assert {"method": "GET", "path": _PATHS["backups"]} in secondary.requests
    assert not primary.writes
    assert not secondary.writes


_LATER_STAMP = "20240102130000"
_LATER_START = "2024-01-02T13:00:00Z"


def _later_backup(token: str, phase: str = "Completed") -> dict:
    return migration_backup(f"{token}-{_LATER_STAMP}", start=_LATER_START, phase=phase)


def _switchover_execute_overrides(hubs, tmp_path, **operation):
    overrides = _overrides(hubs, "execute")
    overrides["acm_switchover_execution"]["checkpoint"] = {
        "enabled": True,
        "backend": "file",
        "path": str(tmp_path / "switchover-checkpoint.json"),
    }
    if operation:
        overrides["acm_switchover_operation"] = operation
    return overrides


def _assert_refused_before_primary_prep(completed, report, primary, secondary, *message_parts):
    output = completed.stdout + completed.stderr
    assert completed.returncode != 0, output
    assert report["status"] == "fail"
    failed = [item["id"] for item in report["results"] if item["status"] in {"fail", "error"}]
    assert failed == ["preflight-activation-backup-eligibility"], report["results"]
    check = {item["id"]: item for item in report["results"]}["preflight-activation-backup-eligibility"]
    assert check["severity"] == "critical"
    for part in message_parts:
        assert part in check["message"]
    assert "TASK [Run primary prep]" not in completed.stdout
    assert not primary.writes
    assert not secondary.writes


_OPERATIONS = {
    "passive": {},
    # The synced generation is one full_restore refuses too: its resources Backup is PartiallyFailed.
    "full": {"method": "full", "old_hub_action": "none"},
}


def _run_with_a_primary_wait(run_preflight_fixture, preflight_hubs, tmp_path, during_wait, operation):
    """Run an execute-mode switchover whose primary holds one InProgress Backup.

    ``during_wait`` runs on the primary's first wait poll (its second Backup GET), after the
    secondary's discovery read and before anything reads the secondary again.
    """
    primary = preflight_hubs["primary"]
    running = {
        "metadata": {"name": f"acm-managed-clusters-schedule-{_LATER_STAMP}", "creationTimestamp": _LATER_START},
        "status": {"phase": "InProgress"},
    }
    primary.preflight_inventory["backups"].append(running)
    primary_backup_gets = []

    def finish_primary_backup(path):
        if path != _PATHS["backups"]:
            return
        primary_backup_gets.append(path)
        if len(primary_backup_gets) == 2:  # the first poll of the in-progress wait
            running["status"]["phase"] = "Completed"
            during_wait()

    primary.on_get = finish_primary_backup
    overrides = _switchover_execute_overrides(preflight_hubs, tmp_path, **_OPERATIONS[operation])
    overrides["acm_switchover_backup_wait_retries"] = 1
    overrides["acm_switchover_backup_wait_delay"] = 0

    completed, report = run_preflight_fixture("passive_success.yml", overrides=overrides, playbook="switchover")

    # Discovery, the wait poll that finished the Backup, and the refresh after the wait.
    assert _inventory_requests(primary, ("backups",)) == [_PATHS["backups"]] * 3
    # Discovery before the wait, and the read after it.
    assert _inventory_requests(preflight_hubs["secondary"], ("backups",)) == [_PATHS["backups"]] * 2
    results = {item["id"]: item for item in report["results"]}
    assert results["preflight-backup-latest-completed"]["details"] == {
        "backup_name": running["metadata"]["name"],
        "phase": "Completed",
    }
    assert "preflight-backup-in-progress-after-wait" not in results
    return completed, report


@pytest.mark.parametrize("operation", ["passive", "full"])
def test_execute_judges_the_secondary_backups_synced_during_the_primary_wait(
    run_preflight_fixture, preflight_hubs, tmp_path, operation
):
    """#680: a generation the secondary receives while preflight waits for the primary is judged."""
    primary = preflight_hubs["primary"]
    secondary = preflight_hubs["secondary"]
    # The later generation syncs with its resources Backup PartiallyFailed, beside the clean one.
    synced = [
        _later_backup("acm-managed-clusters-schedule"),
        _later_backup("acm-credentials-schedule"),
        _later_backup("acm-resources-schedule", phase="PartiallyFailed"),
        _later_backup("acm-resources-generic-schedule"),
    ]

    completed, report = _run_with_a_primary_wait(
        run_preflight_fixture,
        preflight_hubs,
        tmp_path,
        lambda: secondary.preflight_inventory["backups"].extend(copy.deepcopy(synced)),
        operation,
    )

    _assert_refused_before_primary_prep(
        completed, report, primary, secondary, "backup_not_completed", f"acm-resources-schedule-{_LATER_STAMP}"
    )


@pytest.mark.parametrize(("failures", "status"), [("preflight_denials", 403), ("preflight_failures", 500)])
def test_execute_refuses_a_secondary_backup_list_that_fails_after_the_primary_wait(
    run_preflight_fixture, preflight_hubs, tmp_path, failures, status
):
    """#680: a failed read after the wait fails closed; the eligible pre-wait inventory is not reused."""
    primary = preflight_hubs["primary"]
    secondary = preflight_hubs["secondary"]

    completed, report = _run_with_a_primary_wait(
        run_preflight_fixture,
        preflight_hubs,
        tmp_path,
        lambda: getattr(secondary, failures).add(_PATHS["backups"]),
        "passive",
    )

    _assert_refused_before_primary_prep(
        completed, report, primary, secondary, "Secondary hub Velero Backup inventory read failed ("
    )
    check = {item["id"]: item for item in report["results"]}["preflight-activation-backup-eligibility"]
    assert "eligible" not in check["message"]
    assert check["details"]["backups"] == {}


def test_execute_refuses_a_mixed_full_restore_generation_before_primary_preparation(
    run_preflight_fixture, preflight_hubs, tmp_path
):
    """#680: the full-restore same-generation rule refuses in preflight, not after primary_prep."""
    primary = preflight_hubs["primary"]
    secondary = preflight_hubs["secondary"]
    backups = secondary.preflight_inventory["backups"]
    backups[:] = [item for item in backups if not item["metadata"]["name"].startswith("acm-credentials-schedule-")]
    backups.append(_later_backup("acm-credentials-schedule"))
    overrides = _switchover_execute_overrides(preflight_hubs, tmp_path, method="full", old_hub_action="none")

    completed, report = run_preflight_fixture("passive_success.yml", overrides=overrides, playbook="switchover")

    _assert_refused_before_primary_prep(
        completed, report, primary, secondary, "mixed_backup_generation: the Backups come from different schedule runs"
    )
