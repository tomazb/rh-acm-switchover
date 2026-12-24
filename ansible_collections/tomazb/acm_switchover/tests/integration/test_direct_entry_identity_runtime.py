"""#681: a direct phase role entry proves the hubs the checkpoint is bound to.

``activation``, ``primary_prep`` and ``post_activation`` included without the shipped playbook
(docs/variable-reference.md) compare each hub's live ``kube-system`` Namespace UID, with the
operation, against the identity the enabled checkpoint is bound to. The comparison runs before
the checkpoint enter, the Argo CD re-pause recovery and any other hub read or write, in execute,
``dry_run`` and native check mode. A hub context that now names another cluster is refused with
nothing written to either hub and the checkpoint left byte-identical.

Round 2 (pre-PR review of bb92ccc0): a reset directive never excuses the mismatch, in any mode,
because a preview's "writes nothing" could be overridden (C1: a caller-supplied ``_acm_preview``;
H2: a templated mode; H3: a play-level ``check_mode: false``). ``primary_prep`` refuses a
restore-only operation (C2), and ``checkpoint.enabled`` must be a real boolean (H1).
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

from ansible_collections.tomazb.acm_switchover.tests.conftest import _ansible_env, split_reserved_vars
from ansible_collections.tomazb.acm_switchover.tests.integration.argocd_fake_api import write_kubeconfig
from ansible_collections.tomazb.acm_switchover.tests.integration.migration_fake_api import FakeMigrationHub
from ansible_collections.tomazb.acm_switchover.tests.settings_payloads import with_complete_settings

IDENTITY_PATH = "/api/v1/namespaces/kube-system"
CHECKPOINT_MISMATCH = "Checkpoint operation identity does not match the current execution."
BARRIER_TASK = "Prove the hub physical identity the checkpoint is bound to"
ENTER_TASK = "Enter checkpointed phase"
RESET_IGNORED = "ignores checkpoint.reset and checkpoint.reset_from in every mode"
RESTORE_ONLY_REFUSAL = "primary_prep refuses a restore-only operation"
ENABLED_REFUSAL = "acm_switchover_execution.checkpoint.enabled must be true or false"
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
    "validate": ("validate", False),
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
    def _run(
        role: str,
        *,
        mode: str,
        drifted: str | None,
        directive: dict | None = None,
        enabled=True,
        variables_update: dict | None = None,
        injected: dict | None = None,
        operation_update: dict | None = None,
        checkpoint_update=None,
        play_update: dict | None = None,
        patches_served: bool = False,
        execution_mode_override: str | None = None,
        cli_args: tuple[str, ...] = (),
        env_update: dict[str, str] | None = None,
    ) -> Run:
        execution_mode, native_check = MODES[mode]
        if execution_mode_override is not None:
            execution_mode = execution_mode_override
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
        if patches_served:
            # Without this the fake's named ManagedCluster GET/PATCH can conceal a mutation.
            hubs[drifted].managed_cluster_patches_served = True
        try:
            for hub_role, hub in hubs.items():
                write_kubeconfig(
                    tmp_path / f"{hub_role}.kubeconfig",
                    context=f"{hub_role}-hub",
                    server=hub.url,
                    token="fixture-token",
                )
            checkpoint_path = tmp_path / "checkpoint.json"
            record = _checkpoint(role)
            if checkpoint_update is not None:
                checkpoint_update(record)
            checkpoint_path.write_text(json.dumps(record, indent=2), encoding="utf-8")
            checkpoint_config = {
                "enabled": enabled,
                "backend": "file",
                "path": str(checkpoint_path),
                **(directive or {}),
            }
            # #517: internal knobs reach the role as play vars; an injection stays a real extra var.
            play_vars, extra_vars = split_reserved_vars(
                {
                    "acm_switchover_hubs": {
                        hub_role: {"context": f"{hub_role}-hub", "kubeconfig": str(tmp_path / f"{hub_role}.kubeconfig")}
                        for hub_role in hubs
                    },
                    "acm_switchover_operation": {
                        "restore_only": False,
                        "method": "full",
                        "activation_method": "patch",
                        "old_hub_action": "secondary",
                        **(operation_update or {}),
                    },
                    "acm_switchover_execution": {
                        "mode": execution_mode,
                        "report_dir": str(tmp_path / "artifacts"),
                        "checkpoint": checkpoint_config,
                    },
                    # Bounded waits: a role that gets past its entry (the positive runs, or a copy
                    # without the barrier) must not poll for the fake controller's Restore.
                    "_acm_restore_poll_delays": [0, 0, 0],
                    "_acm_mc_reconcile_pause_seconds": 0,
                    "_acm_mc_readiness_poll_delays": [0],
                    **(variables_update or {}),
                }
            )
            extra_vars = with_complete_settings({**extra_vars, **(injected or {})})
            vars_file = tmp_path / "vars.yml"
            vars_file.write_text(yaml.safe_dump(extra_vars, sort_keys=False), encoding="utf-8")
            playbook = tmp_path / "direct-role.yml"
            playbook.write_text(
                yaml.safe_dump(
                    [
                        {
                            "hosts": "localhost",
                            "connection": "local",
                            "gather_facts": False,
                            "vars": play_vars,
                            **(play_update or {}),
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
            command.extend(cli_args)
            env = _ansible_env(_repo_root(), tmp_path)
            # Each lane's own conditional policy (H1 reproduces on the 2.16 floor's default).
            env.pop("ANSIBLE_ALLOW_BROKEN_CONDITIONALS", None)
            env.update(env_update or {})
            completed = subprocess.run(
                command,
                cwd=_repo_root(),
                capture_output=True,
                text=True,
                check=False,
                env=env,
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
@pytest.mark.parametrize("mode", tuple(MODES))
@pytest.mark.parametrize("role", ROLES)
def test_a_reset_directive_cannot_excuse_a_changed_hub_in_any_mode(run_direct_role, role, mode, directive):
    """Round 2: the barrier neutralises the directive in previews too, and says so."""
    run = run_direct_role(role, mode=mode, drifted=DRIFTED_ROLE[role], directive=DIRECTIVES[directive])
    _assert_refused_before_any_write(run, role)
    assert RESET_IGNORED in run.output


@pytest.mark.parametrize("directive", tuple(DIRECTIVES))
@pytest.mark.parametrize("role", ROLES)
def test_a_preview_with_a_reset_directive_still_enters_on_the_bound_hubs(run_direct_role, role, directive):
    """Neutralising the directive at the barrier leaves an ordinary preview reset working."""
    run = run_direct_role(role, mode="dry_run", drifted=None, directive=DIRECTIVES[directive])

    assert run.task_status(role, BARRIER_TASK) == "ok", run.output
    assert run.task_status(role, ENTER_TASK) == "ok", run.output
    for hub_role in ("primary", "secondary"):
        assert run.hubs[hub_role].writes == [], run.output
    assert run.after == run.before
    assert run.unwritten


def _at_activation(record: dict) -> None:
    # The journal update's phase check proceeds only when activation is the current phase.
    record.update(phase="activation", phase_status="enter")


@pytest.mark.parametrize("mode", ("dry_run", "check"))
def test_a_caller_supplied_preview_write_gate_cannot_reach_a_changed_hub(run_direct_role, mode):
    """C1: ``_acm_preview: false`` from extra vars made the Restore create run during a preview.
    #517 refuses the name in the entry's identity barrier, before it reads a hub."""
    run = run_direct_role(
        "activation",
        mode=mode,
        drifted="secondary",
        directive={"reset": True},
        checkpoint_update=_at_activation,
        injected={"_acm_preview": False},
    )
    assert run.completed.returncode != 0, run.output
    assert "ACM517_RESERVED_EXTRA_VARS" in run.output and "_acm_preview" in run.output
    for hub_role in ("primary", "secondary"):
        assert run.requests(hub_role) == [], run.requests(hub_role)
    assert run.after == run.before
    assert run.unwritten


@pytest.mark.parametrize("mode", ["dry_run", "validate"])
def test_a_templated_preview_does_not_apply_a_rewind(run_direct_role, mode):
    """Issue #718's reproduction: the role rendered a preview while the checkpoint action executed,
    so the rewind and the phase's completion were saved."""
    run = run_direct_role(
        "primary_prep",
        mode=mode,
        drifted=None,
        directive={"reset_from": "preflight"},
        variables_update={"preview_mode": mode},
        execution_mode_override="{{ preview_mode }}",
    )
    assert run.completed.returncode == 0, run.output
    assert run.task_status("primary_prep", ENTER_TASK) == "ok", run.output
    assert run.unwritten and run.after == run.before
    assert [write for hub in run.hubs.values() for write in hub.writes] == []


@pytest.mark.parametrize("changed", [False, True], ids=["same-hubs", "changed-hub"])
@pytest.mark.parametrize("role", ROLES)
def test_an_omitted_mode_saves_nothing(run_direct_role, role, changed):
    """Neither execute nor a preview to the role, and absent from every task argument."""
    run = run_direct_role(
        role,
        mode="execute",
        drifted=DRIFTED_ROLE[role] if changed else None,
        execution_mode_override="{{ nowhere_defined | default(omit) }}",
    )
    assert run.completed.returncode != 0, run.output
    assert run.unwritten and run.after == run.before
    assert [write for hub in run.hubs.values() for write in hub.writes] == []


def test_a_templated_preview_mode_cannot_carry_a_reset_past_a_changed_hub(run_direct_role):
    """H2: refused before the transition."""
    run = run_direct_role(
        "primary_prep",
        mode="dry_run",
        drifted="primary",
        directive={"reset_from": "preflight"},
        variables_update={"preview_mode": "dry_run"},
        patches_served=True,
        execution_mode_override="{{ preview_mode }}",
    )
    _assert_refused_before_any_write(run, "primary_prep")


def test_a_play_level_check_mode_override_cannot_carry_a_reset_past_a_changed_hub(run_direct_role):
    """H3: native --check, but the play sets check_mode: false, so the role really executes."""
    run = run_direct_role(
        "primary_prep",
        mode="check",
        drifted="primary",
        directive={"reset_from": "preflight"},
        play_update={"check_mode": False},
        patches_served=True,
    )
    assert run.hubs["primary"].managed_cluster_patches == [], run.output
    _assert_refused_before_any_write(run, "primary_prep")


def _restore_only_checkpoint(record: dict) -> None:
    record["operation_identity"].update(
        primary_context="", primary_cluster_uid="", restore_only=True, old_hub_action="none"
    )


RESTORE_ONLY_SOURCES: dict[str, dict[str, Any]] = {
    # The configured operation, as the review's fixture supplied it.
    "operation": {"operation_update": {"restore_only": True, "old_hub_action": "none"}},
    # The internal effective operation as restore_only.yml builds it: the configured operation
    # with its pins, while the configured operation itself stays a full switchover.
    "effective_operation": {
        "variables_update": {
            "_acm_effective_operation": {
                "restore_only": True,
                "method": "full",
                "activation_method": "patch",
                "old_hub_action": "none",
            }
        }
    },
}


@pytest.mark.parametrize("source", tuple(RESTORE_ONLY_SOURCES))
def test_primary_prep_refuses_a_restore_only_operation_before_any_hub_read(run_direct_role, source):
    """C2: a restore-only checkpoint binds no primary, so primary_prep must not reach one."""
    run = run_direct_role(
        "primary_prep",
        mode="execute",
        drifted="primary",
        checkpoint_update=_restore_only_checkpoint,
        patches_served=True,
        **RESTORE_ONLY_SOURCES[source],
    )
    assert run.completed.returncode != 0, run.output
    assert RESTORE_ONLY_REFUSAL in run.output
    assert run.task_status("primary_prep", BARRIER_TASK) is None, run.output
    assert run.task_status("primary_prep", ENTER_TASK) is None, run.output
    for hub_role in ("primary", "secondary"):
        assert run.requests(hub_role) == [], run.requests(hub_role)
    assert run.after == run.before
    assert run.unwritten


@pytest.mark.parametrize("value", [" true ", "true", "false"], ids=["padded-true", "string-true", "string-false"])
def test_a_checkpoint_enabled_that_is_not_a_boolean_is_refused_before_any_hub_read(run_direct_role, value):
    """H1: the checkpoint action reads " true " as enabled while Ansible's bool filter does not."""
    run = run_direct_role("primary_prep", mode="execute", drifted="primary", enabled=value, patches_served=True)
    assert run.completed.returncode != 0, run.output
    assert ENABLED_REFUSAL in run.output
    assert run.task_status("primary_prep", BARRIER_TASK) is None, run.output
    assert run.task_status("primary_prep", ENTER_TASK) is None, run.output
    for hub_role in ("primary", "secondary"):
        assert run.requests(hub_role) == [], run.requests(hub_role)
    assert run.after == run.before
    assert run.unwritten


@pytest.mark.parametrize("value", [True, False], ids=["true", "false"])
def test_a_boolean_checkpoint_enabled_decides_the_identity_proof(run_direct_role, value):
    """H1 controls: a real boolean is accepted, and only true runs the comparison.

    A dictionary without the key is refused before either (#630).
    """
    run = run_direct_role("primary_prep", mode="execute", drifted="primary", enabled=value, patches_served=True)
    assert ENABLED_REFUSAL not in run.output
    if value is True:
        _assert_refused_before_any_write(run, "primary_prep")
    else:
        # No enabled checkpoint, no recorded identity to compare against (base behaviour).
        assert run.task_status("primary_prep", BARRIER_TASK) == "skipping", run.output
        for hub_role in ("primary", "secondary"):
            assert not [r for r in run.requests(hub_role) if r["path"] == IDENTITY_PATH], run.requests(hub_role)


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


# Round 3: the tag selections a direct caller can make around the role. The proof's include
# carries the same tags as the role's writers (the role's own, inherited), so none of them runs
# a writer without it: a statically imported role tagged and selected, and the two selections
# that drop always-tagged tasks.
DIRECT_TAG_SELECTIONS = {
    "imported-role-tag-selected": "roles",
    "skip-always": ("--skip-tags", "always"),
    "skip-tagged": ("--skip-tags", "tagged"),
}


@pytest.mark.parametrize("selection", tuple(DIRECT_TAG_SELECTIONS))
@pytest.mark.parametrize("role", ROLES)
def test_no_tag_selection_separates_the_entry_proof_from_the_role(run_direct_role, role, selection):
    if selection == "imported-role-tag-selected":
        run = run_direct_role(
            role,
            mode="execute",
            drifted=DRIFTED_ROLE[role],
            play_update={"roles": [{"role": f"tomazb.acm_switchover.{role}", "tags": ["phase"]}]},
            cli_args=("--tags", "phase"),
        )
    else:
        run = run_direct_role(
            role, mode="execute", drifted=DRIFTED_ROLE[role], cli_args=DIRECT_TAG_SELECTIONS[selection]
        )
    _assert_refused_before_any_write(run, role)


@pytest.mark.parametrize("mode", tuple(MODES))
@pytest.mark.parametrize("role", ROLES)
def test_the_hubs_the_checkpoint_is_bound_to_still_enter(run_direct_role, role, mode):
    run = run_direct_role(role, mode=mode, drifted=None)

    assert run.task_status(role, BARRIER_TASK) == "ok", run.output
    # Entering the next phase writes it as the current one, where the run writes at all (#646).
    assert run.task_status(role, ENTER_TASK) == ("changed" if mode == "execute" else "ok"), run.output
    assert CHECKPOINT_MISMATCH not in run.output
    # The identity proof is the first request each hub sees.
    for hub_role in ("primary", "secondary"):
        identity_reads = [
            index for index, request in enumerate(run.requests(hub_role)) if request["path"] == IDENTITY_PATH
        ]
        assert identity_reads, run.requests(hub_role)
        assert all(request["path"] in DISCOVERY for request in run.requests(hub_role)[: identity_reads[0]])
