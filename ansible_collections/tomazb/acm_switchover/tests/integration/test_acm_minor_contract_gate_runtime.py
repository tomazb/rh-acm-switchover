"""#418 review round 1: primary_prep refuses an unpinned ACM minor at its own entry, against fake hubs.

The shipped primary_prep role is entered directly in execute mode, with no preflight in the
play and both hubs served by a recording fake Kubernetes API. Before the fix the role read
its own k8s_info facts and patched the primary BackupSchedule; now it decides the controller
contract of both hubs from fresh strict MultiClusterHub LISTs first, and a refusal leaves
both fake hubs without a single write.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
import yaml

from ansible_collections.tomazb.acm_switchover.tests.conftest import _ansible_env
from ansible_collections.tomazb.acm_switchover.tests.integration.argocd_fake_api import write_kubeconfig
from ansible_collections.tomazb.acm_switchover.tests.integration.migration_fake_api import FakeMigrationHub
from ansible_collections.tomazb.acm_switchover.tests.settings_payloads import with_complete_settings

SCHEDULE = {
    "apiVersion": "cluster.open-cluster-management.io/v1beta1",
    "kind": "BackupSchedule",
    "metadata": {
        "name": "schedule-rhacm",
        "namespace": "open-cluster-management-backup",
        "uid": "uid-schedule",
        "resourceVersion": "11",
    },
    "spec": {"veleroSchedule": "0 */2 * * *", "veleroTtl": "120h", "useManagedServiceAccount": True},
    "status": {"phase": "Enabled"},
}


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[5]


@pytest.fixture
def hubs():
    created: list[FakeMigrationHub] = []

    def _make(primary_version: str, secondary_version: str):
        primary = FakeMigrationHub(cluster_uid="LIVE-PRIMARY", version=primary_version)
        secondary = FakeMigrationHub(cluster_uid="LIVE-SECONDARY", version=secondary_version)
        primary.schedules["schedule-rhacm"] = json.loads(json.dumps(SCHEDULE))
        created.extend([primary, secondary])
        return primary, secondary

    yield _make
    for hub in created:
        hub.close()


def _run_primary_prep(tmp_path: Path, primary: FakeMigrationHub, secondary: FakeMigrationHub):
    kubeconfigs = {}
    for role, hub in (("primary", primary), ("secondary", secondary)):
        kubeconfigs[role] = tmp_path / f"{role}.kubeconfig"
        write_kubeconfig(kubeconfigs[role], context=f"{role}-hub", server=hub.url, token="fixture-token")
    variables = {
        "acm_switchover_hubs": {
            role: {"context": f"{role}-hub", "kubeconfig": str(path)} for role, path in kubeconfigs.items()
        },
        "acm_switchover_operation": {"method": "passive", "activation_method": "patch", "old_hub_action": "secondary"},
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
    }
    playbook = tmp_path / "primary_prep.yml"
    playbook.write_text(
        yaml.safe_dump(
            [
                {
                    "hosts": "localhost",
                    "connection": "local",
                    "gather_facts": False,
                    "tasks": [
                        {
                            "name": "Enter primary_prep directly, without preflight",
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
    vars_file.write_text(yaml.safe_dump(variables, sort_keys=False), encoding="utf-8")
    completed = subprocess.run(
        ["ansible-playbook", str(playbook), "-i", "localhost,", "-e", f"@{vars_file}"],
        cwd=_repo_root(),
        capture_output=True,
        text=True,
        check=False,
        env=_ansible_env(_repo_root(), tmp_path),
        timeout=300,
    )
    return completed, completed.stdout + completed.stderr


def _backup_schedule_writes(hub: FakeMigrationHub):
    return [request for request in hub.writes if "/backupschedules" in request["path"]]


@pytest.mark.parametrize(
    ("primary_version", "secondary_version"),
    [("2.14.3", "5.1.0"), ("5.1.0", "2.14.3"), ("2.13.7", "2.13.7"), ("2.12.9", "2.12.9"), ("2.11.3", "2.11.3")],
    ids=["secondary-5.1", "primary-5.1", "both-2.13", "both-2.12", "both-2.11"],
)
def test_a_direct_primary_prep_entry_refuses_an_unpinned_minor_before_any_write(
    tmp_path, hubs, primary_version, secondary_version
):
    primary, secondary = hubs(primary_version, secondary_version)

    completed, output = _run_primary_prep(tmp_path, primary, secondary)

    assert primary.writes == [] and secondary.writes == []
    assert completed.returncode != 0
    assert "primary_prep refused before any further change" in output
    assert "unknown_acm_minor" in output


def test_a_second_multiclusterhub_refuses_before_any_write(tmp_path, hubs):
    primary, secondary = hubs("2.14.3", "2.14.3")
    secondary.extra_multiclusterhub_versions = ["5.1.0"]

    completed, output = _run_primary_prep(tmp_path, primary, secondary)

    assert primary.writes == [] and secondary.writes == []
    assert completed.returncode != 0
    assert "multiclusterhub_not_unique" in output and "found 2" in output


def test_a_pinned_minor_passes_the_gate_and_reaches_the_backup_schedule_pause(tmp_path, hubs):
    """The control case: on 2.14 the same run reaches the BackupSchedule PATCH the gate guards."""
    primary, secondary = hubs("2.14.3", "2.14.3")

    _completed, output = _run_primary_prep(tmp_path, primary, secondary)

    assert "primary_prep refused" not in output
    assert {request["method"] for request in _backup_schedule_writes(primary)} == {"PATCH"}
    assert secondary.writes == []


# -- A resumed shipped playbook: the preflight checkpoint is complete, so preflight is skipped -----

WRITE_METHODS = {"POST", "PATCH", "PUT", "DELETE"}


def _preflight_completed_checkpoint(*, restore_only: bool = False) -> dict:
    identity = {
        "primary_context": "primary-hub",
        "secondary_context": "secondary-hub",
        "primary_cluster_uid": "LIVE-PRIMARY",
        "secondary_cluster_uid": "LIVE-SECONDARY",
        "method": "passive",
        "activation_method": "patch",
        "restore_only": False,
        "old_hub_action": "secondary",
        "collection_version": "",
    }
    if restore_only:
        identity.update(primary_context="", primary_cluster_uid="", method="full", restore_only=True)
        identity.update(old_hub_action="none")
    return {
        "schema_version": "2.0",
        "phase": "preflight",
        "phase_status": "pass",
        "completed_phases": ["preflight"],
        "operational_data": {
            "expected_managed_cluster_names": [],
            "expected_managed_cluster_count": 0,
            "primary_has_observability": False,
            "secondary_has_observability": False,
        },
        "operation_identity": identity,
        "errors": [],
        "report_refs": [],
        "created_at": "2026-10-01T00:00:00+00:00",
        "updated_at": "2026-10-01T00:00:00+00:00",
    }


def _mch(version: str) -> dict:
    return {"resources": [{"metadata": {"name": "multiclusterhub"}, "status": {"currentVersion": version}}]}


def _writes(requests):
    return [request for request in requests if request["method"] in WRITE_METHODS]


def test_a_resumed_switchover_refuses_a_hub_upgraded_after_preflight(run_distinct_hub_playbook):
    """Preflight passed on 2.14 and is skipped by its checkpoint; both hubs now report 5.1.0."""
    run = run_distinct_hub_playbook(
        checkpoint_record=_preflight_completed_checkpoint(),
        variables={"acm_primary_mch_info": _mch("5.1.0"), "acm_secondary_mch_info": _mch("5.1.0")},
    )
    output = run.completed.stdout + run.completed.stderr

    # The fake hub does not serve the fixture BackupSchedule, so the mutating task itself is the
    # evidence: before the gate the run reached it; now it stops ahead of it.
    assert "primary_prep : Patch BackupSchedule to paused state]" not in output
    assert "primary_prep : Pause BackupSchedule on primary hub]" not in output
    assert _writes(run.primary_requests) == [] and _writes(run.secondary_requests) == []
    assert run.completed.returncode != 0
    assert "primary_prep refused before any further change" in output and "unknown_acm_minor" in output
    assert "primary_prep" not in run.checkpoint["completed_phases"]


def test_a_resumed_restore_only_refuses_before_the_secondary_argocd_pause(run_distinct_hub_playbook):
    from ansible_collections.tomazb.acm_switchover.tests.integration.argocd_fake_api import application

    run = run_distinct_hub_playbook(
        restore_only=True,
        secondary_applications=[application("argocd", "secondary-owned", automated=True)],
        checkpoint_record=_preflight_completed_checkpoint(restore_only=True),
        variables={
            "acm_switchover_features": {"argocd": {"manage": True, "resume_on_failure": False}},
            "acm_switchover_argocd": {"mode": "pause", "namespace": "argocd", "run_id": "gate-run"},
            "acm_secondary_mch_info": _mch("5.1.0"),
        },
    )
    output = run.completed.stdout + run.completed.stderr

    assert run.secondary_patches == [] and _writes(run.secondary_requests) == []
    assert run.completed.returncode != 0
    assert "restore_only refused before any further change" in output and "unknown_acm_minor" in output


def test_a_refused_resume_keeps_the_recorded_argocd_discovery_namespaces(run_distinct_hub_playbook):
    """CodeRabbit round: the gate refuses before primary_prep rehydrates the per-hub Argo CD
    discovery map, so the failure write must not replace the recorded map with an empty one."""
    checkpoint = _preflight_completed_checkpoint()
    recorded = {"primary": ["argocd"], "secondary": ["team-gitops"]}
    checkpoint["operational_data"]["argocd_discovery_namespaces"] = recorded
    checkpoint["operational_data"]["argocd_run_id"] = "recorded-run"
    run = run_distinct_hub_playbook(
        checkpoint_record=checkpoint,
        variables={"acm_primary_mch_info": _mch("5.1.0"), "acm_secondary_mch_info": _mch("5.1.0")},
    )
    output = run.completed.stdout + run.completed.stderr

    assert run.completed.returncode != 0
    assert "primary_prep refused before any further change" in output
    stored = run.checkpoint["operational_data"]
    assert stored["argocd_discovery_namespaces"] == recorded
    assert stored["argocd_run_id"] == "recorded-run"
    assert run.checkpoint["errors"], "the refusal is still recorded as the phase failure"


def test_a_refused_journal_free_retry_still_resumes_its_paused_applications(run_distinct_hub_playbook):
    """CodeRabbit round 2: the first attempt paused Argo CD and recorded its run_id and per-hub scope;
    the retry's gate refuses on 5.1.0. The rescue must still resume those Applications (it needs the
    rehydrated run_id) and must leave the recorded scope in place."""
    from ansible_collections.tomazb.acm_switchover.tests.integration.argocd_fake_api import application

    run_id = "first-attempt-run"
    recorded = {"primary": ["argocd"], "secondary": ["team-gitops"]}
    checkpoint = _preflight_completed_checkpoint()
    checkpoint.update(phase="primary_prep", phase_status="fail")
    checkpoint["errors"] = [{"phase": "primary_prep", "error": "first attempt failed"}]
    checkpoint["operational_data"].update(argocd_run_id=run_id, argocd_discovery_namespaces=recorded)
    run = run_distinct_hub_playbook(
        primary_applications=[application("argocd", "primary-owned", automated=False, run_id=run_id)],
        secondary_applications=[application("team-gitops", "secondary-owned", automated=False, run_id=run_id)],
        checkpoint_record=checkpoint,
        variables={
            "acm_switchover_features": {"argocd": {"manage": True, "resume_on_failure": True}},
            "acm_primary_mch_info": _mch("5.1.0"),
            "acm_secondary_mch_info": _mch("5.1.0"),
        },
    )
    output = run.completed.stdout + run.completed.stderr

    assert run.completed.returncode != 0
    assert "primary_prep refused before any further change" in output
    assert [patch["name"] for patch in run.primary_patches] == ["primary-owned"], output
    assert [patch["name"] for patch in run.secondary_patches] == ["secondary-owned"], output
    assert run.checkpoint["operational_data"]["argocd_discovery_namespaces"] == recorded
    assert run.checkpoint["operational_data"]["argocd_run_id"] == run_id
