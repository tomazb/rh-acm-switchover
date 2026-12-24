"""Runtime integration tests proving restore_only.yml pins beat CLI -e extra_vars (#448)."""

from __future__ import annotations

import json
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest
import yaml

from ansible_collections.tomazb.acm_switchover.tests.conftest import _ansible_env
from ansible_collections.tomazb.acm_switchover.tests.integration.argocd_fake_api import (
    FakeArgoCDHub,
    application,
    write_kubeconfig,
)
from ansible_collections.tomazb.acm_switchover.tests.integration.migration_fake_api import LEGACY_INVENTORY
from ansible_collections.tomazb.acm_switchover.tests.settings_payloads import complete_settings, with_complete_settings

PLAYBOOK_PATH = "ansible_collections/tomazb/acm_switchover/playbooks/restore_only.yml"


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[5]


def _output(completed: subprocess.CompletedProcess[str]) -> str:
    return f"{completed.stdout}\n{completed.stderr}"


def _setup_hubs(
    tmp_path: Path,
    *,
    primary_apps: list[dict] | None = None,
    secondary_apps: list[dict] | None = None,
    secondary_mch_version: str = "2.14.2",
    include_primary_in_hubs: bool = False,
) -> tuple[FakeArgoCDHub, FakeArgoCDHub, dict[str, dict[str, str]]]:
    primary = FakeArgoCDHub(cluster_uid="LIVE-PRIMARY", applications=list(primary_apps or []))
    secondary = FakeArgoCDHub(cluster_uid="LIVE-SECONDARY", applications=list(secondary_apps or []))
    secondary.multiclusterhubs = [
        {"metadata": {"name": "multiclusterhub"}, "status": {"currentVersion": secondary_mch_version}}
    ]
    secondary.preflight_inventory = {
        "mch": [{"metadata": {"name": "multiclusterhub"}, "status": {"currentVersion": secondary_mch_version}}],
        "namespace": [
            {"metadata": {"name": "open-cluster-management"}},
            {"metadata": {"name": "open-cluster-management-backup"}},
        ],
        "bsl": [{"metadata": {"name": "acm-bsl"}, "status": {"phase": "Available"}}],
    }

    secondary_kc = tmp_path / "secondary.kubeconfig"
    write_kubeconfig(secondary_kc, context="secondary-hub", server=secondary.url, token="fixture-token")
    primary_entry = {"context": "", "kubeconfig": ""}
    if include_primary_in_hubs:
        primary_kc = tmp_path / "primary.kubeconfig"
        write_kubeconfig(primary_kc, context="primary-hub", server=primary.url, token="fixture-token")
        primary_entry = {"context": "primary-hub", "kubeconfig": str(primary_kc)}
    hubs = {
        "primary": primary_entry,
        "secondary": {"context": "secondary-hub", "kubeconfig": str(secondary_kc)},
    }
    return primary, secondary, hubs


def _base_vars(tmp_path: Path, hubs: dict[str, dict[str, str]], *, mode: str = "execute") -> tuple[dict, Path, Path]:
    checkpoint_path = tmp_path / "checkpoint.json"
    report_dir = tmp_path / "artifacts"
    payload = {
        "acm_switchover_hubs": hubs,
        "acm_switchover_execution": {
            "mode": mode,
            "run_id": "restore-only-e-test",
            "report_dir": str(report_dir),
            "checkpoint": {
                "enabled": True,
                "backend": "file",
                "path": str(checkpoint_path),
            },
        },
        "acm_switchover_features": {
            "manage_auto_import_strategy": False,
            "skip_rbac_validation": True,
            "skip_observability_checks": True,
            "skip_gitops_check": True,
            "argocd": {"manage": False},
        },
        "ansible_python_interpreter": sys.executable,
    }
    # A supplied settings dictionary must carry every documented key (#630).
    return with_complete_settings(payload), checkpoint_path, report_dir


def _run_restore_only(
    tmp_path: Path,
    vars_payload: dict,
    *,
    extra_vars_args: list[str],
) -> subprocess.CompletedProcess[str]:
    vars_file = tmp_path / "vars.yml"
    vars_file.write_text(yaml.safe_dump(vars_payload, sort_keys=False), encoding="utf-8")
    cmd = [
        "ansible-playbook",
        PLAYBOOK_PATH,
        "-i",
        "localhost,",
        "-c",
        "local",
        "-e",
        f"@{vars_file}",
    ]
    for item in extra_vars_args:
        cmd.extend(["-e", item])
    return subprocess.run(
        cmd,
        cwd=_repo_root(),
        capture_output=True,
        text=True,
        check=False,
        env=_ansible_env(_repo_root(), tmp_path),
        timeout=300,
    )


@pytest.mark.parametrize(
    "cli_operation",
    [
        {"manage_auto_import_strategy": True},
        {"allow_zero_managed_clusters": True},
        {},
        {"restore_only": False, "method": "passive", "old_hub_action": "decommission"},
    ],
    ids=["manage-auto-import", "allow-zero", "defaults", "conflicting-pins"],
)
def test_restore_only_pins_beat_cli_extra_vars_on_fresh_execute(tmp_path, cli_operation):
    # A supplied operation is complete (#630); the playbook's pins still beat its values.
    primary, secondary, hubs = _setup_hubs(tmp_path)
    try:
        vars_payload, checkpoint_path, _report_dir = _base_vars(tmp_path, hubs, mode="execute")
        completed = _run_restore_only(
            tmp_path,
            vars_payload,
            extra_vars_args=[
                json.dumps({"acm_switchover_operation": complete_settings("acm_switchover_operation", cli_operation)})
            ],
        )
    finally:
        primary_requests = primary.requests
        primary.close()
        secondary.close()

    output = _output(completed)
    assert primary_requests == []
    assert "restore_only requires" not in output
    assert checkpoint_path.exists(), output
    identity = json.loads(checkpoint_path.read_text(encoding="utf-8"))["operation_identity"]
    assert identity["restore_only"] is True
    assert identity["method"] == "full"
    assert identity["old_hub_action"] == "none"
    assert identity["primary_context"] == ""
    assert identity["primary_cluster_uid"] == ""


@pytest.mark.parametrize(
    "cli_operation",
    [
        {"manage_auto_import_strategy": True},
        {"allow_zero_managed_clusters": True},
        {},
        {"restore_only": False, "method": "passive", "old_hub_action": "decommission"},
    ],
    ids=["partial-manage-auto-import", "partial-allow-zero", "empty-map", "conflicting-pins"],
)
def test_restore_only_refuses_a_partial_cli_operation_before_any_hub_request(tmp_path, cli_operation):
    # #630: the playbook's pins used to fill a partial operation in; a partly supplied
    # operation is now refused before any read, naming the keys it lacks.
    primary, secondary, hubs = _setup_hubs(tmp_path)
    try:
        vars_payload, checkpoint_path, _report_dir = _base_vars(tmp_path, hubs, mode="execute")
        completed = _run_restore_only(
            tmp_path,
            vars_payload,
            extra_vars_args=[json.dumps({"acm_switchover_operation": cli_operation})],
        )
    finally:
        primary_requests = primary.requests
        secondary_requests = secondary.requests
        primary.close()
        secondary.close()

    output = _output(completed)
    assert completed.returncode != 0, output
    assert "acm_switchover_operation is missing " in output, output
    missing = output.split("acm_switchover_operation is missing ", 1)[1].split(".", 1)[0]
    assert "activation_method" in missing
    assert primary_requests == []
    assert secondary_requests == []
    assert not checkpoint_path.exists()


def test_resumed_restore_only_accepts_checkpoint_and_reaches_minor_gate_with_conflicting_extra_vars(tmp_path):
    primary, secondary, hubs = _setup_hubs(
        tmp_path,
        secondary_apps=[application("argocd", "secondary-owned", automated=True)],
        secondary_mch_version="5.1.0",
    )
    vars_payload, checkpoint_path, _report_dir = _base_vars(tmp_path, hubs, mode="execute")
    vars_payload["acm_switchover_features"]["argocd"] = {"manage": True, "resume_on_failure": False}
    vars_payload["acm_switchover_argocd"] = {"mode": "pause", "namespace": "argocd", "run_id": "resume-e-test"}
    vars_payload["acm_secondary_mch_info"] = {
        "resources": [{"metadata": {"name": "multiclusterhub"}, "status": {"currentVersion": "5.1.0"}}]
    }
    checkpoint_path.write_text(
        json.dumps(
            {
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
                "operation_identity": {
                    "primary_context": "",
                    "secondary_context": "secondary-hub",
                    "primary_cluster_uid": "",
                    "secondary_cluster_uid": "LIVE-SECONDARY",
                    "method": "full",
                    "activation_method": "patch",
                    "restore_only": True,
                    "old_hub_action": "none",
                    "collection_version": "",
                },
                "errors": [],
                "report_refs": [],
                "created_at": "2026-10-01T00:00:00+00:00",
                "updated_at": "2026-10-01T00:00:00+00:00",
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    conflicting = complete_settings(
        "acm_switchover_operation", {"restore_only": False, "method": "passive", "old_hub_action": "decommission"}
    )
    try:
        completed = _run_restore_only(
            tmp_path,
            vars_payload,
            extra_vars_args=[json.dumps({"acm_switchover_operation": conflicting})],
        )
    finally:
        primary_requests = primary.requests
        secondary_writes = secondary.writes
        primary.close()
        secondary.close()

    output = _output(completed)
    assert completed.returncode != 0
    assert primary_requests == []
    assert secondary_writes == []
    assert "operation identity" not in output.lower(), output
    assert "restore_only refused before any further change" in output


def test_restore_only_preserves_and_validates_caller_operation_fields_under_extra_vars(tmp_path):
    primary, secondary, hubs = _setup_hubs(tmp_path)
    try:
        vars_payload, _checkpoint_path, report_dir = _base_vars(tmp_path, hubs, mode="validate")
        completed = _run_restore_only(
            tmp_path,
            vars_payload,
            extra_vars_args=[
                json.dumps(
                    {
                        "acm_switchover_operation": complete_settings(
                            "acm_switchover_operation", {"min_managed_clusters": -1}
                        )
                    }
                )
            ],
        )
    finally:
        primary_requests = primary.requests
        primary.close()
        secondary.close()

    assert completed.returncode != 0
    assert primary_requests == []
    report_path = report_dir / "preflight-report.json"
    combined = _output(completed) + (report_path.read_text(encoding="utf-8") if report_path.exists() else "")
    assert "min_managed_clusters must be a non-negative integer" in combined


def test_effective_operation_overrides_conflicting_extra_var_and_preserves_allow_zero_in_expectation(tmp_path):
    out_file = tmp_path / "expectation.json"
    harness = tmp_path / "expectation-harness.yml"
    harness.write_text(
        yaml.safe_dump(
            [
                {
                    "hosts": "localhost",
                    "connection": "local",
                    "gather_facts": False,
                    "vars": {
                        "_acm_effective_operation": (
                            "{{ (acm_switchover_operation | default({}, true)) "
                            "| combine({'restore_only': true, 'method': 'full', 'old_hub_action': 'none'}) }}"
                        ),
                    },
                    "tasks": [
                        {
                            "name": "Resolve managed cluster expectation",
                            "ansible.builtin.include_role": {
                                "name": "tomazb.acm_switchover.common",
                                "tasks_from": "resolve_managed_cluster_expectation",
                            },
                            "vars": {
                                "acm_switchover_managed_cluster_expectation_mode": "post_activation_verify",
                            },
                        },
                        {
                            "name": "Record expectation facts",
                            "ansible.builtin.copy": {
                                "dest": str(out_file),
                                "content": (
                                    "{{ {'min': (acm_switchover_resolved_min_managed_clusters | int), "
                                    "'allow_zero': acm_switchover_resolved_allow_zero_managed_clusters, "
                                    "'names': acm_switchover_resolved_expected_managed_cluster_names} | to_json }}"
                                ),
                            },
                        },
                    ],
                }
            ],
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    vars_file = tmp_path / "vars.yml"
    vars_file.write_text(
        yaml.safe_dump(
            {
                "ansible_python_interpreter": sys.executable,
                "acm_switchover_expected_managed_cluster_names": ["primary-stale-cluster"],
                "acm_switchover_expected_managed_cluster_count": 0,
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    completed = subprocess.run(
        [
            "ansible-playbook",
            str(harness),
            "-i",
            "localhost,",
            "-c",
            "local",
            "-e",
            f"@{vars_file}",
            "-e",
            json.dumps({"acm_switchover_operation": {"restore_only": False, "allow_zero_managed_clusters": True}}),
        ],
        cwd=_repo_root(),
        capture_output=True,
        text=True,
        check=False,
        env=_ansible_env(_repo_root(), tmp_path),
        timeout=120,
    )

    assert completed.returncode == 0, _output(completed)
    recorded = json.loads(out_file.read_text(encoding="utf-8"))
    assert recorded["allow_zero"] is True
    assert recorded["min"] == 0
    assert recorded["names"] == []


@pytest.mark.parametrize(
    "bad_extra_var",
    [
        "acm_switchover_operation=invalid",
        json.dumps({"acm_switchover_operation": None}),
        json.dumps({"acm_switchover_operation": ["bad"]}),
    ],
    ids=["string", "null", "list"],
)
def test_restore_only_rejects_non_mapping_operation_extra_var_before_any_hub_request(tmp_path, bad_extra_var):
    primary, secondary, hubs = _setup_hubs(tmp_path, include_primary_in_hubs=True)
    try:
        vars_payload, checkpoint_path, _report_dir = _base_vars(tmp_path, hubs, mode="execute")
        completed = _run_restore_only(tmp_path, vars_payload, extra_vars_args=[bad_extra_var])
    finally:
        primary_requests = primary.requests
        secondary_requests = secondary.requests
        primary.close()
        secondary.close()

    assert completed.returncode != 0
    assert "acm_switchover_operation must be a mapping when provided." in _output(completed)
    assert primary_requests == []
    assert secondary_requests == []
    assert not checkpoint_path.exists()


@pytest.mark.parametrize(
    "bad_effective_op",
    [
        "_acm_effective_operation=invalid",
        json.dumps({"_acm_effective_operation": {}}),
        json.dumps({"_acm_effective_operation": {"restore_only": False, "method": "full", "old_hub_action": "none"}}),
        json.dumps({"_acm_effective_operation": {"restore_only": True, "method": "passive", "old_hub_action": "none"}}),
        json.dumps(
            {"_acm_effective_operation": {"restore_only": True, "method": "full", "old_hub_action": "decommission"}}
        ),
    ],
    ids=["string", "empty-map", "restore-only-false", "method-passive", "old-hub-decommission"],
)
def test_restore_only_rejects_extra_var_override_of_effective_operation_before_hub_requests(tmp_path, bad_effective_op):
    primary, secondary, hubs = _setup_hubs(tmp_path)
    try:
        vars_payload, checkpoint_path, _report_dir = _base_vars(tmp_path, hubs, mode="execute")
        completed = _run_restore_only(tmp_path, vars_payload, extra_vars_args=[bad_effective_op])
    finally:
        primary_requests = primary.requests
        secondary_requests = secondary.requests
        primary.close()
        secondary.close()

    assert completed.returncode != 0
    assert "Do not override _acm_effective_operation." in _output(completed)
    assert primary_requests == []
    assert secondary_requests == []
    assert not checkpoint_path.exists()


def _seed_two_hub_preflight_inventories(primary: FakeArgoCDHub, secondary: FakeArgoCDHub) -> None:
    common_namespaces = [
        {"metadata": {"name": "open-cluster-management"}},
        {"metadata": {"name": "open-cluster-management-backup"}},
        {"metadata": {"name": "open-cluster-management-observability"}},
    ]
    common_dpa = [{"metadata": {"name": "oadp"}, "status": {"conditions": [{"type": "Reconciled", "status": "True"}]}}]
    common_pods = [{"metadata": {"name": "velero", "labels": {"app.kubernetes.io/name": "velero"}}}]
    common_backups = [
        {
            "metadata": {
                "name": "acm-backup-20240101",
                "creationTimestamp": "2024-01-01T00:00:00Z",
                "labels": {"cluster.open-cluster-management.io/backup-schedule-type": "managedClusters"},
            },
            "status": {"phase": "Completed", "completionTimestamp": "2024-01-01T00:05:00Z"},
        }
    ]
    common_bsl = [{"metadata": {"name": "acm-bsl"}, "status": {"phase": "Available"}}]
    primary.preflight_inventory = {
        "mch": [{"metadata": {"name": "multiclusterhub"}, "status": {"currentVersion": "2.14.2"}}],
        "namespace": common_namespaces,
        "velero_pods": common_pods,
        "dpa": common_dpa,
        "backups": common_backups,
        "bsl": common_bsl,
        "backup_schedules": [
            {"metadata": {"name": "schedule-acm"}, "spec": {"useManagedServiceAccount": True}},
        ],
        "cluster_deployments": [
            {"metadata": {"name": "cluster-a"}, "spec": {"preserveOnDelete": True}},
        ],
        "managed_cluster_backups": [{"metadata": {"name": "cluster-a-backup"}}],
        "managed_clusters": [
            {
                "metadata": {"name": "cluster-a", "creationTimestamp": "2023-12-01T00:00:00Z"},
                "status": {"conditions": [{"type": "ManagedClusterJoined", "status": "True"}]},
            }
        ],
    }
    secondary.preflight_inventory = {
        "mch": [{"metadata": {"name": "multiclusterhub"}, "status": {"currentVersion": "2.14.2"}}],
        "namespace": common_namespaces,
        "velero_pods": common_pods,
        "dpa": common_dpa,
        "backups": LEGACY_INVENTORY,
        "bsl": common_bsl,
        "restore": [
            {
                "metadata": {"name": "restore-acm-passive-sync"},
                "spec": {"syncRestoreWithNewBackups": True},
                "status": {"phase": "Enabled"},
            }
        ],
    }


def _run_multiplay_playbook(
    tmp_path: Path,
    plays: list[dict[str, Any]],
    common_vars: dict[str, Any],
    *,
    extra_vars_args: Sequence[str] = (),
) -> subprocess.CompletedProcess[str]:
    multiplay_path = tmp_path / "multiplay.yml"
    multiplay_path.write_text(yaml.safe_dump(plays, sort_keys=False), encoding="utf-8")
    vars_file = tmp_path / "multiplay-vars.yml"
    vars_file.write_text(yaml.safe_dump(common_vars, sort_keys=False), encoding="utf-8")
    cmd = [
        "ansible-playbook",
        str(multiplay_path),
        "-i",
        "localhost,",
        "-c",
        "local",
        "-e",
        f"@{vars_file}",
    ]
    for item in extra_vars_args:
        cmd.extend(["-e", item])
    return subprocess.run(
        cmd,
        cwd=_repo_root(),
        capture_output=True,
        text=True,
        check=False,
        env=_ansible_env(_repo_root(), tmp_path),
        timeout=300,
    )


def test_restore_only_pins_do_not_leak_into_subsequent_two_hub_preflight_play(tmp_path):
    primary, secondary, two_hubs = _setup_hubs(tmp_path, include_primary_in_hubs=True)
    _seed_two_hub_preflight_inventories(primary, secondary)
    restore_report_dir = tmp_path / "restore-only-artifacts"
    preflight_report_dir = tmp_path / "preflight-artifacts"
    secondary_only_hubs = {"primary": {"context": "", "kubeconfig": ""}, "secondary": two_hubs["secondary"]}

    common_vars = with_complete_settings(
        {
            "ansible_python_interpreter": sys.executable,
            "acm_switchover_features": {
                "manage_auto_import_strategy": False,
                "token_expiry_warning_hours": 4,
                "skip_rbac_validation": True,
                "skip_observability_checks": True,
                "skip_gitops_check": True,
                "argocd": {"manage": False},
            },
        }
    )
    plays: list[dict[str, Any]] = [
        {
            "name": "Play 1 restore-only validate",
            "ansible.builtin.import_playbook": str(_repo_root() / PLAYBOOK_PATH),
            "vars": {
                "acm_switchover_hubs": secondary_only_hubs,
                "acm_switchover_execution": complete_settings(
                    "acm_switchover_execution",
                    {
                        "mode": "validate",
                        "run_id": "play1-restore-only",
                        "report_dir": str(restore_report_dir),
                        "checkpoint": {"enabled": False},
                    },
                ),
                "acm_switchover_test_overrides": {
                    "non_live_hub_identities": {"secondary": {"cluster_uid": "LIVE-SECONDARY"}},
                },
            },
        },
        {
            "name": "Play 2 two-hub preflight validate",
            "ansible.builtin.import_playbook": str(
                _repo_root() / "ansible_collections/tomazb/acm_switchover/playbooks/preflight.yml"
            ),
            "vars": {
                "acm_switchover_hubs": two_hubs,
                "acm_switchover_operation": complete_settings(
                    "acm_switchover_operation",
                    {
                        "restore_only": False,
                        "method": "passive",
                        "activation_method": "patch",
                        "old_hub_action": "secondary",
                        "allow_zero_managed_clusters": True,
                    },
                ),
                "acm_switchover_execution": complete_settings(
                    "acm_switchover_execution",
                    {
                        "mode": "validate",
                        "run_id": "play2-preflight",
                        "report_dir": str(preflight_report_dir),
                        "checkpoint": {"enabled": False},
                    },
                ),
                "acm_switchover_test_overrides": {
                    "non_live_hub_identities": {
                        "primary": {"cluster_uid": "LIVE-PRIMARY"},
                        "secondary": {"cluster_uid": "LIVE-SECONDARY"},
                    },
                    "migration_reads": {
                        "primary_managedclusters": {
                            "read_status": "ok",
                            "resources": primary.preflight_inventory["managed_clusters"],
                            "resource_version": "1",
                        }
                    },
                },
            },
        },
    ]

    try:
        completed = _run_multiplay_playbook(tmp_path, plays, common_vars)
    finally:
        primary_requests = primary.requests
        primary.close()
        secondary.close()

    output = _output(completed)
    assert completed.returncode == 0, output
    assert "restore_only requires" not in output
    assert primary_requests != []
    play1_preflight = json.loads((restore_report_dir / "preflight-report.json").read_text(encoding="utf-8"))
    play2_preflight = json.loads((preflight_report_dir / "preflight-report.json").read_text(encoding="utf-8"))
    assert play1_preflight["status"] == "pass"
    assert play2_preflight["status"] == "pass"


def test_restore_only_pins_do_not_leak_into_subsequent_direct_role_expectation_play(tmp_path):
    primary, secondary, two_hubs = _setup_hubs(tmp_path)
    _seed_two_hub_preflight_inventories(primary, secondary)
    restore_report_dir = tmp_path / "restore-only-artifacts"
    out_file = tmp_path / "expectation-after-restore-only.json"

    common_vars = with_complete_settings(
        {
            "ansible_python_interpreter": sys.executable,
            "acm_switchover_features": {
                "manage_auto_import_strategy": False,
                "token_expiry_warning_hours": 4,
                "skip_rbac_validation": True,
                "skip_observability_checks": True,
                "skip_gitops_check": True,
                "argocd": {"manage": False},
            },
        }
    )
    plays: list[dict[str, Any]] = [
        {
            "name": "Play 1 restore-only validate",
            "ansible.builtin.import_playbook": str(_repo_root() / PLAYBOOK_PATH),
            "vars": {
                "acm_switchover_hubs": two_hubs,
                "acm_switchover_execution": complete_settings(
                    "acm_switchover_execution",
                    {
                        "mode": "validate",
                        "run_id": "play1-restore-only",
                        "report_dir": str(restore_report_dir),
                        "checkpoint": {"enabled": False},
                    },
                ),
                "acm_switchover_test_overrides": {
                    "non_live_hub_identities": {"secondary": {"cluster_uid": "LIVE-SECONDARY"}},
                },
            },
        },
        {
            "name": "Play 2 direct common resolve_managed_cluster_expectation",
            "hosts": "localhost",
            "connection": "local",
            "gather_facts": False,
            "vars": {
                "acm_switchover_operation": {"restore_only": False},
            },
            "pre_tasks": [
                {
                    # Play 1 preflight published localhost facts for expected ManagedClusters; reset
                    # those caller inputs while leaving acm_switchover_operation solely in play vars.
                    "name": "Provide caller ManagedCluster expectation inputs for Play 2",
                    "ansible.builtin.set_fact": {
                        "acm_switchover_expected_managed_cluster_names": ["cluster-a"],
                        "acm_switchover_expected_managed_cluster_count": 1,
                    },
                }
            ],
            "tasks": [
                {
                    "name": "Resolve managed cluster expectation after restore-only play",
                    "ansible.builtin.include_role": {
                        "name": "tomazb.acm_switchover.common",
                        "tasks_from": "resolve_managed_cluster_expectation",
                    },
                    "vars": {
                        "acm_switchover_managed_cluster_expectation_mode": "post_activation_verify",
                    },
                },
                {
                    "name": "Record expectation facts",
                    "ansible.builtin.copy": {
                        "dest": str(out_file),
                        "content": (
                            "{{ {'effective_defined': (_acm_effective_operation is defined), "
                            "'min': (acm_switchover_resolved_min_managed_clusters | int), "
                            "'allow_zero': acm_switchover_resolved_allow_zero_managed_clusters, "
                            "'names': acm_switchover_resolved_expected_managed_cluster_names} | to_json }}"
                        ),
                    },
                },
            ],
        },
    ]

    try:
        completed = _run_multiplay_playbook(tmp_path, plays, common_vars)
    finally:
        primary.close()
        secondary.close()

    assert completed.returncode == 0, _output(completed)
    recorded = json.loads(out_file.read_text(encoding="utf-8"))
    assert recorded["effective_defined"] is False
    assert recorded["names"] == ["cluster-a"]
    assert recorded["min"] == 1
    assert recorded["allow_zero"] is False


def test_checkpoint_phase_reset_templates_play_vars_effective_operation(tmp_path):
    """A reset binds at the identity barrier, with the operation argument the preflight role passes."""
    barrier_tasks = yaml.safe_load(
        (
            _repo_root() / "ansible_collections/tomazb/acm_switchover/roles/preflight/tasks/identity_barrier.yml"
        ).read_text(encoding="utf-8")
    )
    (barrier,) = [
        task["tomazb.acm_switchover.checkpoint_phase"]
        for task in barrier_tasks
        if "tomazb.acm_switchover.checkpoint_phase" in task
    ]
    primary, secondary, hubs = _setup_hubs(tmp_path)
    checkpoint_path = tmp_path / "checkpoint.json"
    checkpoint_path.write_text(
        json.dumps(
            {
                "schema_version": "2.0",
                "phase": "preflight",
                "phase_status": "pass",
                "completed_phases": ["preflight"],
                "operational_data": {},
                "errors": [],
                "report_refs": [],
                "created_at": "2026-10-01T00:00:00+00:00",
                "updated_at": "2026-10-01T00:00:00+00:00",
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    restore_playbook = yaml.safe_load((_repo_root() / PLAYBOOK_PATH).read_text(encoding="utf-8"))
    effective_expr = restore_playbook[0]["vars"]["_acm_effective_operation"]
    harness = tmp_path / "checkpoint-reset-harness.yml"
    harness.write_text(
        yaml.safe_dump(
            [
                {
                    "hosts": "localhost",
                    "connection": "local",
                    "gather_facts": False,
                    "vars": {"_acm_effective_operation": effective_expr},
                    "tasks": [
                        {
                            "name": "Reset checkpoint with play-scoped _acm_effective_operation",
                            "tomazb.acm_switchover.checkpoint_phase": barrier,
                        }
                    ],
                }
            ],
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    vars_file = tmp_path / "reset-vars.yml"
    vars_file.write_text(
        yaml.safe_dump(
            {
                "ansible_python_interpreter": sys.executable,
                "acm_switchover_execution": {
                    "mode": "execute",
                    "checkpoint": {"enabled": True, "backend": "file", "path": str(checkpoint_path), "reset": True},
                },
                "acm_switchover_hubs": hubs,
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )
    conflicting = {"restore_only": False, "method": "passive", "old_hub_action": "decommission"}
    try:
        completed = subprocess.run(
            [
                "ansible-playbook",
                str(harness),
                "-i",
                "localhost,",
                "-c",
                "local",
                "-e",
                f"@{vars_file}",
                "-e",
                json.dumps({"acm_switchover_operation": conflicting}),
            ],
            cwd=_repo_root(),
            capture_output=True,
            text=True,
            check=False,
            env=_ansible_env(_repo_root(), tmp_path),
            timeout=120,
        )
    finally:
        primary.close()
        secondary.close()

    assert completed.returncode == 0, _output(completed)
    identity = json.loads(checkpoint_path.read_text(encoding="utf-8"))["operation_identity"]
    assert identity["restore_only"] is True
    assert identity["method"] == "full"
    assert identity["old_hub_action"] == "none"
    assert identity["secondary_cluster_uid"] == "LIVE-SECONDARY"


def test_switchover_playbook_rejects_external_effective_operation_before_hub_access(tmp_path):
    primary, secondary, hubs = _setup_hubs(tmp_path, include_primary_in_hubs=True)
    vars_payload, _checkpoint_path, _report_dir = _base_vars(tmp_path, hubs, mode="execute")
    vars_file = tmp_path / "switchover-vars.yml"
    vars_file.write_text(yaml.safe_dump(vars_payload, sort_keys=False), encoding="utf-8")

    try:
        completed = subprocess.run(
            [
                "ansible-playbook",
                "ansible_collections/tomazb/acm_switchover/playbooks/switchover.yml",
                "-i",
                "localhost,",
                "-c",
                "local",
                "-e",
                f"@{vars_file}",
                "-e",
                json.dumps({"_acm_effective_operation": {"old_hub_action": "decommission"}}),
            ],
            cwd=_repo_root(),
            capture_output=True,
            text=True,
            check=False,
            env=_ansible_env(_repo_root(), tmp_path),
            timeout=120,
        )
    finally:
        primary_requests = primary.requests
        secondary_requests = secondary.requests
        primary.close()
        secondary.close()

    assert completed.returncode != 0
    assert "_acm_effective_operation is an internal play-scoped variable" in _output(completed)
    assert primary_requests == []
    assert secondary_requests == []


@pytest.mark.parametrize("source", ["extra_vars", "play_vars"])
def test_direct_finalization_rejects_external_effective_operation_before_old_hub_disposition(tmp_path, source):
    """#492 review: a direct finalization role entry must not take old-hub disposition from the
    restore-only internal mapping. Only restore_only.yml produces _acm_effective_operation, always
    with restore_only=true, method=full and old_hub_action=none, so any other value is refused at
    the shared role-entry guard, before any phase entry or old-hub action.

    #517: supplied as an extra var, the reserved name is refused at the role's first protected
    decision instead; the play-var case keeps the original role-entry guard proven.
    """
    primary, secondary, hubs = _setup_hubs(tmp_path, include_primary_in_hubs=True)
    vars_payload, checkpoint_path, _report_dir = _base_vars(tmp_path, hubs, mode="execute")
    vars_payload["acm_switchover_operation"] = complete_settings(
        "acm_switchover_operation", {"method": "passive", "old_hub_action": "none"}
    )
    effective = {"restore_only": False, "method": "passive", "old_hub_action": "decommission"}
    plays: list[dict[str, Any]] = [
        {
            "name": "Direct finalization role entry",
            "hosts": "localhost",
            "connection": "local",
            "gather_facts": False,
            **({"vars": {"_acm_effective_operation": effective}} if source == "play_vars" else {}),
            "tasks": [
                {
                    "name": "Run finalization directly",
                    "ansible.builtin.include_role": {"name": "tomazb.acm_switchover.finalization"},
                }
            ],
        }
    ]

    try:
        completed = _run_multiplay_playbook(
            tmp_path,
            plays,
            vars_payload,
            extra_vars_args=([json.dumps({"_acm_effective_operation": effective})] if source == "extra_vars" else []),
        )
    finally:
        primary_requests = primary.requests
        secondary_requests = secondary.requests
        primary.close()
        secondary.close()

    output = _output(completed)
    assert completed.returncode != 0, output
    if source == "extra_vars":
        assert "ACM517_RESERVED_EXTRA_VARS" in output, output
        assert "_acm_effective_operation" in output
    else:
        assert "_acm_effective_operation is an internal play-scoped variable" in output
        assert "Guard the finalization role entry" in output
    assert "Validate the operator inputs at the role entry" not in output
    assert "Enter checkpointed phase" not in output
    assert "Decommission old hub" not in output
    assert not checkpoint_path.exists()
    assert primary_requests == []
    assert secondary_requests == []
