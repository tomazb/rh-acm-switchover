"""#681: role entries over a migration journal that no completed preflight precedes.

docs/variable-reference.md supports entering the phase roles without the playbooks: a user play
binds the checkpoint with ``preflight`` (``tasks_from: identity_barrier``), then includes
``activation``, and later plays include ``post_activation`` and ``finalization``. ``preflight``
is never marked complete there, and activation records the migration journal. The checkpoints
below are the ones those roles write, never hand-written, because a fixture that lists
``preflight`` as completed hides the refusal this file is about. The flows read the identity the
checkpoint records after every play and enter again on that file, because a directive that damages
the binding only shows at the next entry.
"""

from __future__ import annotations

import json
import subprocess
from types import SimpleNamespace

import pytest
import yaml

from ansible_collections.tomazb.acm_switchover.tests.conftest import _ansible_env, split_reserved_vars
from ansible_collections.tomazb.acm_switchover.tests.integration import (
    test_backup_continuity_runtime as backup_continuity,
)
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
from ansible_collections.tomazb.acm_switchover.tests.settings_payloads import with_complete_settings

RESTORES = "/apis/cluster.open-cluster-management.io/v1beta1/namespaces/open-cluster-management-backup/restores"
WRITE_METHODS = {"POST", "PATCH", "PUT", "DELETE"}
CHECKPOINT_MISMATCH = "Checkpoint operation identity does not match the current execution."
run_backup_entry = backup_continuity.run_backup_entry  # the shared fixture, registered here

BARRIER = ("preflight", {"tasks_from": "identity_barrier"})
BOUND = {"primary": "uid-primary", "secondary": "uid-secondary"}
MODES = {"execute": ("execute", False), "dry_run": ("dry_run", False), "check": ("execute", True)}
TEMPLATED_MODE = "{{ run_mode }}"  # constant for the whole run
OMITTED_MODE = "{{ nowhere_defined | default(omit) }}"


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

    def play(*entries, mode="execute", directive=None, operation=None, variables=None, hub_fields=None, env=None):
        execution_mode, native_check = MODES.get(mode, (mode, False))
        payload = with_complete_settings(
            {
                "run_mode": "execute",
                "acm_switchover_hubs": {
                    role: {
                        "context": f"{role}-hub",
                        "kubeconfig": str(tmp_path / f"{role}.kubeconfig"),
                        **(hub_fields or {}),
                    }
                    for role in hubs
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
        )
        vars_file = tmp_path / "vars.yml"
        # #517: internal knobs reach the role as play vars.
        play_vars, extra_vars = split_reserved_vars(payload)
        vars_file.write_text(yaml.safe_dump(extra_vars, sort_keys=False), encoding="utf-8")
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
                [
                    {
                        "hosts": "localhost",
                        "connection": "local",
                        "gather_facts": False,
                        "vars": play_vars,
                        "tasks": tasks,
                    }
                ],
                sort_keys=False,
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
            env={**_ansible_env(_repo_root(), tmp_path), **(env or {})},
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


# Round 10: a reset directive at a later phase leaves the recorded identity alone.

UNCOMPARED_SCHEMA = 'The checkpoint schema_version is not "2.0"'
REFUSED_UNBOUND = "Checkpoint has no established operation identity; run the preflight identity barrier first."


def _identity(flow) -> str:
    """The recorded identity as it is serialized in the file."""
    return json.dumps(json.loads(flow.checkpoint.read_text(encoding="utf-8"))["operation_identity"])


def _steps(flow, *steps):
    """Run each (entry, directive) in its own invocation over the file the previous one left."""
    recorded = _identity(flow)
    for role, directive in steps:
        run = flow.play(role, directive=directive)
        assert run.returncode == 0, (role, directive, run.output)
        assert _identity(flow) == recorded, (role, directive)
        assert role in run.record["completed_phases"]
        assert run.record["operational_data"]["migration_backups"]
    uids = json.loads(recorded)
    assert {role: uids[f"{role}_cluster_uid"] for role in BOUND} == BOUND


@pytest.mark.parametrize("phase", ["activation", "post_activation"])
@pytest.mark.parametrize("directive", ["reset", "reset_from"])
def test_a_directive_keeps_the_binding_for_every_later_entry(flow, phase, directive):
    _enter_activation(flow)
    config = {"reset": True} if directive == "reset" else {"reset_from": phase}
    following = "post_activation" if phase == "activation" else "activation"
    if phase == "post_activation":
        _steps(flow, (phase, None))
    # With the directive, with it again, without it, and the other role with and without it.
    _steps(flow, (phase, config), (phase, config), (phase, None), (following, config), (following, None))
    _save_backup_schedule(flow)
    _steps(flow, ("finalization", None), ("finalization", None))


@pytest.mark.parametrize("config", [{"reset": True}, {"reset_from": "finalization"}], ids=["reset", "reset_from"])
def test_a_directive_at_finalization_keeps_the_binding(flow, config):
    """A completed finalization refuses both directives itself, so the second entry has none."""
    _enter_activation(flow)
    _steps(flow, ("post_activation", None))
    _save_backup_schedule(flow)
    _steps(flow, ("finalization", config))
    again = flow.play("finalization", directive=config)
    assert "completed assessment cannot reset or rewind the checkpoint" in again.output
    assert again.unwritten and again.writes == []
    _steps(flow, ("finalization", None))


def test_a_reset_left_in_the_config_does_not_stop_the_next_role(flow):
    """One config for every play: the reset applies at the barrier and is inert after it."""
    run = flow.play(BARRIER, "activation", directive={"reset": True})
    assert run.returncode == 0, run.output
    _steps(flow, ("post_activation", {"reset": True}), ("post_activation", {"reset": True}))


@pytest.mark.parametrize("config", [None, {"reset": True}, {"reset_from": "activation"}])
@pytest.mark.parametrize(
    "mode, supplied",
    [("execute", False), ("execute", True), (TEMPLATED_MODE, False)],
    ids=["fresh", "supplied-uids", "templated-execute"],
)
def test_activation_without_a_recorded_binding_is_refused_before_any_write(flow, config, mode, supplied):
    refused = flow.play("activation", mode=mode, directive=config, **(_supplied_uids() if supplied else {}))

    assert refused.returncode != 0, refused.output
    assert REFUSED_UNBOUND in " ".join(refused.output.split()), refused.output
    assert refused.writes == [] and not flow.checkpoint.exists()

    # The advice works: the barrier binds, with the same directive still set.
    bound = flow.play(BARRIER, "activation", mode=mode, directive=config)
    assert bound.returncode == 0, bound.output
    identity = bound.record["operation_identity"]
    assert {role: identity[f"{role}_cluster_uid"] for role in BOUND} == BOUND


def _supplied_uids() -> dict:
    """Every public place a caller could name another cluster in."""
    return {
        "hub_fields": {"cluster_uid": "uid-supplied"},
        "variables": {"acm_switchover_hub_identities": {role: {"cluster_uid": "uid-supplied"} for role in BOUND}},
    }


@pytest.mark.parametrize("config", [{"reset": True}, {"reset_from": "activation"}], ids=["reset", "reset_from"])
def test_a_supplied_uid_never_becomes_the_binding_at_a_later_phase(flow, config):
    _enter_activation(flow)
    recorded = _identity(flow)
    for role in ("activation", "post_activation"):
        run = flow.play(role, directive=config, **_supplied_uids())
        assert run.returncode == 0, run.output
        assert _identity(flow) == recorded


@pytest.mark.parametrize(
    "config", [None, {"reset": True}, {"reset_from": "finalization"}], ids=["plain", "reset", "reset_from"]
)
@pytest.mark.parametrize("completed", [[], ["activation", "post_activation"]], ids=["nothing-completed", "completed"])
@pytest.mark.parametrize("mode", ["execute", TEMPLATED_MODE], ids=["literal", "templated-execute"])
def test_a_journal_that_names_no_hub_gets_no_recovery_write(run_backup_entry, config, completed, mode):
    """Edited by hand: no shipped flow records a journal without an identity, because
    status: update refuses to write one. Recovery would PATCH an Application on each hub."""

    def unbind(state):
        state.update(completed_phases=completed, phase_status="fail", operation_identity=None)
        state["operational_data"].update(
            argocd_repause_required={"failed_phase": "finalization", "recorded_at": "2026-10-01T00:00:00Z"},
            argocd_run_id="backup-retry-fixture",
            argocd_discovery_namespaces={"primary": ["argocd"], "secondary": ["argocd"]},
        )

    result, primary, secondary, path, before, _unused = run_backup_entry(
        completed=False,
        state_edit=unbind,
        actual_argocd=True,
        reset=config,
        mode=mode,
        extra={
            "run_mode": "execute",
            "acm_switchover_argocd": {"namespace": "argocd", "run_id": "backup-retry-fixture"},
        },
    )

    output = " ".join((result.stdout + result.stderr).split())
    assert result.returncode != 0, output
    assert "run preflight with checkpoint.reset: true, which discards the recorded migration journal." in output
    assert "barrier first" not in output
    assert primary.writes == [] and secondary.writes == []
    assert path.read_bytes() == before and b"argocd_repause_required" in before


def test_a_record_an_earlier_build_emptied_is_refused_with_the_way_out(flow):
    """Edited to what a rewind at a later phase left behind before this change."""
    _enter_activation(flow)
    record = json.loads(flow.checkpoint.read_text(encoding="utf-8"))
    record["operation_identity"].update(primary_cluster_uid="", secondary_cluster_uid="")
    flow.checkpoint.write_text(json.dumps(record), encoding="utf-8")

    for directive in (None, {"reset": True}, {"reset_from": "post_activation"}):
        refused = flow.play("post_activation", directive=directive)
        output = " ".join(refused.output.split())
        assert refused.returncode != 0, output
        assert "It records no cluster UID for either hub, so no hub can match it." in output
        assert "Run again with the hubs" not in output
        assert refused.unwritten and refused.writes == []

    restarted = flow.play(BARRIER, directive={"reset": True})
    assert restarted.returncode == 0, restarted.output
    uids = restarted.record["operation_identity"]
    assert {role: uids[f"{role}_cluster_uid"] for role in BOUND} == BOUND
    assert "migration_backups" not in restarted.record["operational_data"]


def test_a_rewind_does_not_turn_another_schema_into_a_trusted_binding(flow):
    """The record names A/B and the first entry runs on A/C. The comparison does not cover schema
    3.0. Saved as 2.0 by the rewind, A/B would vouch for the journal frozen on C."""
    assert flow.play(BARRIER).returncode == 0
    record = json.loads(flow.checkpoint.read_text(encoding="utf-8"))
    record.update(schema_version="3.0", completed_phases=["preflight", "primary_prep"])
    flow.checkpoint.write_text(json.dumps(record), encoding="utf-8")
    rewind = {"reset_from": "primary_prep"}

    flow.hubs["secondary"].cluster_uid = "uid-hub-c"
    on_c = flow.play("activation", directive=rewind)
    flow.hubs["secondary"].cluster_uid = BOUND["secondary"]
    on_b = flow.play("activation")

    assert on_b.returncode != 0 and on_b.writes == [], (on_c.record, on_b.output)
    assert on_c.returncode != 0 and on_c.unwritten and on_c.writes == [], on_c.output
    assert UNCOMPARED_SCHEMA in " ".join(on_c.output.replace('\\"', '"').split())
    assert "migration_backups" not in on_b.record["operational_data"]

    # The advice works.
    restarted = flow.play(BARRIER, "activation", directive={"reset": True})
    assert restarted.returncode == 0, restarted.output
    _steps(flow, ("activation", None))


@pytest.mark.parametrize("role", ["activation", "post_activation", "finalization"])
@pytest.mark.parametrize("config", [None, {"reset": True}], ids=["plain", "reset"])
def test_another_schema_gets_no_recovery_write_on_a_changed_hub(run_backup_entry, role, config):
    """The record looks bound and has a pending re-pause, which each role runs right after its enter."""
    phases = ["preflight", "primary_prep", "activation", "post_activation", "finalization"]

    def other_schema(state):
        state.update(schema_version="3.0", completed_phases=phases[: phases.index(role)], phase_status="fail")
        state["operational_data"].update(
            argocd_repause_required={"failed_phase": role, "recorded_at": "2026-10-01T00:00:00Z"},
            argocd_run_id="backup-retry-fixture",
            argocd_discovery_namespaces={"primary": ["argocd"], "secondary": ["argocd"]},
        )

    result, primary, secondary, path, before, _unused = run_backup_entry(
        entry_role=role,
        completed=False,
        wrong_identity=True,
        state_edit=other_schema,
        actual_argocd=True,
        reset=config,
        extra={"acm_switchover_argocd": {"namespace": "argocd", "run_id": "backup-retry-fixture"}},
    )

    output = " ".join((result.stdout + result.stderr).replace('\\"', '"').split())
    assert result.returncode != 0, output
    assert UNCOMPARED_SCHEMA in output and "which discards the recorded migration journal" in output
    assert primary.writes == [] and secondary.writes == []
    assert path.read_bytes() == before


def _other_schema_with_a_rewind(run_backup_entry, **mode):
    def other_schema(state):
        state.update(
            schema_version="3.0", completed_phases=["preflight", "primary_prep", "activation", "post_activation"]
        )

    result, primary, secondary, path, before, _unused = run_backup_entry(
        completed=False, state_edit=other_schema, reset={"reset_from": "post_activation"}, **mode
    )
    output = " ".join((result.stdout + result.stderr).replace('\\"', '"').split())
    assert path.read_bytes() == before, output
    assert primary.writes == [] and secondary.writes == []
    return result, output


@pytest.mark.parametrize("mode", ["dry_run", "validate"])
def test_a_templated_preview_of_finalization_does_not_rewrite_another_schema(run_backup_entry, mode):
    """A previewed finalization runs no active proof, so its checkpoint enter is the one to leave the
    record alone (#718)."""
    _result, output = _other_schema_with_a_rewind(run_backup_entry, mode=TEMPLATED_MODE, extra={"run_mode": mode})
    assert UNCOMPARED_SCHEMA not in output


@pytest.mark.parametrize("mode", ["execute", "Execute", ""])
@pytest.mark.parametrize("shape", ["literal", "templated"])
def test_finalization_rewrites_another_schema_in_no_mode_that_can_save(run_backup_entry, mode, shape):
    """The role proves the hubs when the mode is execute, and its input check refuses an unknown mode."""
    supplied = {"mode": mode} if shape == "literal" else {"mode": TEMPLATED_MODE, "extra": {"run_mode": mode}}
    result, output = _other_schema_with_a_rewind(run_backup_entry, **supplied)

    assert result.returncode != 0, output
    assert (UNCOMPARED_SCHEMA if mode == "execute" else "Invalid execution.mode") in output


def test_finalization_with_an_omitted_mode_does_not_rewrite_another_schema(run_backup_entry):
    """The input check sees no mode and passes, and the role skips its proof: on ansible-core 2.16 it
    compares a placeholder text with execute."""
    result, output = _other_schema_with_a_rewind(run_backup_entry, mode=OMITTED_MODE)
    assert result.returncode != 0 and "acm_switchover_execution is missing mode." in output


@pytest.mark.parametrize("wrong", [False, True], ids=["same-hubs", "changed-hub"])
def test_finalization_with_an_omitted_mode_saves_nothing_without_a_proof(run_backup_entry, wrong):
    result, primary, secondary, path, before, _unused = run_backup_entry(
        completed=False, wrong_identity=wrong, mode=OMITTED_MODE
    )
    output = result.stdout + result.stderr
    assert path.read_bytes() == before, output
    assert result.returncode != 0 and "acm_switchover_execution is missing mode." in output
    assert "place_holder" not in output
    assert primary.writes == [] and secondary.writes == []
