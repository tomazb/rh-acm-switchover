"""#646: what the preflight identity barrier refuses, through the shipped playbooks.

Each refusal comes before the Argo CD re-pause recovery, which is the first step after the
barrier that writes to a hub. Both hubs are fakes that record every request.
"""

from __future__ import annotations

import copy
import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml
from test_checkpoint_rewind_fence_runtime import _transition
from test_direct_entry_journal_runtime import (
    BARRIER,
    BOUND,
    _enter_activation,
    _save_backup_schedule,
)
from test_direct_entry_journal_runtime import flow as _flow_fixture
from test_journal_rescue_runtime import _checkpoint, _journal, _marker, _running, _variables, _writes

from ansible_collections.tomazb.acm_switchover.tests.conftest import COLLECTION_VERSION, _ansible_env

# Re-export pytest fixture from test_direct_entry_journal_runtime for tests in this module.
flow = _flow_fixture

COLLECTION = Path(__file__).resolve().parents[2]
UNCOMPARED = 'The checkpoint schema_version is not "2.0"'
MISMATCH = "Checkpoint operation identity does not match the current execution."
FULL_RESET = "To start a new execution, run preflight with checkpoint.reset: true"
BARRIER_TASK = "TASK [tomazb.acm_switchover.preflight : Enter checkpointed phase]"
LIVE = {"primary": "LIVE-PRIMARY", "secondary": "LIVE-SECONDARY"}


def _record(restore_only=False, *, journal=True, **fields) -> dict:
    """A run of an earlier build that failed in activation, with an Argo CD re-pause still owed."""
    data = {"argocd_repause_required": _marker()}
    if journal:
        data["migration_backups"] = _journal()
    record = _checkpoint(**data)
    record["operation_identity"]["collection_version"] = ""
    record["completed_phases"] = ["preflight"] if restore_only else ["preflight", "primary_prep"]
    if restore_only:
        record["operation_identity"].update(
            primary_context="", primary_cluster_uid="", method="full", restore_only=True, old_hub_action="none"
        )
    record.update(fields)
    return record


def _play(run_distinct_hub_playbook, record, *, restore_only=False, hub="LIVE-SECONDARY", directive=None, **kwargs):
    variables = _variables(manage=False, resume_on_failure=False)
    variables["acm_switchover_execution"] = {"checkpoint": dict(directive or {})}
    # What dry_run reads in place of the live hubs.
    variables["acm_switchover_test_overrides"] = {
        "non_live_hub_identities": {"primary": {"cluster_uid": LIVE["primary"]}, "secondary": {"cluster_uid": hub}}
    }
    return run_distinct_hub_playbook(
        restore_only=restore_only,
        secondary_uid=hub,
        primary_applications=[_running("primary-owned")],
        secondary_applications=[_running("secondary-owned")],
        checkpoint_record=record,
        variables=variables,
        **kwargs,
    )


def _output(run) -> str:
    """Without line breaks, which newer cores add to a failure, and the JSON escapes of older ones."""
    return " ".join((run.completed.stdout + run.completed.stderr).replace("\\", "").split())


def _assert_refused_at_the_barrier(run, *messages):
    output = _output(run)
    assert _writes(run.primary_requests) == [] and _writes(run.secondary_requests) == []
    assert run.completed.returncode != 0, output
    for message in messages:
        assert message in output, output
    assert run.checkpoint_after == run.checkpoint_before
    assert run.checkpoint_stat_after == run.checkpoint_stat_before
    assert "Mark checkpoint phase completion" not in output


PLAYBOOKS = pytest.mark.parametrize("restore_only", [False, True], ids=["switchover", "restore-only"])
PREVIEWS: dict[str, dict] = {"dry_run": {"mode": "dry_run"}, "check": {"native_check": True}}


@PLAYBOOKS
def test_the_owed_repause_is_the_first_write_after_the_barrier(run_distinct_hub_playbook, restore_only):
    """The control for every refusal below: the same record on its own hubs does write."""
    run = _play(run_distinct_hub_playbook, _record(restore_only), restore_only=restore_only)
    assert [patch["name"] for patch in run.secondary_patches] == ["secondary-owned"], _output(run)
    # It was recorded without a version, and is bound to this one now.
    assert run.checkpoint["operation_identity"]["collection_version"] == COLLECTION_VERSION
    assert run.checkpoint["operational_data"]["migration_backups"] == _journal()


@PLAYBOOKS
@pytest.mark.parametrize("schema", ["3.0", None, 2.0, "1.0"], ids=["newer", "null", "number", "legacy"])
@pytest.mark.parametrize("directive", [None, {"reset_from": "activation"}], ids=["plain", "rewind"])
def test_another_schema_is_refused_before_the_argocd_recovery(
    run_distinct_hub_playbook, restore_only, schema, directive
):
    """The hub is another one as well, which a record of schema 2.0 would have been refused for."""
    record = _record(restore_only, schema_version=schema)
    run = _play(run_distinct_hub_playbook, record, restore_only=restore_only, hub="UID-C", directive=directive)
    _assert_refused_at_the_barrier(run, UNCOMPARED, FULL_RESET)


@PLAYBOOKS
def test_a_rewind_does_not_move_a_journal_to_another_hub(run_distinct_hub_playbook, restore_only):
    """The journal names a Restore on the recorded secondary. Only the full reset discards it."""
    record = _record(restore_only, phase="activation")
    record["completed_phases"].append("activation")
    moved: dict = {"restore_only": restore_only, "hub": "UID-C"}

    run = _play(run_distinct_hub_playbook, record, directive={"reset_from": "activation"}, **moved)
    _assert_refused_at_the_barrier(run, MISMATCH, f"{FULL_RESET}, which discards the recorded migration journal.")

    run = _play(run_distinct_hub_playbook, record, directive={"reset": True}, **moved)
    assert run.checkpoint["operation_identity"]["secondary_cluster_uid"] == "UID-C", _output(run)
    assert "migration_backups" not in run.checkpoint["operational_data"]
    assert run.secondary_patches == []


OWED = {
    "argocd-repause": {"argocd_repause_required": _marker()},
    "auto-import-reset": {"auto_import_strategy_changed": True},
    "nothing": {},
}


@PLAYBOOKS
@pytest.mark.parametrize("owed", tuple(OWED))
def test_a_rewind_of_preflight_does_not_move_the_checkpoint_to_another_hub(
    run_distinct_hub_playbook, restore_only, owed
):
    """Without a journal as well: the re-pause recovery would patch the Applications of the new hub."""
    record = _record(restore_only)
    data = _checkpoint()["operational_data"] if owed != "nothing" else {}
    record["operational_data"] = {**data, **OWED[owed]}
    run = _play(
        run_distinct_hub_playbook,
        record,
        restore_only=restore_only,
        hub="UID-C",
        directive={"reset_from": "preflight"},
    )
    _assert_refused_at_the_barrier(run, MISMATCH, f"{FULL_RESET}.")


CONFIGMAP = "/api/v1/namespaces/multicluster-engine/configmaps/import-controller-config"


@pytest.mark.parametrize("moved", [True, False], ids=["another-hub", "recorded-hub"])
def test_a_rewind_never_resets_the_auto_import_strategy_of_another_hub(flow, moved):  # noqa: F811
    """Activation changed the strategy on the recorded secondary and failed before its journal.

    The ConfigMap on the hub of the retry carries no ownership marker, so only the recorded flag
    can make finalization delete it. The recorded hub is the control that the roles get that far.
    """
    bound = flow.play(BARRIER)
    assert bound.returncode == 0, bound.output
    _save_backup_schedule(flow)
    record = json.loads(flow.checkpoint.read_text(encoding="utf-8"))
    record.update(phase="activation", phase_status="fail", completed_phases=["preflight", "primary_prep"])
    record["operational_data"]["auto_import_strategy_changed"] = True
    flow.checkpoint.write_text(json.dumps(record), encoding="utf-8")
    hub = flow.hubs["secondary"]
    discovery = hub._discovery
    hub._discovery = lambda: {
        **discovery(),
        CONFIGMAP: {
            "apiVersion": "v1",
            "kind": "ConfigMap",
            "metadata": {
                "name": "import-controller-config",
                "namespace": "multicluster-engine",
                "resourceVersion": "1",
            },
            "data": {"autoImportStrategy": "ImportAndSync"},
        },
    }
    if moved:
        hub.cluster_uid = "uid-hub-c"

    run = flow.play(BARRIER, "activation", "post_activation", "finalization", directive={"reset_from": "preflight"})

    deleted = [request["path"] for request in run.writes if request["method"] == "DELETE"]
    if moved:
        assert deleted == [], run.output
        assert run.returncode != 0 and run.writes == [] and run.unwritten, run.output
        assert MISMATCH in " ".join(run.output.split())
    else:
        assert CONFIGMAP in deleted, run.output


@pytest.mark.parametrize("journal", [True, False], ids=["journal", "journal-free"])
def test_a_rewind_on_the_recorded_hubs_still_runs(run_distinct_hub_playbook, journal):
    record = _record(journal=journal, phase="activation")
    record["completed_phases"].append("activation")

    run = _play(run_distinct_hub_playbook, record, directive={"reset_from": "activation"})

    assert MISMATCH not in _output(run)
    assert [patch["name"] for patch in run.secondary_patches] == ["secondary-owned"], _output(run)
    assert run.checkpoint["completed_phases"] == ["preflight", "primary_prep"]
    assert ("migration_backups" in run.checkpoint["operational_data"]) is journal


@PLAYBOOKS
@pytest.mark.parametrize("preview", tuple(PREVIEWS))
def test_a_preview_refuses_the_full_reset(run_distinct_hub_playbook, restore_only, preview):
    run = _play(
        run_distinct_hub_playbook,
        _record(restore_only),
        restore_only=restore_only,
        directive={"reset": True},
        **PREVIEWS[preview],
    )
    _assert_refused_at_the_barrier(run, "checkpoint.reset: true cannot be combined with dry_run or check mode")


def test_validate_accepts_the_full_reset_and_keeps_the_checkpoint(run_distinct_hub_playbook):
    run = _play(run_distinct_hub_playbook, _record(), directive={"reset": True}, mode="validate", hub="UID-C")
    assert BARRIER_TASK in run.completed.stdout
    assert MISMATCH not in _output(run) and "cannot be combined" not in _output(run)
    assert run.checkpoint_after == run.checkpoint_before
    assert _writes(run.primary_requests) == [] and _writes(run.secondary_requests) == []


@PLAYBOOKS
@pytest.mark.parametrize("journal", [True, False], ids=["journal", "journal-free"])
def test_another_version_is_refused_before_the_argocd_recovery(run_distinct_hub_playbook, restore_only, journal):
    record = _record(restore_only, journal=journal)
    record["operation_identity"]["collection_version"] = "0.0.1"
    run = _play(run_distinct_hub_playbook, record, restore_only=restore_only)
    discards = ", which discards the recorded migration journal" if journal else ""
    _assert_refused_at_the_barrier(
        run,
        "To continue it, install version 0.0.1.",
        f"this is version {COLLECTION_VERSION}",
        f"{FULL_RESET}{discards}.",
    )


def _barrier_status(output: str) -> str:
    """The word Ansible prints for the barrier task: ok, or changed."""
    return output[output.index(BARRIER_TASK) :].splitlines()[1].split(":")[0]


def test_the_barrier_is_changed_once(flow):  # noqa: F811
    first = flow.play(BARRIER)
    assert first.returncode == 0, first.output
    assert first.record["operation_identity"]["collection_version"] == COLLECTION_VERSION
    assert _barrier_status(first.output) == "changed"

    second = flow.play(BARRIER)
    assert second.returncode == 0, second.output
    assert second.unwritten and _barrier_status(second.output) == "ok"


@pytest.mark.parametrize("injected", ["True", "False"])
def test_a_rewind_is_applied_once_in_the_real_roles_without_fact_injection(flow, injected):  # noqa: F811
    _enter_activation(flow)
    run = flow.play(
        "activation",
        "post_activation",
        directive={"reset_from": "activation"},
        env={"ANSIBLE_INJECT_FACT_VARS": injected},
    )
    assert run.returncode == 0, run.output
    assert run.record["completed_phases"] == ["activation", "post_activation"]


def test_role_entries_accept_a_record_without_a_version_and_refuse_another_version(flow):  # noqa: F811
    """A role entry compares and never binds, so it leaves the empty version as it is."""
    _enter_activation(flow)
    record = json.loads(flow.checkpoint.read_text(encoding="utf-8"))
    assert record["operation_identity"]["collection_version"] == COLLECTION_VERSION

    def recorded_by(version):
        changed = copy.deepcopy(record)
        changed["operation_identity"]["collection_version"] = version
        flow.checkpoint.write_text(json.dumps(changed), encoding="utf-8")

    recorded_by("0.0.1")
    for role in ("activation", "post_activation"):
        refused = flow.play(role)
        assert refused.returncode != 0 and refused.unwritten and refused.writes == []
        assert "To continue it, install version 0.0.1." in " ".join(refused.output.split()), refused.output

    recorded_by("")
    verified = flow.play("post_activation")
    assert verified.returncode == 0, verified.output
    assert verified.record["completed_phases"] == ["activation", "post_activation"]
    assert verified.record["operation_identity"]["collection_version"] == ""


def _barrier_play(tmp_path, checkpoint, identity_barrier, *, mode):
    task = _transition("preflight", "enter")
    task["tomazb.acm_switchover.checkpoint_phase"].update(
        identity_barrier=identity_barrier,
        hubs="{{ acm_switchover_hubs }}",
        operation={"method": "passive", "restore_only": False},
        execution="{{ acm_switchover_execution }}",
        test_overrides={"non_live_hub_identities": {role: {"cluster_uid": uid} for role, uid in LIVE.items()}},
    )
    variables = {
        "wanted": True,
        "acm_switchover_hubs": {
            role: {"context": f"{role}-hub", "kubeconfig": str(tmp_path / f"{role}.missing")} for role in LIVE
        },
        "acm_switchover_execution": {
            "mode": mode,
            "checkpoint": {"enabled": True, "backend": "file", "path": str(checkpoint)},
        },
    }
    report = {"name": "Show the entry", "ansible.builtin.debug": {"var": "entry.hub_identities"}}
    return [
        {
            "hosts": "localhost",
            "connection": "local",
            "gather_facts": False,
            "vars": variables,
            "tasks": [{**task, "register": "entry"}, report],
        }
    ]


def _run_play(tmp_path, play, env):
    playbook = tmp_path / "play.yml"
    playbook.write_text(yaml.safe_dump(play, sort_keys=False), encoding="utf-8")
    return subprocess.run(
        ["ansible-playbook", str(playbook), "-i", "localhost,"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
        env=env,
        timeout=300,
    )


@pytest.mark.parametrize("value", ["yes", "true", "{{ 'on' }}", 1, None], ids=["yes", "true", "template", "1", "null"])
def test_a_barrier_flag_that_is_not_a_boolean_is_refused(tmp_path, value):
    """Ran as an ordinary entry, which reads no hub."""
    checkpoint = tmp_path / "checkpoint.json"
    env = _ansible_env(COLLECTION.parents[2], tmp_path)
    run = _run_play(tmp_path, _barrier_play(tmp_path, checkpoint, value, mode="execute"), env)
    output = " ".join((run.stdout + run.stderr).split())
    assert run.returncode != 0, output
    assert "identity_barrier must be true or false, not" in output
    assert not checkpoint.exists()


@pytest.mark.parametrize("value", [True, "{{ wanted }}", "{{ wanted | bool }}"], ids=["literal", "template", "filter"])
def test_a_boolean_barrier_flag_runs_the_barrier(tmp_path, value):
    env = _ansible_env(COLLECTION.parents[2], tmp_path)
    run = _run_play(tmp_path, _barrier_play(tmp_path, tmp_path / "checkpoint.json", value, mode="dry_run"), env)
    assert run.returncode == 0, run.stdout + run.stderr
    assert LIVE["secondary"] in run.stdout


def test_an_installed_collection_records_its_own_version(tmp_path, flow):  # noqa: F811
    """Built and installed by ansible-galaxy: it has MANIFEST.json and no galaxy.yml."""
    version = "99.98.97"
    source = tmp_path / "source"
    shutil.copytree(COLLECTION, source, ignore=shutil.ignore_patterns("tests", "__pycache__", "*.tar.gz"))
    metadata = yaml.safe_load((source / "galaxy.yml").read_text(encoding="utf-8"))
    (source / "galaxy.yml").write_text(yaml.safe_dump({**metadata, "version": version}), encoding="utf-8")
    env = _ansible_env(COLLECTION.parents[2], tmp_path)
    root = tmp_path / "installed"
    for command in (
        ["build", str(source), "--output-path", str(tmp_path)],
        ["install", str(tmp_path / f"tomazb-acm_switchover-{version}.tar.gz"), "--no-deps", "-p", str(root)],
    ):
        done = subprocess.run(
            ["ansible-galaxy", "collection", *command],
            cwd=tmp_path,
            capture_output=True,
            text=True,
            check=False,
            env=env,
            timeout=300,
        )
        assert done.returncode == 0, done.stdout + done.stderr
    installed = root / "ansible_collections" / "tomazb" / "acm_switchover"
    assert (installed / "MANIFEST.json").is_file() and not (installed / "galaxy.yml").exists()

    env["ANSIBLE_COLLECTIONS_PATH"] = f"{root}:{os.path.expanduser('~/.ansible/collections')}"
    play = _barrier_play(tmp_path, flow.checkpoint, True, mode="execute")
    for role, hub in play[0]["vars"]["acm_switchover_hubs"].items():
        hub["kubeconfig"] = str(tmp_path / f"{role}.kubeconfig")
    run = _run_play(tmp_path, play, env)

    assert run.returncode == 0, run.stdout + run.stderr
    identity = json.loads(flow.checkpoint.read_text(encoding="utf-8"))["operation_identity"]
    assert identity["collection_version"] == version
    assert identity["secondary_cluster_uid"] == BOUND["secondary"]
