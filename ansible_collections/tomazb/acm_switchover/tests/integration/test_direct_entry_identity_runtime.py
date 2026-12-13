"""#681: a direct phase role entry proves the hubs the checkpoint is bound to.

``activation``, ``primary_prep`` and ``post_activation`` included without the shipped playbook
(docs/variable-reference.md) compare each hub's live ``kube-system`` Namespace UID, with the
operation, against the identity the enabled checkpoint is bound to. The comparison runs before
the checkpoint enter, the Argo CD re-pause recovery and any other hub read or write, in execute,
``dry_run`` and native check mode. A hub context that now names another cluster is refused with
nothing written to either hub and the checkpoint left byte-identical.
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

IDENTITY_PATH = "/api/v1/namespaces/kube-system"
CHECKPOINT_MISMATCH = "Checkpoint operation identity does not match the current execution."
BARRIER_TASK = "Prove the hub physical identity the checkpoint is bound to"
ENTER_TASK = "Enter checkpointed phase"
# The API discovery the Kubernetes client performs before the identity read.
DISCOVERY = {"/api", "/apis", "/version", "/api/v1"}
BOUND = {"primary": "uid-bound-primary", "secondary": "uid-bound-secondary"}
# The hub each role mutates is the one whose context now names another cluster.
DRIFTED_ROLE = {"primary_prep": "primary", "activation": "secondary", "post_activation": "secondary"}
COMPLETED = {
    "primary_prep": ["preflight"],
    "activation": ["preflight", "primary_prep"],
    "post_activation": ["preflight", "primary_prep", "activation"],
}
ROLES = tuple(COMPLETED)
# (execution mode, native --check)
MODES = {
    "execute": ("execute", False),
    "dry_run": ("dry_run", False),
    "check": ("execute", True),
}


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[5]


def _checkpoint(role: str) -> dict:
    completed = COMPLETED[role]
    return {
        "schema_version": "2.0",
        "phase": completed[-1],
        "phase_status": "pass",
        "completed_phases": list(completed),
        "operational_data": {
            "expected_managed_cluster_names": ["cluster-a"],
            "expected_managed_cluster_count": 1,
        },
        "operation_identity": {
            "primary_context": "primary-hub",
            "secondary_context": "secondary-hub",
            "primary_cluster_uid": BOUND["primary"],
            "secondary_cluster_uid": BOUND["secondary"],
            "method": "full",
            "activation_method": "patch",
            "restore_only": False,
            "old_hub_action": "secondary",
            "collection_version": "",
        },
        "errors": [],
        "report_refs": [],
        "created_at": "2026-12-12T00:00:00+00:00",
        "updated_at": "2026-12-12T00:00:00+00:00",
    }


class Run:
    def __init__(self, completed, hubs, before, after, unwritten):
        self.completed = completed
        self.hubs = hubs
        self.before = before
        self.after = after
        self.unwritten = unwritten

    @property
    def output(self) -> str:
        return self.completed.stdout + self.completed.stderr

    def requests(self, hub_role: str) -> list[dict]:
        return self.hubs[hub_role].requests

    def task_status(self, role: str, task: str) -> str | None:
        """First result line after the task header: 'ok', 'skipping', 'fatal', ... or None if never run."""
        lines = self.completed.stdout.splitlines()
        header = f"TASK [tomazb.acm_switchover.{role} : {task}]"
        for index, line in enumerate(lines):
            if line.startswith(header):
                for later in lines[index + 1 :]:
                    if later.startswith("TASK ["):
                        return None
                    for status in ("ok", "skipping", "fatal", "changed", "failed"):
                        if later.startswith(f"{status}:"):
                            return status
                return None
        return None


@pytest.fixture
def run_direct_role(tmp_path):
    def _run(role: str, *, mode: str, drifted: str | None, directive: dict | None = None) -> Run:
        execution_mode, native_check = MODES[mode]
        live = dict(BOUND)
        if drifted is not None:
            live[drifted] = "uid-hub-c"
        hubs = {
            "primary": FakeMigrationHub(cluster_uid=live["primary"], managed_clusters=["cluster-a"]),
            "secondary": FakeMigrationHub(cluster_uid=live["secondary"], managed_clusters=["cluster-a"]),
        }
        if drifted is None:
            # Past its entry the role goes on to its phase work; answering every write with an
            # error ends it there, without waiting on a Restore no fake controller completes.
            for hub in hubs.values():
                for method in ("POST", "PATCH", "PUT", "DELETE"):
                    hub.failures[(method, "/")] = 500
        try:
            for hub_role, hub in hubs.items():
                write_kubeconfig(
                    tmp_path / f"{hub_role}.kubeconfig",
                    context=f"{hub_role}-hub",
                    server=hub.url,
                    token="fixture-token",
                )
            checkpoint_path = tmp_path / "checkpoint.json"
            checkpoint_path.write_text(json.dumps(_checkpoint(role), indent=2), encoding="utf-8")
            variables = {
                "acm_switchover_hubs": {
                    hub_role: {"context": f"{hub_role}-hub", "kubeconfig": str(tmp_path / f"{hub_role}.kubeconfig")}
                    for hub_role in hubs
                },
                "acm_switchover_operation": {
                    "restore_only": False,
                    "method": "full",
                    "activation_method": "patch",
                    "old_hub_action": "secondary",
                },
                "acm_switchover_execution": {
                    "mode": execution_mode,
                    "report_dir": str(tmp_path / "artifacts"),
                    "checkpoint": {
                        "enabled": True,
                        "backend": "file",
                        "path": str(checkpoint_path),
                        **(directive or {}),
                    },
                },
                # Bounded waits: a role that gets past its entry (the positive runs, or a copy
                # without the barrier) must not poll for the fake controller's Restore.
                "_acm_restore_poll_delays": [0, 0, 0],
                "_acm_mc_reconcile_pause_seconds": 0,
                "_acm_mc_readiness_poll_delays": [0],
            }
            vars_file = tmp_path / "vars.yml"
            vars_file.write_text(yaml.safe_dump(variables, sort_keys=False), encoding="utf-8")
            playbook = tmp_path / "direct-role.yml"
            playbook.write_text(
                yaml.safe_dump(
                    [
                        {
                            "hosts": "localhost",
                            "connection": "local",
                            "gather_facts": False,
                            "tasks": [
                                {
                                    "name": "Enter the role directly",
                                    "ansible.builtin.include_role": {"name": f"tomazb.acm_switchover.{role}"},
                                }
                            ],
                        }
                    ],
                    sort_keys=False,
                ),
                encoding="utf-8",
            )
            before = checkpoint_path.read_bytes()
            stat_before = checkpoint_path.stat()
            command = ["ansible-playbook", str(playbook), "-i", "localhost,", "-e", f"@{vars_file}"]
            if native_check:
                command.append("--check")
            completed = subprocess.run(
                command,
                cwd=_repo_root(),
                capture_output=True,
                text=True,
                check=False,
                env=_ansible_env(_repo_root(), tmp_path),
                timeout=300,
            )
            stat_after = checkpoint_path.stat()
            unwritten = (stat_after.st_ino, stat_after.st_mtime_ns) == (stat_before.st_ino, stat_before.st_mtime_ns)
            return Run(completed, hubs, before, checkpoint_path.read_bytes(), unwritten)
        finally:
            for hub in hubs.values():
                hub.close()

    return _run


@pytest.mark.parametrize("mode", tuple(MODES))
@pytest.mark.parametrize("role", ROLES)
def test_a_changed_hub_context_is_refused_at_the_direct_entry(run_direct_role, role, mode):
    _assert_refused_before_any_write(run_direct_role(role, mode=mode, drifted=DRIFTED_ROLE[role]), role)


# Reset directives a caller may carry: a full reset, and a rewind.
DIRECTIVES = {"reset": {"reset": True}, "reset_from": {"reset_from": "preflight"}}


@pytest.mark.parametrize("directive", tuple(DIRECTIVES))
@pytest.mark.parametrize("role", ROLES)
def test_an_executing_direct_entry_refuses_a_changed_hub_whatever_reset_directive(run_direct_role, role, directive):
    """Executing, a reset directive cannot excuse the mismatch: the barrier neutralises it."""
    run = run_direct_role(role, mode="execute", drifted=DRIFTED_ROLE[role], directive=DIRECTIVES[directive])
    _assert_refused_before_any_write(run, role)


@pytest.mark.parametrize("directive", tuple(DIRECTIVES))
@pytest.mark.parametrize("mode", ("dry_run", "check"))
@pytest.mark.parametrize("role", ROLES)
def test_a_preview_with_a_reset_directive_passes_a_changed_hub_and_writes_nothing(
    run_direct_role, role, mode, directive
):
    """A preview passes the caller's directive through, as the preflight barrier does.

    It never persists the record a reset rebuilds, so it shows what an executing run would
    rebind instead of comparing against the binding the directive discards.
    """
    run = run_direct_role(role, mode=mode, drifted=DRIFTED_ROLE[role], directive=DIRECTIVES[directive])

    assert run.task_status(role, BARRIER_TASK) == "ok", run.output
    assert CHECKPOINT_MISMATCH not in run.output
    assert run.task_status(role, ENTER_TASK) == "ok", run.output
    for hub_role in ("primary", "secondary"):
        assert run.hubs[hub_role].writes == [], run.output
    assert run.after == run.before
    assert run.unwritten


def _assert_refused_before_any_write(run: Run, role: str) -> None:
    # The barrier refused, on the identity mismatch, before the checkpoint enter. A failure here
    # names the writes each hub received, so a run past the entry shows what it mutated.
    writes = {hub_role: hub.writes for hub_role, hub in run.hubs.items()}
    assert run.task_status(role, BARRIER_TASK) == "fatal", (writes, run.output)
    assert CHECKPOINT_MISMATCH in run.output
    assert run.task_status(role, ENTER_TASK) is None, run.output
    assert run.completed.returncode != 0, run.output
    # Each hub saw only reads, and exactly one identity read: no Restore, no patch, no Argo CD
    # action, and no discovery beyond the client's own API group lookups.
    for hub_role in ("primary", "secondary"):
        requests = run.requests(hub_role)
        assert {request["method"] for request in requests} <= {"GET"}, requests
        assert [request for request in requests if request["path"] == IDENTITY_PATH] == [
            {"method": "GET", "path": IDENTITY_PATH}
        ]
        assert not [request for request in requests if request["path"] not in {IDENTITY_PATH, *DISCOVERY}], requests
        assert run.hubs[hub_role].writes == []
    # The checkpoint is byte-identical and was not rewritten.
    assert run.after == run.before
    assert run.unwritten


@pytest.mark.parametrize("mode", tuple(MODES))
@pytest.mark.parametrize("role", ROLES)
def test_the_hubs_the_checkpoint_is_bound_to_still_enter(run_direct_role, role, mode):
    run = run_direct_role(role, mode=mode, drifted=None)

    assert run.task_status(role, BARRIER_TASK) == "ok", run.output
    assert run.task_status(role, ENTER_TASK) == "ok", run.output
    assert CHECKPOINT_MISMATCH not in run.output
    # The identity proof is the first request each hub sees.
    for hub_role in ("primary", "secondary"):
        identity_reads = [
            index for index, request in enumerate(run.requests(hub_role)) if request["path"] == IDENTITY_PATH
        ]
        assert identity_reads, run.requests(hub_role)
        assert all(request["path"] in DISCOVERY for request in run.requests(hub_role)[: identity_reads[0]])
