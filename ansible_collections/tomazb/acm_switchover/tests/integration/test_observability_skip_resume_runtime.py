"""#635: skip_observability_checks on a resume past a completed preflight, through the shipped playbooks.

Both hubs are recording fake Kubernetes APIs and the checkpoint records a completed preflight.
A resume that drops the flag the run started with is refused after the Argo CD re-pause and
before any phase, outside the phase rescue: no hub write, no Argo CD resume, no checkpoint
rewind. A kept flag, an added flag and a checkpoint written before the raw detection was
recorded all resume.

Direct role entries (round 2) refuse before their phase block, after the checkpoint enter and the
Argo CD re-pause recovery (finalization: after its identity proof too), so a refusal records no fail
transition and no re-pause obligation, and a pending re-pause runs first. Only the playbook's own
play is exempt from the rule; a fact an earlier play left is not.
"""

from __future__ import annotations

import json
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

import pytest
import yaml

from ansible_collections.tomazb.acm_switchover.tests.conftest import (
    _ansible_env,
    _merge_test_vars,
    _seed_fixture_defaults,
)
from ansible_collections.tomazb.acm_switchover.tests.integration.argocd_fake_api import (
    FakeArgoCDHub,
    application,
    write_kubeconfig,
)

REFUSED = "Resume refused: this run started with acm_switchover_features.skip_observability_checks: true"
ADDED = "skip_observability_checks was added on this resume"
LEGACY = "This checkpoint predates the raw Observability detection record"
WRITE_METHODS = {"POST", "PATCH", "PUT", "DELETE"}
RUN_ID = "first-attempt-run"


def _checkpoint(*, restore_only: bool = False, observability: dict | None = None) -> dict:
    identity = {
        "primary_context": "" if restore_only else "primary-hub",
        "secondary_context": "secondary-hub",
        "primary_cluster_uid": "" if restore_only else "LIVE-PRIMARY",
        "secondary_cluster_uid": "LIVE-SECONDARY",
        "method": "full" if restore_only else "passive",
        "activation_method": "patch",
        "restore_only": restore_only,
        "old_hub_action": "none" if restore_only else "secondary",
        "collection_version": "",
    }
    return {
        "schema_version": "2.0",
        "phase": "preflight",
        "phase_status": "pass",
        "completed_phases": ["preflight"],
        "operational_data": {
            "expected_managed_cluster_names": [],
            "expected_managed_cluster_count": 0,
            "argocd_run_id": RUN_ID,
            **(observability or {}),
        },
        "operation_identity": identity,
        "errors": [],
        "report_refs": [],
        "created_at": "2026-12-01T00:00:00+00:00",
        "updated_at": "2026-12-01T00:00:00+00:00",
    }


def _recorded(primary: tuple, secondary: tuple) -> dict:
    """Preflight facts: (raw detection, effective value) per hub."""
    return {
        "primary_observability_detected": primary[0],
        "primary_has_observability": primary[1],
        "secondary_observability_detected": secondary[0],
        "secondary_has_observability": secondary[1],
    }


def _mch(version: str) -> dict:
    return {"resources": [{"metadata": {"name": "multiclusterhub"}, "status": {"currentVersion": version}}]}


def _variables(flag: bool) -> dict:
    return {
        "acm_switchover_features": {
            "skip_observability_checks": flag,
            "argocd": {"manage": True, "resume_on_failure": True},
        },
        "acm_primary_mch_info": _mch("2.14.0"),
        "acm_secondary_mch_info": _mch("2.14.0"),
    }


def _writes(run) -> list:
    return [r for r in run.primary_requests + run.secondary_requests if r["method"] in WRITE_METHODS]


def _output(run) -> str:
    return run.completed.stdout + run.completed.stderr


@pytest.mark.parametrize("restore_only", [False, True], ids=["switchover", "restore-only"])
def test_a_dropped_flag_is_refused_before_any_phase_and_outside_the_rescue(run_distinct_hub_playbook, restore_only):
    """Applications a first attempt paused stay paused: the rescue that would resume them never runs."""
    recorded = _recorded((False, False), (True, False)) if restore_only else _recorded((True, False), (True, False))
    run = run_distinct_hub_playbook(
        restore_only=restore_only,
        checkpoint_record=_checkpoint(restore_only=restore_only, observability=recorded),
        primary_applications=[application("argocd", "primary-owned", automated=False, run_id=RUN_ID)],
        secondary_applications=[application("argocd", "secondary-owned", automated=False, run_id=RUN_ID)],
        variables=_variables(False),
    )
    output = _output(run)

    assert run.completed.returncode != 0
    assert REFUSED in output
    assert ("secondary hub," if restore_only else "primary and secondary hubs,") in " ".join(output.split())
    assert "Restore operational facts from checkpoint when preflight is skipped" not in output
    assert run.primary_patches == [] and run.secondary_patches == [], output
    assert _writes(run) == []
    assert run.checkpoint_after == run.checkpoint_before


def test_a_kept_flag_resumes_into_primary_prep(run_distinct_hub_playbook):
    run = run_distinct_hub_playbook(
        checkpoint_record=_checkpoint(observability=_recorded((True, False), (True, False))),
        variables=_variables(True),
    )
    output = _output(run)

    assert REFUSED not in output
    assert ADDED not in output
    assert "Rehydrate primary Observability fact from checkpoint on direct role entry" in output
    # The playbook applied the rule itself; its phase block tells the role so (round 2), and the
    # role's own refusal, which runs at a direct entry, is skipped.
    assert re.search(
        r"TASK \[[^\]]*: Refuse dropping skip_observability_checks before the primary_prep phase\] \*+\nskipping",
        output,
    ), output


def test_an_added_flag_resumes_and_primary_prep_says_what_it_skips(run_distinct_hub_playbook):
    run = run_distinct_hub_playbook(
        checkpoint_record=_checkpoint(observability=_recorded((True, True), (True, True))),
        variables=_variables(True),
    )
    output = " ".join(_output(run).split())

    assert REFUSED not in output
    assert (
        f"{ADDED} (preflight recorded Observability on the primary hub without it): "
        "primary_prep skips the Thanos compactor scale-down."
    ) in output


def test_a_checkpoint_without_raw_detection_resumes_and_says_so(run_distinct_hub_playbook):
    legacy = {"primary_has_observability": False, "secondary_has_observability": False}
    run = run_distinct_hub_playbook(
        checkpoint_record=_checkpoint(observability=legacy),
        variables=_variables(False),
    )
    output = " ".join(_output(run).split())

    assert REFUSED not in output
    assert output.count(LEGACY) == 1
    assert "Rehydrate primary Observability fact from checkpoint on direct role entry" in output


# --- direct role entries (#635 round 2) -------------------------------------------------------

REPO_ROOT = Path(__file__).resolve().parents[5]
COLLECTION = REPO_ROOT / "ansible_collections" / "tomazb" / "acm_switchover"
SETTINGS = COLLECTION / "tests" / "integration" / "fixtures" / "switchover" / "passive_activation_success.yml"
INVENTORY = COLLECTION / "examples" / "inventory.yml"
SWITCHOVER = COLLECTION / "playbooks" / "switchover.yml"
COMPLETED_BEFORE = {
    "primary_prep": ["preflight"],
    "activation": ["preflight", "primary_prep"],
    "post_activation": ["preflight", "primary_prep", "activation"],
    "finalization": ["preflight", "primary_prep", "activation", "post_activation"],
}
# What the phase's own checkpoint enter writes on an executing resume, before any refusal can
# read the facts that enter publishes: the entered phase, the update time and, as the first
# executing phase of this process, operational_data.resume_summary. Nothing else may change.
ENTER_WRITES = {"phase", "updated_at", "operational_data"}
VECTORS = REPO_ROOT / "tests" / "fixtures" / "r4_04_migration_evidence_vectors.json"


def _vector(case_id: str, *path: str) -> dict:
    cases = json.loads(VECTORS.read_text(encoding="utf-8"))["cases"]
    value = next(case for case in cases if case["id"] == case_id)
    for key in path:
        value = value[key]
    return value


# The migration journal a run carries on entering the phase, as test_journal_rescue_runtime uses
# them. The failure rescue records an Argo CD re-pause obligation only under a journal, so these
# entries would get one if the refusal ran inside the phase rescue. primary_prep's rescue records
# no such obligation, so its entry is journal-free.
JOURNAL_AT = {
    "activation": lambda: _vector("transition-pre-to-completed", "input", "previous"),
    "post_activation": lambda: _vector("journal-completed-passive-patch-legacy", "input", "candidate"),
}


@dataclass
class DirectRun:
    completed: subprocess.CompletedProcess[str]
    before: dict
    after: dict
    primary_requests: list
    secondary_requests: list
    primary_patches: list
    secondary_patches: list


def _resumed_at(role: str, **operational_data) -> dict:
    """A run that started with the flag while Observability was detected, resumed at role."""
    record = _checkpoint(observability=_recorded((True, False), (True, False)))
    record["completed_phases"] = list(COMPLETED_BEFORE[role])
    record["phase"] = COMPLETED_BEFORE[role][-1]
    record["operational_data"]["argocd_discovery_namespaces"] = {"primary": ["argocd"], "secondary": ["argocd"]}
    record["operational_data"].update(operational_data)
    return record


def _enter(role: str) -> dict:
    return {
        "hosts": "localhost",
        "gather_facts": False,
        "tasks": [
            {
                "name": f"Enter {role} directly",
                "ansible.builtin.include_role": {"name": f"tomazb.acm_switchover.{role}"},
            }
        ],
    }


def _earlier_preflight_play() -> dict:
    """The host facts an earlier play's preflight leaves (its "Record raw Observability detection")."""
    return {
        "hosts": "localhost",
        "gather_facts": False,
        "tasks": [
            {
                "name": "Record raw Observability detection as an earlier play's preflight does",
                "ansible.builtin.set_fact": {
                    "_acm_primary_observability_detected": True,
                    "_acm_secondary_observability_detected": True,
                },
            }
        ],
    }


def _run_plays(tmp_path, plays, *, record, flag=False, primary_applications=(), secondary_applications=()):
    primary = FakeArgoCDHub(cluster_uid="LIVE-PRIMARY", applications=list(primary_applications))
    secondary = FakeArgoCDHub(cluster_uid="LIVE-SECONDARY", applications=list(secondary_applications))
    try:
        primary_kubeconfig = tmp_path / "primary.kubeconfig"
        secondary_kubeconfig = tmp_path / "secondary.kubeconfig"
        write_kubeconfig(primary_kubeconfig, context="primary-hub", server=primary.url, token="fixture-token")
        write_kubeconfig(secondary_kubeconfig, context="secondary-hub", server=secondary.url, token="fixture-token")
        checkpoint_path = tmp_path / "checkpoint.json"
        settings = yaml.safe_load(SETTINGS.read_text(encoding="utf-8"))
        _merge_test_vars(
            settings,
            {
                "acm_switchover_hubs": {
                    "primary": {"context": "primary-hub", "kubeconfig": str(primary_kubeconfig)},
                    "secondary": {"context": "secondary-hub", "kubeconfig": str(secondary_kubeconfig)},
                },
                "acm_switchover_execution": {
                    "mode": "execute",
                    "report_dir": str(tmp_path / "artifacts"),
                    "checkpoint": {"enabled": True, "backend": "file", "path": str(checkpoint_path)},
                },
                "acm_switchover_collection_version": "",
                # Extra vars outrank set_fact, so the run_id the checkpoint records is supplied too.
                "acm_switchover_argocd": {"mode": "pause", "namespace": "argocd", "run_id": RUN_ID},
                **_variables(flag),
            },
        )
        _seed_fixture_defaults(settings)
        primary.multiclusterhubs = settings["acm_primary_mch_info"]["resources"]
        secondary.multiclusterhubs = settings["acm_secondary_mch_info"]["resources"]
        checkpoint_path.write_text(json.dumps(record, indent=2), encoding="utf-8")
        before = json.loads(checkpoint_path.read_text(encoding="utf-8"))
        vars_file = tmp_path / "vars.yml"
        vars_file.write_text(yaml.safe_dump(settings, sort_keys=False), encoding="utf-8")
        playbook = tmp_path / "plays.yml"
        playbook.write_text(yaml.safe_dump(plays, sort_keys=False), encoding="utf-8")
        completed = subprocess.run(
            ["ansible-playbook", str(playbook), "-i", str(INVENTORY), "-e", f"@{vars_file}"],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=False,
            env=_ansible_env(REPO_ROOT, tmp_path),
            timeout=300,
        )
        return DirectRun(
            completed=completed,
            before=before,
            after=json.loads(checkpoint_path.read_text(encoding="utf-8")),
            primary_requests=list(primary.requests),
            secondary_requests=list(secondary.requests),
            primary_patches=list(primary.patches),
            secondary_patches=list(secondary.patches),
        )
    finally:
        primary.close()
        secondary.close()


def _changed_keys(before: dict, after: dict) -> set:
    return {key for key in set(before) | set(after) if before.get(key) != after.get(key)}


def _assert_only_the_enter_wrote(run: DirectRun, role: str, *, cleared: tuple = ()) -> None:
    """The checkpoint differs from the one the run started with only by the enter's writes (and
    by the operational_data keys a re-pause recovery cleared)."""
    assert _changed_keys(run.before, run.after) <= ENTER_WRITES, (run.before, run.after)
    assert run.after["phase"] == role
    assert run.after["phase_status"] == "pass"
    assert run.after["completed_phases"] == run.before["completed_phases"]
    assert run.after["errors"] == run.before["errors"] == []
    after = dict(run.after["operational_data"])
    assert after.pop("resume_summary") == {"resume_start_phase": role}
    before = {key: value for key, value in run.before["operational_data"].items() if key not in cleared}
    assert after == before


@pytest.mark.parametrize("role", ["primary_prep", "activation", "post_activation"])
def test_a_refused_direct_entry_records_no_failure_and_no_repause_marker(tmp_path, role):
    """The refusal runs outside the phase rescue, so Argo CD management with resume_on_failure on
    leaves no fail transition and no re-pause obligation for a resume that never ran."""
    journal = {"migration_backups": JOURNAL_AT[role]()} if role in JOURNAL_AT else {}
    run = _run_plays(tmp_path, [_enter(role)], record=_resumed_at(role, **journal))
    output = _output(run)

    assert run.completed.returncode != 0, output
    assert REFUSED in output
    # The fail transition: primary_prep's rescue task, and the task in activation's and
    # post_activation's "Mark checkpoint failure" block (a block name is never printed).
    assert not re.search(
        r"TASK \[[^\]]*: (Mark checkpoint failure|Record the failed phase and any Argo CD re-pause obligation)\]",
        output,
    ), output
    assert "argocd_repause_required" not in run.after["operational_data"]
    _assert_only_the_enter_wrote(run, role)
    assert _writes(run) == []


@pytest.mark.parametrize("role", ["activation", "post_activation", "finalization"])
def test_a_direct_entry_re_pauses_argo_cd_before_it_refuses(tmp_path, role):
    """A pending re-pause runs first (finalization: after its identity proof), as in the playbooks
    and Python: a refusal ahead of the recovery would leave Argo CD unpaused and the marker set."""
    marker = {"failed_phase": role, "recorded_at": "2026-12-01T00:00:00+00:00"}
    # A failure rescue records the marker only under a migration journal, so the activation and
    # post_activation entries carry the journal of their phase.
    journal = {"migration_backups": JOURNAL_AT[role]()} if role in JOURNAL_AT else {}
    run = _run_plays(
        tmp_path,
        [_enter(role)],
        record=_resumed_at(role, argocd_repause_required=marker, **journal),
        primary_applications=[application("argocd", "primary-owned", automated=True)],
        secondary_applications=[application("argocd", "secondary-owned", automated=True)],
    )
    output = _output(run)

    assert run.completed.returncode != 0, output
    assert REFUSED in output
    assert [patch["name"] for patch in run.primary_patches] == ["primary-owned"], output
    assert [patch["name"] for patch in run.secondary_patches] == ["secondary-owned"], output
    assert [r["method"] for r in _writes(run)] == ["PATCH", "PATCH"]
    assert "argocd_repause_required" not in run.after["operational_data"]
    _assert_only_the_enter_wrote(run, role, cleared=("argocd_repause_required",))


@pytest.mark.parametrize("entry", ["direct", "playbook"])
def test_a_raw_detection_fact_left_by_an_earlier_play_does_not_exempt_a_resume(tmp_path, entry):
    """Host facts outlive their play: an earlier play's preflight decided nothing for this resume."""
    if entry == "direct":
        plays = [_earlier_preflight_play(), _enter("post_activation")]
        record = _resumed_at("post_activation", migration_backups=JOURNAL_AT["post_activation"]())
    else:
        plays = [_earlier_preflight_play(), {"import_playbook": str(SWITCHOVER)}]
        record = _checkpoint(observability=_recorded((True, False), (True, False)))
    run = _run_plays(tmp_path, plays, record=record)
    output = _output(run)

    assert run.completed.returncode != 0, output
    assert REFUSED in output
    assert "argocd_repause_required" not in run.after["operational_data"]
    assert run.after["phase_status"] == "pass"
    assert run.after["errors"] == []
    assert _writes(run) == []
