"""#635: skip_observability_checks on a resume past a completed preflight, through the shipped playbooks.

Both hubs are recording fake Kubernetes APIs and the checkpoint records a completed preflight.
A resume that drops the flag the run started with is refused after the Argo CD re-pause and
before any phase, outside the phase rescue: no hub write, no Argo CD resume, no checkpoint
rewind. A kept flag, an added flag and a checkpoint written before the raw detection was
recorded all resume.
"""

from __future__ import annotations

import pytest

from ansible_collections.tomazb.acm_switchover.tests.integration.argocd_fake_api import application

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
