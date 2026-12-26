# SPDX-License-Identifier: MIT
"""#517 Round 2 runtime regressions: preflight rescue propagation, boolean-like run_id strings,
pending re-pause partial entries, and argocd_manage static --start-at-task isolation.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from ansible_collections.tomazb.acm_switchover.tests.conftest import split_reserved_vars
from ansible_collections.tomazb.acm_switchover.tests.integration.argocd_fake_api import FakeArgoCDHub, application
from ansible_collections.tomazb.acm_switchover.tests.integration.test_argocd_scoped_discovery_runtime import (
    _PLAYBOOKS,
    _RESUME_OPERATION,
    _direct_role_playbook,
    _repo_root,
    _run_playbook,
    _write_hub_inputs,
)
from ansible_collections.tomazb.acm_switchover.tests.integration.test_journal_rescue_runtime import (
    _checkpoint,
    _journal,
    _marker,
    _running,
)

PROOF = "ACM517_INTERNAL_PROOF"


def _full_execution(tmp_path: Path, *, checkpoint_enabled: bool, checkpoint_path: Path | None = None) -> dict:
    return {
        "mode": "execute",
        "verbose": False,
        "force": False,
        "report_dir": str(tmp_path / "artifacts"),
        "checkpoint": {
            "enabled": checkpoint_enabled,
            "backend": "file",
            "path": str(checkpoint_path or (tmp_path / "unused.json")),
            "reset": False,
            "reset_from": "",
        },
        "concurrency": {"klusterlet_probe_workers": 10, "klusterlet_remediation_workers": 10},
        "timeouts": {
            "klusterlet_request_seconds": 30,
            "klusterlet_worker_seconds": 180,
            "klusterlet_recheck_seconds": 300,
            "klusterlet_recheck_interval_seconds": 10,
        },
    }


def _full_operation() -> dict:
    return {
        "method": "passive",
        "old_hub_action": "secondary",
        "activation_method": "patch",
        "min_managed_clusters": None,
        "skip_managed_cluster_expectations": False,
        "managed_cluster_expectation_waiver": {
            "scope": None,
            "actor": "",
            "reason": "",
            "request_id": None,
        },
        "migration_cleanup_repair": {
            "actor": "",
            "reason": "",
            "inspected_evidence": [],
            "run_id": "",
            "operation_id": "",
        },
        "restore_only": False,
    }


def _full_features() -> dict:
    return {
        "manage_auto_import_strategy": False,
        "token_expiry_warning_hours": 4,
        "skip_observability_checks": True,
        "skip_gitops_check": False,
        "skip_rbac_validation": True,
        "disable_observability_on_secondary": False,
        "argocd": {"manage": True, "resume_on_failure": True},
        "klusterlet": {"strict_remediation": False},
    }


def _run_playbook_cli(
    tmp_path: Path,
    playbook: Path | str,
    extra_vars: dict,
    *,
    play_vars: dict | None = None,
    extra_args: list[str] | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run ``playbook`` with ``extra_vars`` via ``-e @file`` and optional inventory vars + CLI args."""
    vars_file = tmp_path / f"extra-{len(list(tmp_path.glob('extra-*.json')))}.json"
    vars_file.write_text(json.dumps(extra_vars, indent=2), encoding="utf-8")
    ansible_playbook = str(Path(sys.executable).parent / "ansible-playbook")
    command = [ansible_playbook, str(playbook), "-e", f"@{vars_file}"]
    if play_vars:
        inv_file = tmp_path / f"inv-{len(list(tmp_path.glob('inv-*.yml')))}.yml"
        inv_file.write_text(
            yaml.safe_dump({"all": {"hosts": {"localhost": {"ansible_connection": "local", **play_vars}}}}),
            encoding="utf-8",
        )
        command.extend(["-i", str(inv_file)])
    if extra_args:
        command.extend(extra_args)
    env = dict(os.environ)
    env["ANSIBLE_COLLECTIONS_PATH"] = f"{_repo_root()}:{env.get('ANSIBLE_COLLECTIONS_PATH', '')}".rstrip(":")
    env["KUBECONFIG"] = "/dev/null"
    env.pop("ANSIBLE_STDOUT_CALLBACK", None)
    return subprocess.run(command, cwd=_repo_root(), capture_output=True, text=True, check=False, env=env, timeout=180)


# --- Finding 1: post_identity.yml rescue must propagate ACM517_* policy refusals ----------------


@pytest.mark.parametrize(
    "playbook_name, restore_only",
    [
        ("preflight.yml", False),
        ("switchover.yml", False),
        ("restore_only.yml", True),
    ],
    ids=["preflight", "switchover", "restore_only"],
)
def test_preflight_rescue_propagates_execute_mock_apps_refusal_without_artifacts_or_fail_checkpoint(
    run_distinct_hub_playbook, tmp_path, playbook_name, restore_only
):
    actual_report_dir = tmp_path / "identity-barrier-artifacts"
    run = run_distinct_hub_playbook(
        playbook=playbook_name,
        restore_only=restore_only,
        variables={
            "acm_switchover_features": {
                "skip_gitops_check": False,
                "skip_rbac_validation": True,
                "skip_observability_checks": True,
                "argocd": {"manage": True, "resume_on_failure": True},
            },
        },
        # Supply mock apps via inventory vars (not -e) so admission passes and discover.yml raises PROOF.
        internal_vars={"acm_switchover_argocd_mock_apps": []},
    )
    output = run.completed.stdout + run.completed.stderr
    assert run.completed.returncode != 0, output
    assert PROOF in output, output
    assert run.preflight_report == {}, run.preflight_report
    assert run.report == {}, run.report
    assert not (
        actual_report_dir / "preflight-report.json"
    ).exists(), "preflight-report.json must not be written on refusal"
    assert not (
        actual_report_dir / "switchover-report.json"
    ).exists(), "switchover-report.json must not be written on refusal"
    assert not (
        actual_report_dir / "restore-only-report.json"
    ).exists(), "restore-only-report.json must not be written on refusal"
    # Checkpoint was entered at identity_barrier, but must NOT have a failure transition recorded by post_identity.
    assert run.checkpoint.get("phase_status") != "fail", run.checkpoint
    assert run.checkpoint.get("errors") == [], run.checkpoint
    if playbook_name == "switchover.yml":
        assert "Re-raise a policy refusal before the switchover failure rescue" in output
        assert "Prove the hub identity again before any failure-rescue write" not in output
    elif playbook_name == "restore_only.yml":
        assert "Re-raise a policy refusal before the restore-only failure rescue" in output
        assert "Prove the hub identity again before any failure-rescue write" not in output


# --- Finding 2: boolean-like string argocd_run_id ("False", "True") on 2.16 and 2.21 ------------


@pytest.mark.parametrize("run_id", ["False", "True", ""])
def test_repause_recovery_preserves_boolean_like_string_and_omitted_run_id(tmp_path, run_id):
    servers = {
        hub: FakeArgoCDHub(cluster_uid=f"LIVE-{hub.upper()}", applications=[_running(f"{hub}-owned")])
        for hub in ("primary", "secondary")
    }
    try:
        checkpoint = tmp_path / "checkpoint.json"
        record = _checkpoint(
            migration_backups=_journal(),
            argocd_repause_required=_marker(),
            argocd_run_id=run_id,
        )
        checkpoint.write_text(json.dumps(record, indent=2), encoding="utf-8")
        entered = {"facts": {"argocd_repause_required": "activation", "argocd_run_id": run_id}}
        play = _direct_role_playbook(
            tmp_path,
            [
                {"ansible.builtin.set_fact": {"_checkpoint_enter": entered}},
                {
                    "ansible.builtin.include_role": {
                        "name": "tomazb.acm_switchover.argocd_manage",
                        "tasks_from": "repause_recovery",
                    }
                },
            ],
        )
        completed = _run_playbook(
            tmp_path,
            play,
            {
                "acm_switchover_hubs": _write_hub_inputs(tmp_path, servers["primary"], servers["secondary"]),
                "acm_switchover_operation": _RESUME_OPERATION,
                "acm_switchover_execution": {
                    "mode": "execute",
                    "checkpoint": {"enabled": True, "backend": "file", "path": str(checkpoint)},
                },
            },
        )
        output = completed.stdout + completed.stderr
        assert completed.returncode == 0, output
        observed_ids = set()
        for hub in ("primary", "secondary"):
            assert len(servers[hub].patches) == 1, (hub, servers[hub].patches)
            paused_by = servers[hub].patches[0]["body"]["metadata"]["annotations"][
                "acm-switchover.argoproj.io/paused-by"
            ]
            assert isinstance(paused_by, str) and len(paused_by) > 0, (hub, paused_by, type(paused_by))
            observed_ids.add(paused_by)
        assert len(observed_ids) == 1, observed_ids
        if run_id:
            assert observed_ids == {run_id}
        after = json.loads(checkpoint.read_text(encoding="utf-8"))
        assert "argocd_repause_required" not in after["operational_data"]
        if run_id:
            assert after["operational_data"]["argocd_run_id"] == run_id
    finally:
        for server in servers.values():
            server.close()


@pytest.mark.parametrize("run_id", ["False", "True"])
def test_direct_argocd_pause_and_standalone_resume_preserve_boolean_like_string_run_id(tmp_path, run_id):
    primary_pause = FakeArgoCDHub(cluster_uid="LIVE-PRIMARY", applications=[_running("primary-owned")])
    secondary_pause = FakeArgoCDHub(cluster_uid="LIVE-SECONDARY", applications=[_running("secondary-owned")])
    primary_resume = FakeArgoCDHub(
        cluster_uid="LIVE-PRIMARY",
        applications=[application("argocd", "primary-owned", automated=False, run_id=run_id)],
    )
    secondary_resume = FakeArgoCDHub(
        cluster_uid="LIVE-SECONDARY",
        applications=[application("argocd", "secondary-owned", automated=False, run_id=run_id)],
    )
    try:
        pause_hubs = _write_hub_inputs(tmp_path, primary_pause, secondary_pause)
        # 1. Direct argocd_manage pause with explicit -e boolean-like string run_id.
        pause_play = _direct_role_playbook(
            tmp_path,
            [
                {
                    "ansible.builtin.include_role": {"name": "tomazb.acm_switchover.argocd_manage"},
                    "vars": {"_argocd_discover_hub": "primary"},
                }
            ],
        )
        pause_run = _run_playbook_cli(
            tmp_path,
            pause_play,
            {
                "acm_switchover_hubs": pause_hubs,
                "acm_switchover_argocd": {"mode": "pause", "run_id": run_id},
                "acm_switchover_execution": _full_execution(tmp_path, checkpoint_enabled=False),
            },
        )
        pause_out = pause_run.stdout + pause_run.stderr
        assert pause_run.returncode == 0, pause_out
        assert len(primary_pause.patches) == 1
        paused_by = primary_pause.patches[0]["body"]["metadata"]["annotations"]["acm-switchover.argoproj.io/paused-by"]
        assert paused_by == run_id and isinstance(paused_by, str)

        # 2. Standalone argocd_resume.yml reading recorded boolean-like string run_id from checkpoint.
        resume_dir = tmp_path / "resume"
        resume_dir.mkdir()
        resume_hubs = _write_hub_inputs(resume_dir, primary_resume, secondary_resume)
        checkpoint = resume_dir / "resume-checkpoint.json"
        record = _checkpoint(argocd_run_id=run_id)
        checkpoint.write_text(json.dumps(record, indent=2), encoding="utf-8")

        resume_run = _run_playbook_cli(
            resume_dir,
            _repo_root() / _PLAYBOOKS / "argocd_resume.yml",
            {
                "acm_switchover_hubs": resume_hubs,
                "acm_switchover_execution": _full_execution(
                    resume_dir, checkpoint_enabled=True, checkpoint_path=checkpoint
                ),
            },
        )
        resume_out = resume_run.stdout + resume_run.stderr
        assert resume_run.returncode == 0, resume_out
        assert len(primary_resume.patches) == 1, resume_out
        assert len(secondary_resume.patches) == 1, resume_out
    finally:
        for server in (primary_pause, secondary_pause, primary_resume, secondary_resume):
            server.close()


# --- Finding 3a: partial entries cannot bypass a pending argocd_repause_required marker ---------


def test_direct_repause_recovery_without_checkpoint_enter_reads_disk_and_repauses(tmp_path):
    servers = {
        hub: FakeArgoCDHub(cluster_uid=f"LIVE-{hub.upper()}", applications=[_running(f"{hub}-owned")])
        for hub in ("primary", "secondary")
    }
    try:
        checkpoint = tmp_path / "checkpoint.json"
        record = _checkpoint(
            migration_backups=_journal(),
            argocd_repause_required=_marker("activation"),
            argocd_run_id="run-pending",
        )
        checkpoint.write_text(json.dumps(record, indent=2), encoding="utf-8")
        play = _direct_role_playbook(
            tmp_path,
            [
                {
                    "ansible.builtin.include_role": {
                        "name": "tomazb.acm_switchover.argocd_manage",
                        "tasks_from": "repause_recovery",
                    }
                }
            ],
        )
        completed = _run_playbook(
            tmp_path,
            play,
            {
                "acm_switchover_hubs": _write_hub_inputs(tmp_path, servers["primary"], servers["secondary"]),
                "acm_switchover_operation": _RESUME_OPERATION,
                "acm_switchover_execution": {
                    "mode": "execute",
                    "checkpoint": {"enabled": True, "backend": "file", "path": str(checkpoint)},
                },
            },
        )
        output = completed.stdout + completed.stderr
        assert completed.returncode == 0, output
        for hub in ("primary", "secondary"):
            assert len(servers[hub].patches) == 1, (hub, servers[hub].patches)
            assert (
                servers[hub].patches[0]["body"]["metadata"]["annotations"]["acm-switchover.argoproj.io/paused-by"]
                == "run-pending"
            )
        after = json.loads(checkpoint.read_text(encoding="utf-8"))
        assert "argocd_repause_required" not in after["operational_data"]
    finally:
        for server in servers.values():
            server.close()


@pytest.mark.parametrize("role_name", ["activation", "post_activation"])
def test_start_at_task_repause_recovery_reads_disk_and_executes_repause(tmp_path, role_name):
    servers = {
        hub: FakeArgoCDHub(cluster_uid=f"LIVE-{hub.upper()}", applications=[_running(f"{hub}-owned")])
        for hub in ("primary", "secondary")
    }
    try:
        checkpoint = tmp_path / "checkpoint.json"
        record = _checkpoint(
            migration_backups=_journal(),
            argocd_repause_required=_marker(role_name),
            argocd_run_id="run-pending",
        )
        checkpoint.write_text(json.dumps(record, indent=2), encoding="utf-8")
        play = tmp_path / f"direct-{role_name}.yml"
        play.write_text(
            yaml.safe_dump(
                [
                    {
                        "name": f"Direct {role_name} start-at-task",
                        "hosts": "localhost",
                        "connection": "local",
                        "gather_facts": False,
                        "roles": [f"tomazb.acm_switchover.{role_name}"],
                    }
                ],
                sort_keys=False,
            ),
            encoding="utf-8",
        )
        features = _full_features()
        # repause_recovery runs regardless of argocd.manage/resume_on_failure; keeping resume_on_failure
        # false prevents the downstream phase failure on the minimal fake hub from re-recording a new marker.
        features["argocd"] = {"manage": False, "resume_on_failure": False}
        variables = {
            "acm_switchover_hubs": _write_hub_inputs(tmp_path, servers["primary"], servers["secondary"]),
            "acm_switchover_operation": _full_operation(),
            "acm_switchover_features": features,
            "acm_switchover_execution": _full_execution(tmp_path, checkpoint_enabled=True, checkpoint_path=checkpoint),
        }
        completed = _run_playbook_cli(
            tmp_path,
            play,
            variables,
            extra_args=["--start-at-task", "Re-pause Argo CD recorded by a failure rescue"],
        )
        output = completed.stdout + completed.stderr
        assert "Clear the Argo CD re-pause marker after the re-pause" in output, output
        for hub in ("primary", "secondary"):
            assert len(servers[hub].patches) == 1, (hub, output)
            assert (
                servers[hub].patches[0]["body"]["metadata"]["annotations"]["acm-switchover.argoproj.io/paused-by"]
                == "run-pending"
            )
        after = json.loads(checkpoint.read_text(encoding="utf-8"))
        assert "argocd_repause_required" not in after["operational_data"]
    finally:
        for server in servers.values():
            server.close()


def test_start_at_task_post_activation_pass_refused_over_pending_repause_marker(tmp_path):
    servers = {
        hub: FakeArgoCDHub(cluster_uid=f"LIVE-{hub.upper()}", applications=[_running(f"{hub}-owned")])
        for hub in ("primary", "secondary")
    }
    try:
        checkpoint = tmp_path / "checkpoint.json"
        record = _checkpoint(
            migration_backups=_journal(),
            argocd_repause_required=_marker("post_activation"),
            argocd_run_id="run-pending",
        )
        checkpoint.write_text(json.dumps(record, indent=2), encoding="utf-8")
        before = checkpoint.read_bytes()
        play = tmp_path / "direct-post-activation.yml"
        play.write_text(
            yaml.safe_dump(
                [
                    {
                        "name": "Direct post_activation pass start-at-task",
                        "hosts": "localhost",
                        "connection": "local",
                        "gather_facts": False,
                        "roles": ["tomazb.acm_switchover.post_activation"],
                    }
                ],
                sort_keys=False,
            ),
            encoding="utf-8",
        )
        features = _full_features()
        # repause_recovery runs regardless of argocd.manage/resume_on_failure; keeping resume_on_failure
        # false prevents the downstream phase failure on the minimal fake hub from re-recording a new marker.
        features["argocd"] = {"manage": False, "resume_on_failure": False}
        variables = {
            "acm_switchover_hubs": _write_hub_inputs(tmp_path, servers["primary"], servers["secondary"]),
            "acm_switchover_operation": _full_operation(),
            "acm_switchover_features": features,
            "acm_switchover_execution": _full_execution(tmp_path, checkpoint_enabled=True, checkpoint_path=checkpoint),
        }
        completed = _run_playbook_cli(
            tmp_path,
            play,
            variables,
            extra_args=["--start-at-task", "Mark checkpoint phase completion"],
        )
        output = completed.stdout + completed.stderr
        assert completed.returncode != 0, output
        assert PROOF in output, output
        assert "pending Argo CD re-pause marker" in output, output
        assert checkpoint.read_bytes() == before
    finally:
        for server in servers.values():
            server.close()


# --- Finding 3b: inner discover.yml / pause.yml / resume.yml tasks are not statically addressable -


@pytest.mark.parametrize(
    "mode, start_task, extra_play_vars",
    [
        (
            "pause",
            "Prove this role entry's Argo CD discovery of the hub",
            {
                "_argocd_published_discovery": {"status": "installed"},
                "_argocd_live_filtered": {
                    "acm_apps": [{**_running("primary-owned"), "autosync_enabled": True}],
                    "all_apps": [{**_running("primary-owned"), "autosync_enabled": True}],
                    "blocked_apps": [],
                },
                "acm_switchover_argocd_installed": True,
                "acm_switchover_argocd_acm_apps": [{**_running("primary-owned"), "autosync_enabled": True}],
            },
        ),
        (
            "pause",
            "Record discovered ACM apps",
            {
                "_argocd_live_filtered": {
                    "acm_apps": [{**_running("primary-owned"), "autosync_enabled": True}],
                    "all_apps": [{**_running("primary-owned"), "autosync_enabled": True}],
                    "blocked_apps": [],
                },
                "_argocd_published_discovery": {"status": "installed"},
            },
        ),
        (
            "pause",
            "Generate run_id if not provided",
            {
                "_argocd_published_discovery": {"status": "installed"},
                "_argocd_live_filtered": {
                    "acm_apps": [{**_running("primary-owned"), "autosync_enabled": True}],
                    "all_apps": [{**_running("primary-owned"), "autosync_enabled": True}],
                    "blocked_apps": [],
                },
                "acm_switchover_argocd_installed": True,
                "acm_switchover_argocd_acm_apps": [{**_running("primary-owned"), "autosync_enabled": True}],
            },
        ),
        (
            "pause",
            "Remove automated sync policy and annotate with run-id",
            {
                "acm_switchover_argocd_installed": True,
                "acm_switchover_argocd_acm_apps": [
                    {
                        **_running("primary-owned"),
                        "autosync_enabled": True,
                    }
                ],
            },
        ),
        ("resume", "Restore original sync policy and remove pause annotations", {}),
        ("resume", "Record resume summary", {}),
        ("pause", "Record pause summary", {}),
        ("pause", "Attest this hub's Argo CD re-pause", {}),
    ],
    ids=[
        "discover-prove-with-play-vars",
        "discover-record-acm-apps-with-play-vars",
        "discover-generate-run-id-with-play-vars",
        "pause-patch-with-play-vars",
        "resume-patch",
        "resume-summary",
        "pause-summary",
        "pause-attest",
    ],
)
def test_start_at_task_inside_argocd_manage_subtasks_cannot_bypass_discovery(
    tmp_path, mode, start_task, extra_play_vars
):
    primary = FakeArgoCDHub(cluster_uid="LIVE-PRIMARY", applications=[_running("primary-owned")])
    secondary = FakeArgoCDHub(cluster_uid="LIVE-SECONDARY", applications=[_running("secondary-owned")])
    try:
        hubs = _write_hub_inputs(tmp_path, primary, secondary)
        play = tmp_path / "import-argocd.yml"
        play.write_text(
            yaml.safe_dump(
                [
                    {
                        "name": "Static import of argocd_manage",
                        "hosts": "localhost",
                        "connection": "local",
                        "gather_facts": False,
                        "tasks": [
                            {
                                "name": "Run argocd_manage",
                                "ansible.builtin.import_role": {"name": "tomazb.acm_switchover.argocd_manage"},
                                "vars": {"_argocd_discover_hub": "primary"},
                            }
                        ],
                    }
                ],
                sort_keys=False,
            ),
            encoding="utf-8",
        )
        _internal_vars, public_vars = split_reserved_vars(
            {
                "acm_switchover_hubs": hubs,
                "acm_switchover_argocd": {"mode": mode, "run_id": "run-123"},
                "acm_switchover_execution": _full_execution(tmp_path, checkpoint_enabled=False),
            }
        )
        completed = _run_playbook_cli(
            tmp_path,
            play,
            public_vars,
            play_vars=extra_play_vars or None,
            extra_args=["--start-at-task", start_task],
        )
        output = completed.stdout + completed.stderr
        # Dynamic include_tasks prevents inner discover/pause/resume tasks from being statically
        # addressable via --start-at-task: Ansible reports no matching task and runs zero tasks.
        assert "No matching task" in output or completed.returncode != 0, output
        assert f"TASK [tomazb.acm_switchover.argocd_manage : {start_task}]" not in output, output
        assert "ok=" not in output, output
        assert primary.patches == []
        assert secondary.patches == []
    finally:
        primary.close()
        secondary.close()


def test_argocd_manage_dynamic_includes_preserve_tagged_pause_and_resume(tmp_path):
    """Dynamic include_tasks in argocd_manage/tasks/main.yml preserves tag selection on pause and resume."""
    primary = FakeArgoCDHub(cluster_uid="LIVE-PRIMARY", applications=[_running("primary-owned")])
    secondary = FakeArgoCDHub(cluster_uid="LIVE-SECONDARY", applications=[_running("secondary-owned")])
    try:
        hubs = _write_hub_inputs(tmp_path, primary, secondary)
        play = tmp_path / "tagged-argocd.yml"
        play.write_text(
            yaml.safe_dump(
                [
                    {
                        "name": "Tagged include_role of argocd_manage",
                        "hosts": "localhost",
                        "connection": "local",
                        "gather_facts": False,
                        "tasks": [
                            {
                                "name": "Run argocd_manage with tag",
                                "ansible.builtin.include_role": {
                                    "name": "tomazb.acm_switchover.argocd_manage",
                                    "apply": {"tags": ["argocd_only"]},
                                },
                                "vars": {"_argocd_discover_hub": "primary"},
                                "tags": ["argocd_only"],
                            }
                        ],
                    }
                ],
                sort_keys=False,
            ),
            encoding="utf-8",
        )
        for mode in ("pause", "resume"):
            completed = _run_playbook_cli(
                tmp_path,
                play,
                {
                    "acm_switchover_hubs": hubs,
                    "acm_switchover_argocd": {"mode": mode, "run_id": "run-tagged"},
                    "acm_switchover_execution": _full_execution(tmp_path, checkpoint_enabled=False),
                },
                extra_args=["--tags", "argocd_only"],
            )
            output = completed.stdout + completed.stderr
            assert completed.returncode == 0, (mode, output)
        assert len(primary.patches) == 2
        assert (
            primary.patches[0]["body"]["metadata"]["annotations"]["acm-switchover.argoproj.io/paused-by"]
            == "run-tagged"
        )
        assert primary.patches[1]["body"]["metadata"]["annotations"]["acm-switchover.argoproj.io/paused-by"] is None
    finally:
        primary.close()
        secondary.close()
