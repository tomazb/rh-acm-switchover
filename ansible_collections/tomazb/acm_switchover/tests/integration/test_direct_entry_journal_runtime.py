"""#681 round 9: role entries over a migration journal that no completed preflight precedes.

docs/variable-reference.md supports entering the phase roles without the playbooks: a user play
binds the checkpoint with ``preflight`` (``tasks_from: identity_barrier``), then includes
``activation``, and later plays include ``post_activation`` and ``finalization``. ``preflight``
is never marked complete there, and activation records the migration journal. The checkpoints
below are the ones those roles write, never hand-written, because a fixture that lists
``preflight`` as completed hides the refusal this file is about.
"""

from __future__ import annotations

import json
import subprocess
from types import SimpleNamespace

import pytest
import yaml

from ansible_collections.tomazb.acm_switchover.tests.conftest import _ansible_env
from ansible_collections.tomazb.acm_switchover.tests.integration.argocd_fake_api import write_kubeconfig
from ansible_collections.tomazb.acm_switchover.tests.integration.migration_fake_api import (
    FakeMigrationHub,
    passive_restore,
)
from ansible_collections.tomazb.acm_switchover.tests.integration.test_activation_transaction_runtime import (
    _repo_root,
    complete_on_mutation,
)
from ansible_collections.tomazb.acm_switchover.tests.integration.test_backup_continuity_runtime import (
    BackupLifecycleHub,
)

RESTORES = "/apis/cluster.open-cluster-management.io/v1beta1/namespaces/open-cluster-management-backup/restores"
WRITE_METHODS = {"POST", "PATCH", "PUT", "DELETE"}
CHECKPOINT_MISMATCH = "Checkpoint operation identity does not match the current execution."
BARRIER = ("preflight", {"tasks_from": "identity_barrier"})
BOUND = {"primary": "uid-primary", "secondary": "uid-secondary"}
MODES = {"execute": ("execute", False), "dry_run": ("dry_run", False), "check": ("execute", True)}


@pytest.fixture
def flow(tmp_path):
    """Two fake hubs, one checkpoint path with nothing recorded yet, and one user play per call."""
    secondary = BackupLifecycleHub(
        cluster_uid=BOUND["secondary"],
        restores=[passive_restore()],
        controller=complete_on_mutation,
        managed_clusters=["cluster-a"],
    )
    secondary.complete_backup_after_enable = True
    hubs: dict[str, FakeMigrationHub] = {
        "primary": FakeMigrationHub(cluster_uid=BOUND["primary"]),
        "secondary": secondary,
    }
    for role, hub in hubs.items():
        write_kubeconfig(tmp_path / f"{role}.kubeconfig", context=f"{role}-hub", server=hub.url, token="fixture-token")
    checkpoint = tmp_path / "checkpoint.json"

    def play(*entries, mode="execute", directive=None, operation=None, variables=None):
        execution_mode, native_check = MODES[mode]
        payload = {
            "acm_switchover_hubs": {
                role: {"context": f"{role}-hub", "kubeconfig": str(tmp_path / f"{role}.kubeconfig")} for role in hubs
            },
            "acm_switchover_operation": {
                "restore_only": False,
                "method": "full",
                "activation_method": "patch",
                "old_hub_action": "none",
                "min_managed_clusters": 1,
                **(operation or {}),
            },
            "acm_switchover_execution": {
                "mode": execution_mode,
                "report_dir": str(tmp_path / "artifacts"),
                "checkpoint": {"enabled": True, "backend": "file", "path": str(checkpoint), **(directive or {})},
            },
            "acm_switchover_features": {
                "manage_auto_import_strategy": False,
                "skip_observability_checks": True,
                "skip_rbac_validation": True,
                "argocd": {"manage": False},
            },
            "_acm_restore_poll_delays": [0, 0, 0],
            "_acm_mc_reconcile_pause_seconds": 0,
            "_acm_mc_readiness_poll_delays": [0],
            **(variables or {}),
        }
        vars_file = tmp_path / "vars.yml"
        vars_file.write_text(yaml.safe_dump(payload, sort_keys=False), encoding="utf-8")
        tasks = []
        for entry in entries:
            role, options = entry if isinstance(entry, tuple) else (entry, {})
            tasks.append(
                {
                    "name": f"Include {role}",
                    "ansible.builtin.include_role": {"name": f"tomazb.acm_switchover.{role}", **options},
                }
            )
        playbook = tmp_path / "play.yml"
        playbook.write_text(
            yaml.safe_dump(
                [{"hosts": "localhost", "connection": "local", "gather_facts": False, "tasks": tasks}], sort_keys=False
            ),
            encoding="utf-8",
        )
        before = checkpoint.read_bytes() if checkpoint.exists() else None
        seen = {role: len(hub.requests) for role, hub in hubs.items()}
        completed = subprocess.run(
            ["ansible-playbook", str(playbook), "-i", "localhost,", "-e", f"@{vars_file}"]
            + (["--check"] if native_check else []),
            cwd=_repo_root(),
            capture_output=True,
            text=True,
            check=False,
            env=_ansible_env(_repo_root(), tmp_path),
            timeout=300,
        )
        after = checkpoint.read_bytes() if checkpoint.exists() else None
        requests = [request for role, hub in hubs.items() for request in hub.requests[seen[role] :]]
        return SimpleNamespace(
            returncode=completed.returncode,
            output=completed.stdout + completed.stderr,
            record=json.loads(after) if after else {},
            unwritten=after == before,
            writes=[request for request in requests if request["method"] in WRITE_METHODS],
        )

    yield SimpleNamespace(play=play, hubs=hubs, checkpoint=checkpoint)
    for hub in hubs.values():
        hub.close()


def _enter_activation(flow) -> None:
    """The first user play: a bound checkpoint, a completed activation and its journal."""
    run = flow.play(BARRIER, "activation")
    assert run.returncode == 0, run.output
    assert run.record["completed_phases"] == ["activation"]
    assert run.record["operational_data"]["migration_backups"]["restore"]["completed_at"]


def test_the_direct_entries_run_to_completion_over_the_journal_activation_recorded(flow):
    _enter_activation(flow)

    verified = flow.play("post_activation")
    assert verified.returncode == 0, verified.output
    assert verified.record["completed_phases"] == ["activation", "post_activation"]

    # A completed phase is entered again and skipped, like any resumed entry.
    for role in ("activation", "post_activation"):
        again = flow.play(role)
        assert again.returncode == 0, again.output
        assert again.writes == []
        assert again.record["completed_phases"] == ["activation", "post_activation"]

    _save_backup_schedule(flow)
    finalized = flow.play("finalization")
    assert finalized.returncode == 0, finalized.output
    assert finalized.record["completed_phases"] == ["activation", "post_activation", "finalization"]

    # The completed assessment has its own identity proof (finalization/tasks/assess_completed.yml).
    noop = flow.play("finalization")
    assert noop.returncode == 0, noop.output
    assert noop.writes == [] and noop.unwritten


def _save_backup_schedule(flow) -> None:
    """The pre-switchover BackupSchedule, which primary_prep records and this flow never enters."""
    record = json.loads(flow.checkpoint.read_text(encoding="utf-8"))
    record["operational_data"]["saved_backup_schedule"] = {
        "apiVersion": "cluster.open-cluster-management.io/v1beta1",
        "kind": "BackupSchedule",
        "metadata": {"name": "fixture-schedule", "namespace": "open-cluster-management-backup"},
        "spec": {"paused": True, "veleroSchedule": "*/5 * * * *", "veleroTTL": "24h0m0s"},
    }
    flow.checkpoint.write_text(json.dumps(record), encoding="utf-8")


def test_activation_is_retried_after_it_failed_behind_its_journal_write(flow):
    flow.hubs["secondary"].failures[("POST", RESTORES)] = 500
    failed = flow.play(BARRIER, "activation")
    assert failed.returncode != 0, failed.output
    assert failed.record["completed_phases"] == []
    assert failed.record["phase"] == "activation" and failed.record["phase_status"] == "fail"
    assert failed.record["operational_data"]["migration_backups"]

    flow.hubs["secondary"].failures.clear()
    retried = flow.play("activation")

    assert "Refusing to run phase 'preflight' again" not in retried.output
    assert retried.returncode == 0, retried.output
    assert retried.record["completed_phases"] == ["activation"]


@pytest.mark.parametrize("mode", tuple(MODES))
def test_a_journal_still_refuses_the_phases_before_its_freeze_and_a_changed_hub(flow, mode):
    """One recorded journal, then every entry that must not pass over it, in one mode."""
    _enter_activation(flow)

    def refused(*entries, message, **kwargs):
        run = flow.play(*entries, mode=mode, **kwargs)
        assert run.returncode != 0, run.output
        assert message in run.output, run.output
        assert run.writes == [] and run.unwritten

    # The real preflight barrier, and primary_prep's own checkpoint entry, before any write.
    refused(BARRIER, message="Refusing to run phase 'preflight' again")
    refused("primary_prep", message="Refusing to run phase 'primary_prep' again")
    refused("post_activation", message=CHECKPOINT_MISMATCH, operation={"old_hub_action": "secondary"})
    flow.hubs["secondary"].cluster_uid = "uid-hub-c"
    for directive in ({}, {"reset": True}, {"reset_from": "post_activation"}):
        refused("post_activation", message=CHECKPOINT_MISMATCH, directive=directive)
    # A completed activation is skipped, but not before its hubs are proven.
    refused("activation", message=CHECKPOINT_MISMATCH)
    flow.hubs["secondary"].failures[("GET", "/api/v1/namespaces/kube-system")] = 503
    refused("post_activation", message="Unable to verify the secondary hub physical identity")
