"""Integration tests for switchover execution roles."""

from __future__ import annotations

import copy
import json
import subprocess
from pathlib import Path

import pytest
import yaml

from ansible_collections.tomazb.acm_switchover.tests.conftest import _ansible_env
from ansible_collections.tomazb.acm_switchover.tests.integration.argocd_fake_api import write_kubeconfig
from ansible_collections.tomazb.acm_switchover.tests.integration.migration_fake_api import FakeMigrationHub
from ansible_collections.tomazb.acm_switchover.tests.integration.r3_02_fake_api import FakeR302API
from ansible_collections.tomazb.acm_switchover.tests.settings_payloads import with_complete_settings

COMPACTOR_LIST_PATH = "/apis/apps/v1/namespaces/open-cluster-management-observability/statefulsets"
COMPACTOR_GET_PATH = f"{COMPACTOR_LIST_PATH}/observability-thanos-compact"
COMPACTOR_SCALE_PATH = f"{COMPACTOR_GET_PATH}/scale"


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[5]


LIVE_SCHEDULE = {
    "apiVersion": "cluster.open-cluster-management.io/v1beta1",
    "kind": "BackupSchedule",
    "metadata": {
        "name": "schedule-rhacm",
        "namespace": "open-cluster-management-backup",
        "uid": "uid-schedule",
        "resourceVersion": "11",
    },
    "spec": {"veleroSchedule": "0 */2 * * *", "veleroTtl": "120h", "paused": False},
    "status": {"phase": "Enabled"},
}


def test_execute_mode_primary_prep_without_a_live_cluster_refuses_before_its_plan(
    run_role_fixture,
):
    """Execute mode never takes pre-seeded fixtures for the #418 entry gate: without a live
    hub the MultiClusterHub read is unreadable and the role refuses before planning the pause.
    That a reachable hub on a pinned minor reaches the BackupSchedule PATCH is shown against a
    fake API in test_acm_minor_contract_gate_runtime.py."""
    completed = run_role_fixture(
        "primary_prep",
        "execute_primary_prep_mutation_plan.yml",
    )

    assert completed.returncode != 0
    assert "primary_prep refused before any further change" in completed.stdout
    assert "multiclusterhub_unreadable" in completed.stdout
    assert "Plan BackupSchedule pause operation" not in completed.stdout
    assert "Patch BackupSchedule to paused state" not in completed.stdout


@pytest.mark.parametrize(
    "stale_schedules",
    [
        [],
        [
            {
                "apiVersion": "cluster.open-cluster-management.io/v1beta1",
                "kind": "BackupSchedule",
                "metadata": {"name": "schedule-rhacm", "namespace": "open-cluster-management-backup"},
                "spec": {"veleroSchedule": "0 */2 * * *", "veleroTtl": "120h", "paused": True},
            }
        ],
    ],
    ids=["stale-empty-schedules", "stale-paused-schedule"],
)
def test_execute_mode_primary_prep_ignores_stale_preseeded_facts_and_patches_live_schedule(
    tmp_path,
    stale_schedules,
):
    """#454: pre-defined or -e-supplied MCH/BackupSchedule facts never stand in for live
    discovery or shadow fresh reads in execute mode."""
    primary = FakeMigrationHub(cluster_uid="LIVE-PRIMARY", version="2.14.3")
    secondary = FakeMigrationHub(cluster_uid="LIVE-SECONDARY", version="2.14.3")
    primary.schedules["schedule-rhacm"] = copy.deepcopy(LIVE_SCHEDULE)
    try:
        primary_kubeconfig = tmp_path / "primary.kubeconfig"
        secondary_kubeconfig = tmp_path / "secondary.kubeconfig"
        write_kubeconfig(primary_kubeconfig, context="primary-hub", server=primary.url, token="fixture-token")
        write_kubeconfig(secondary_kubeconfig, context="secondary-hub", server=secondary.url, token="fixture-token")
        variables = {
            "acm_switchover_hubs": {
                "primary": {"context": "primary-hub", "kubeconfig": str(primary_kubeconfig)},
                "secondary": {"context": "secondary-hub", "kubeconfig": str(secondary_kubeconfig)},
            },
            "acm_switchover_operation": {
                "method": "passive",
                "activation_method": "patch",
                "old_hub_action": "secondary",
            },
            "acm_switchover_execution": {
                "mode": "execute",
                "report_dir": str(tmp_path / "artifacts"),
                "checkpoint": {"enabled": False},
            },
            "acm_switchover_features": {
                "manage_auto_import_strategy": False,
                "skip_rbac_validation": True,
                "skip_observability_checks": True,
                "argocd": {"manage": False},
            },
            "acm_switchover_primary_has_observability": False,
            # Inject stale facts via -e @vars.yml (highest Ansible variable precedence).
            "acm_primary_prep_mch_info": {
                "resources": [{"metadata": {"name": "multiclusterhub"}, "status": {"currentVersion": "2.11.3"}}]
            },
            "acm_primary_prep_backup_schedules_info": {"resources": stale_schedules},
        }
        playbook = tmp_path / "primary_prep_454.yml"
        playbook.write_text(
            yaml.safe_dump(
                [
                    {
                        "hosts": "localhost",
                        "connection": "local",
                        "gather_facts": False,
                        "tasks": [
                            {
                                "name": "Run primary_prep role",
                                "ansible.builtin.include_role": {"name": "tomazb.acm_switchover.primary_prep"},
                            }
                        ],
                    }
                ],
                sort_keys=False,
            ),
            encoding="utf-8",
        )
        vars_file = tmp_path / "vars.yml"
        # A supplied settings dictionary must carry every documented key (#630).
        variables = with_complete_settings(variables)
        vars_file.write_text(json.dumps(variables), encoding="utf-8")
        completed = subprocess.run(
            ["ansible-playbook", str(playbook), "-i", "localhost,", "-e", f"@{vars_file}"],
            cwd=_repo_root(),
            capture_output=True,
            text=True,
            check=False,
            env=_ansible_env(_repo_root(), tmp_path),
            timeout=300,
        )
        primary_writes = primary.writes
        secondary_writes = secondary.writes
        primary_schedule_paused = primary.schedules["schedule-rhacm"]["spec"]["paused"]
    finally:
        primary.close()
        secondary.close()

    output = completed.stdout + completed.stderr
    assert completed.returncode == 0, output
    assert secondary_writes == []
    bs_writes = [req for req in primary_writes if "/backupschedules" in req["path"]]
    assert {req["method"] for req in bs_writes} == {"PATCH"}
    assert all(req["path"].endswith("/schedule-rhacm") for req in bs_writes)
    assert primary_schedule_paused is True


def _run_primary_prep_compactor_case(
    tmp_path: Path,
    *,
    mode: str = "execute",
    primary_has_observability: bool = True,
    skip_observability_checks: bool = False,
    serve_compactor_statefulset: bool = True,
    extra_vars: dict | None = None,
) -> tuple[subprocess.CompletedProcess[str], list[dict[str, str]], list[dict[str, str]], int]:
    primary = FakeR302API(
        backup_schedules=[copy.deepcopy(LIVE_SCHEDULE)],
        pods_follow_replicas=True,
        multiclusterhub_version="2.14.3",
        serve_compactor_statefulset=serve_compactor_statefulset,
        compactor_statefulset_name="observability-thanos-compact",
        statefulset_list_status=403,
        statefulset_verbs=("get", "patch"),
        cluster_uid="LIVE-PRIMARY",
    )
    secondary = FakeMigrationHub(cluster_uid="LIVE-SECONDARY", version="2.14.3")
    try:
        primary_kubeconfig = tmp_path / "primary.kubeconfig"
        secondary_kubeconfig = tmp_path / "secondary.kubeconfig"
        write_kubeconfig(primary_kubeconfig, context="primary-hub", server=primary.url, token="fixture-token")
        write_kubeconfig(secondary_kubeconfig, context="secondary-hub", server=secondary.url, token="fixture-token")
        variables = {
            "acm_switchover_hubs": {
                "primary": {"context": "primary-hub", "kubeconfig": str(primary_kubeconfig)},
                "secondary": {"context": "secondary-hub", "kubeconfig": str(secondary_kubeconfig)},
            },
            "acm_switchover_operation": {
                "method": "passive",
                "activation_method": "patch",
                "old_hub_action": "secondary",
            },
            "acm_switchover_execution": {
                "mode": mode,
                "report_dir": str(tmp_path / "artifacts"),
                "checkpoint": {"enabled": False},
            },
            "acm_switchover_features": {
                "manage_auto_import_strategy": False,
                "skip_rbac_validation": True,
                "skip_observability_checks": skip_observability_checks,
                "argocd": {"manage": False},
            },
            "acm_switchover_primary_has_observability": primary_has_observability,
            **(extra_vars or {}),
        }
        playbook = tmp_path / "primary_prep_755.yml"
        playbook.write_text(
            yaml.safe_dump(
                [
                    {
                        "hosts": "localhost",
                        "connection": "local",
                        "gather_facts": False,
                        "tasks": [
                            {
                                "name": "Run primary_prep role",
                                "ansible.builtin.include_role": {"name": "tomazb.acm_switchover.primary_prep"},
                            }
                        ],
                    }
                ],
                sort_keys=False,
            ),
            encoding="utf-8",
        )
        vars_file = tmp_path / "vars.yml"
        vars_file.write_text(json.dumps(with_complete_settings(variables)), encoding="utf-8")
        completed = subprocess.run(
            ["ansible-playbook", str(playbook), "-i", "localhost,", "-e", f"@{vars_file}"],
            cwd=_repo_root(),
            capture_output=True,
            text=True,
            check=False,
            env=_ansible_env(_repo_root(), tmp_path),
            timeout=300,
        )
        return completed, primary.requests, primary.writes, primary.statefulset_replicas
    finally:
        primary.close()
        secondary.close()


def test_primary_prep_compactor_discovery_uses_named_get_under_operator_rbac(tmp_path):
    """#755: compactor discovery uses named GET and works when operator RBAC denies LIST on statefulsets."""
    completed, requests, writes, replicas = _run_primary_prep_compactor_case(tmp_path)

    output = completed.stdout + completed.stderr
    assert completed.returncode == 0, output
    assert any(req["method"] == "GET" and req["path"] == COMPACTOR_GET_PATH for req in requests), requests
    assert not any(req["method"] == "GET" and req["path"] == COMPACTOR_LIST_PATH for req in requests), requests
    assert any(req["method"] == "PATCH" and req["path"] == COMPACTOR_SCALE_PATH for req in writes), writes
    assert replicas == 0


def test_primary_prep_skips_compactor_discovery_when_primary_has_no_observability(tmp_path):
    """#755: hubs without Observability skip compactor StatefulSet discovery even when checks are enabled."""
    completed, requests, writes, _replicas = _run_primary_prep_compactor_case(
        tmp_path,
        primary_has_observability=False,
        skip_observability_checks=False,
        serve_compactor_statefulset=False,
    )

    output = completed.stdout + completed.stderr
    assert completed.returncode == 0, output
    assert not any("open-cluster-management-observability" in req["path"] for req in requests), requests
    assert not any("statefulsets" in req["path"] for req in requests), requests
    assert not any("statefulsets" in req["path"] for req in writes), writes


@pytest.mark.parametrize(
    "stale_compactor",
    [
        {"resources": []},
        {
            "resources": [
                {
                    "apiVersion": "apps/v1",
                    "kind": "StatefulSet",
                    "metadata": {
                        "name": "wrong-compactor",
                        "namespace": "open-cluster-management-observability",
                    },
                }
            ]
        },
    ],
    ids=["stale-empty-compactor", "stale-wrong-compactor-name"],
)
def test_execute_mode_primary_prep_overrides_stale_compactor_extra_var_with_live_read(
    tmp_path,
    stale_compactor,
):
    """#506 + #755: execute mode ignores -e acm_primary_compactor_info and scales the live compactor."""
    completed, requests, writes, replicas = _run_primary_prep_compactor_case(
        tmp_path,
        extra_vars={"acm_primary_compactor_info": stale_compactor},
    )

    output = completed.stdout + completed.stderr
    assert completed.returncode == 0, output
    assert any(req["method"] == "GET" and req["path"] == COMPACTOR_GET_PATH for req in requests), requests
    assert not any(req["method"] == "GET" and req["path"] == COMPACTOR_LIST_PATH for req in requests), requests
    scale_writes = [req for req in writes if "/statefulsets/" in req["path"]]
    assert [req["path"] for req in scale_writes] == [COMPACTOR_SCALE_PATH]
    assert replicas == 0


def test_execute_mode_primary_prep_fails_when_live_compactor_absent_despite_preseeded_extra_var(tmp_path):
    """#506 + #755: live 404 overrides a pre-seeded -e compactor fixture in execute mode and fails closed."""
    completed, requests, writes, _replicas = _run_primary_prep_compactor_case(
        tmp_path,
        serve_compactor_statefulset=False,
        extra_vars={
            "acm_primary_compactor_info": {
                "resources": [
                    {
                        "apiVersion": "apps/v1",
                        "kind": "StatefulSet",
                        "metadata": {
                            "name": "forged-compactor",
                            "namespace": "open-cluster-management-observability",
                        },
                    }
                ]
            }
        },
    )

    output = completed.stdout + completed.stderr
    assert completed.returncode != 0, output
    assert "Thanos compactor StatefulSet was not found" in output
    assert any(req["method"] == "GET" and req["path"] == COMPACTOR_GET_PATH for req in requests), requests
    assert not any(req["method"] == "GET" and req["path"] == COMPACTOR_LIST_PATH for req in requests), requests
    assert not any("/statefulsets/" in req["path"] for req in writes), writes


def test_dry_run_primary_prep_uses_preseeded_compactor_fixture_without_live_read(tmp_path):
    """#506: preview (dry_run) mode may still consume a pre-seeded acm_primary_compactor_info fixture."""
    pinned_mch = {
        "read_status": "ok",
        "resources": [{"metadata": {"name": "multiclusterhub"}, "status": {"currentVersion": "2.14.3"}}],
        "resource_version": "1",
    }
    completed, requests, writes, _replicas = _run_primary_prep_compactor_case(
        tmp_path,
        mode="dry_run",
        serve_compactor_statefulset=False,
        extra_vars={
            "acm_primary_prep_mch_info": {"resources": [{"status": {"currentVersion": "2.14.3"}}]},
            "acm_primary_prep_backup_schedules_info": {"resources": [copy.deepcopy(LIVE_SCHEDULE)]},
            "acm_primary_compactor_info": {
                "resources": [
                    {
                        "apiVersion": "apps/v1",
                        "kind": "StatefulSet",
                        "metadata": {
                            "name": "observability-thanos-compact",
                            "namespace": "open-cluster-management-observability",
                        },
                    }
                ]
            },
            "acm_switchover_test_overrides": {
                "migration_reads": {key: pinned_mch for key in ("primary_multiclusterhubs", "multiclusterhubs")}
            },
        },
    )

    output = completed.stdout + completed.stderr
    assert completed.returncode == 0, output
    assert not any("statefulsets" in req["path"] for req in requests), requests
    assert writes == [], writes


def test_primary_prep_and_activation_fixture_pass(run_switchover_fixture):
    completed, report = run_switchover_fixture("passive_activation_success.yml")
    assert completed.returncode == 0
    assert report.get("phases", {}).get("primary_prep", {}).get("status") == "pass"
    assert report.get("phases", {}).get("activation", {}).get("status") == "pass"


def test_post_activation_dry_run_fixture_reports_skip(run_switchover_fixture):
    completed, report = run_switchover_fixture("post_activation_dry_run_skip.yml")
    assert completed.returncode == 0
    assert report["phases"]["post_activation"]["status"] == "skipped"
    assert report["phases"]["post_activation"]["reason"] == "dry_run"


def test_restore_activation_fixture_reports_delete_and_create_plan(
    run_switchover_fixture,
):
    completed, report = run_switchover_fixture("restore_activation_success.yml")
    assert completed.returncode == 0
    assert report["phases"]["activation"]["status"] == "pass"
    # A dry run predicts the journaled transaction and records nothing.
    assert report["phases"]["activation"]["operation"]["mutation_kind"] == "passive_restore"
    assert report["phases"]["activation"]["operation"]["journaled"] is False
    assert report["phases"]["activation"]["wait_target"]["name"] == "restore-acm-activate"
    assert "Would journal the passive_restore migration evidence" in completed.stdout


def test_stale_preflight_restore_facts_do_not_allow_failed_live_activation_restore(
    run_switchover_fixture,
):
    completed, report = run_switchover_fixture("stale_preflight_live_activation_failure.yml")
    assert completed.returncode != 0
    assert "Passive sync restore not ready: Failed" in completed.stdout
    assert "Freeze the controller-predicted Backups into a migration journal" not in completed.stdout
    assert report.get("phases", {}).get("activation") is None


def test_full_activation_fixture_reports_full_restore_plan(run_switchover_fixture):
    completed, report = run_switchover_fixture("full_activation_success.yml")
    assert completed.returncode == 0
    assert report["phases"]["activation"]["status"] == "pass"
    assert report["phases"]["activation"]["operation"]["mutation_kind"] == "full_restore"
    assert report["phases"]["activation"]["wait_target"]["name"] == "restore-acm-full"


def test_finalization_fixture_reports_enable_backup_operation(run_switchover_fixture):
    completed, report = run_switchover_fixture("finalization_backup_recovery.yml")
    assert completed.returncode == 0
    assert report["phases"]["finalization"]["status"] == "pass"
    assert report["phases"]["finalization"]["enable_backups"]["operation"]["action"] == "patch"


def test_finalization_plans_no_collision_repair_for_a_healthy_enabled_schedule(
    run_switchover_fixture,
):
    """#341 option B: a preview of a healthy, enabled BackupSchedule plans no delete and re-create."""
    completed, report = run_switchover_fixture("finalization_noop.yml")
    assert completed.returncode == 0
    assert report["phases"]["finalization"]["status"] == "pass"
    assert report["phases"]["finalization"]["enable_backups"]["operation"]["action"] == "none"
    repair = report["phases"]["finalization"]["backup_schedule_collision_repair"]
    assert repair["changed"] is False
    assert repair["planned_action"] == "none"
    assert "No BackupSchedule collision repair planned:" in repair["message"]
    assert "does not report BackupCollision" in repair["message"]


def test_dry_run_completes_when_the_new_hub_has_no_backup_schedule(run_switchover_fixture):
    """#636: before a first switchover the new hub may have no BackupSchedule. The dry run plans to
    create it from the primary's saved copy, so there is nothing to check for a collision yet."""
    completed, report = run_switchover_fixture(
        "passive_activation_success.yml",
        vars_overrides={"acm_secondary_backup_schedules_info": {"resources": []}},
    )

    assert completed.returncode == 0, completed.stdout + completed.stderr
    finalization = report["phases"]["finalization"]
    assert finalization["status"] == "pass"
    planned = finalization["enable_backups"]["operation"]
    assert planned["action"] == "create"
    assert planned["body"]["metadata"]["name"] == "acm-hub-backup"
    assert planned["body"]["spec"]["paused"] is False
    repair = finalization["backup_schedule_collision_repair"]
    assert repair["changed"] is False
    assert repair["status"] == "skipped"
    assert repair["reason"] == "dry_run"
    assert repair["planned_action"] == "none"
    assert "No BackupSchedule to check for BackupCollision" in repair["message"]


def test_switchover_invalid_report_dir_fails_without_writing_report(
    run_switchover_fixture,
):
    completed, report = run_switchover_fixture("invalid_report_dir.yml")
    assert completed.returncode != 0
    assert report == {}
    assert "Path traversal attempt" in completed.stdout or "Path traversal attempt" in completed.stderr


def test_switchover_playbook_rejects_restore_only_mode(run_switchover_fixture):
    completed, report = run_switchover_fixture("restore_only_rejected.yml")
    assert completed.returncode != 0
    assert report == {}
    assert "restore_only mode must use" in completed.stdout or "restore_only mode must use" in completed.stderr
    assert "Run primary prep" not in completed.stdout
