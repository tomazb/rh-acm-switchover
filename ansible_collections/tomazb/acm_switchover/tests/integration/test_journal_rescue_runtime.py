"""Shipped-playbook runtime tests for the Argo CD failure rescue under a migration journal.

PR C decisions amendment section 2.2 against fake hubs: the activation failure below is
the fake API's missing Restore API, which fails the activation phase after its entry.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from ansible_collections.tomazb.acm_switchover.tests.conftest import COLLECTION_VERSION
from ansible_collections.tomazb.acm_switchover.tests.integration.argocd_fake_api import FakeArgoCDHub, application
from ansible_collections.tomazb.acm_switchover.tests.integration.test_argocd_scoped_discovery_runtime import (
    _RESUME_OPERATION,
    _run_playbook,
    _write_hub_inputs,
)

RUN_ID = "journal-rescue-run"
_VECTORS = Path(__file__).resolve().parents[5] / "tests" / "fixtures" / "r4_04_migration_evidence_vectors.json"
RESTORE_API_PREFIX = "/apis/cluster.open-cluster-management.io/v1beta1/namespaces/open-cluster-management-backup"
WRITE_METHODS = {"POST", "PATCH", "PUT", "DELETE"}


def _journal() -> dict:
    cases = json.loads(_VECTORS.read_text(encoding="utf-8"))["cases"]
    return next(case["input"] for case in cases if case["id"] == "transition-pre-to-completed")["previous"]


def _checkpoint(**operational_data) -> dict:
    data = {
        "argocd_run_id": RUN_ID,
        "argocd_discovery_namespaces": {"primary": ["argocd"], "secondary": ["argocd"]},
        "expected_managed_cluster_names": [],
        "expected_managed_cluster_count": 0,
        "primary_has_observability": False,
        "secondary_has_observability": False,
    }
    data.update(operational_data)
    return {
        "schema_version": "2.0",
        "phase": "primary_prep",
        "phase_status": "pass",
        "completed_phases": ["preflight", "primary_prep"],
        "operational_data": data,
        "operation_identity": {
            "primary_context": "primary-hub",
            "secondary_context": "secondary-hub",
            "primary_cluster_uid": "LIVE-PRIMARY",
            "secondary_cluster_uid": "LIVE-SECONDARY",
            "method": "passive",
            "activation_method": "patch",
            "restore_only": False,
            "old_hub_action": "secondary",
            "collection_version": COLLECTION_VERSION,
        },
        "errors": [],
        "report_refs": [],
        "created_at": "2026-10-01T00:00:00+00:00",
        "updated_at": "2026-10-01T00:00:00+00:00",
    }


def _variables(*, manage=True, resume_on_failure=True) -> dict:
    return {
        "acm_switchover_features": {"argocd": {"manage": manage, "resume_on_failure": resume_on_failure}},
        # Extra vars outrank set_fact, so the run_id the checkpoint records is supplied too.
        "acm_switchover_argocd": {"mode": "pause", "namespace": "argocd", "run_id": RUN_ID},
    }


def _paused(name):
    return application("argocd", name, automated=False, run_id=RUN_ID)


def _running(name):
    return application("argocd", name, automated=True)


def _marker(phase="activation"):
    return {"failed_phase": phase, "recorded_at": "2026-10-01T00:00:00+00:00"}


def _output(run) -> str:
    return run.completed.stdout + run.completed.stderr


def _writes(requests):
    return [request for request in requests if request["method"] in WRITE_METHODS]


def _first_index(requests, predicate):
    return next(index for index, request in enumerate(requests) if predicate(request))


def _restore_read(request):
    """A read of the activation phase: its MultiClusterHub or Restore discovery and reads."""
    return request["path"].startswith(
        ("/apis/cluster.open-cluster-management.io", "/apis/operator.open-cluster-management.io")
    )


def test_an_activation_failure_under_a_journal_records_the_marker_then_resumes(run_distinct_hub_playbook):
    journal = _journal()
    run = run_distinct_hub_playbook(
        primary_applications=[_paused("primary-owned")],
        secondary_applications=[_paused("secondary-owned")],
        checkpoint_record=_checkpoint(migration_backups=journal),
        variables=_variables(),
    )
    output = _output(run)

    assert run.completed.returncode != 0, output
    data = run.checkpoint["operational_data"]
    assert data["argocd_repause_required"]["failed_phase"] == "activation"
    assert data["migration_backups"] == journal
    # The retry stays at the failed phase: no rewind to primary_prep, no checkpoint reset.
    assert run.checkpoint["completed_phases"] == ["preflight", "primary_prep"]
    assert run.checkpoint["errors"][-1]["phase"] == "activation"
    # Both hubs resumed, and the original failure is reported together with the outcome.
    assert [patch["name"] for patch in run.secondary_patches] == ["secondary-owned"]
    assert [patch["name"] for patch in run.primary_patches] == ["primary-owned"]
    assert "Argo CD resume-on-failure resumed the paused Applications" in output
    assert "re-pauses them before activation continues" in output
    # Nothing on the journal path is attempted and hidden: no checkpoint reset is even tried.
    assert re.search(
        r"TASK \[Reset primary prep checkpoint after Argo CD resume on failure\] \*+\nskipping", output
    ), output
    assert "ignored=0" in output


def test_a_retry_repauses_both_hubs_before_any_phase_work_and_clears_the_marker(run_distinct_hub_playbook):
    journal = _journal()
    run = run_distinct_hub_playbook(
        primary_applications=[_running("primary-owned")],
        secondary_applications=[_running("secondary-owned")],
        checkpoint_record=_checkpoint(migration_backups=journal, argocd_repause_required=_marker()),
        # Regardless of argocd.manage now; resume_on_failure off, so the retry's own
        # failure leaves the re-paused Applications paused and records no new marker.
        variables=_variables(manage=False, resume_on_failure=False),
    )
    output = _output(run)

    assert run.completed.returncode != 0, output
    assert "argocd_repause_required" not in run.checkpoint["operational_data"]
    assert run.checkpoint["operational_data"]["migration_backups"] == journal
    for hub, requests, patches in (
        ("primary", run.primary_requests, run.primary_patches),
        ("secondary", run.secondary_requests, run.secondary_patches),
    ):
        assert [patch["name"] for patch in patches] == [f"{hub}-owned"]
        annotations = patches[0]["body"]["metadata"]["annotations"]
        assert annotations["acm-switchover.argoproj.io/paused-by"] == RUN_ID
        # The rest of primary preparation (the BackupSchedule pause) is never replayed.
        assert not [request for request in requests if "backupschedules" in request["path"]]
    # The re-pause precedes the activation phase's first read.
    requests = run.secondary_requests
    assert _first_index(requests, lambda r: r["method"] == "PATCH") < _first_index(requests, _restore_read)


def test_a_failed_repause_keeps_the_marker_and_runs_no_phase_work(run_distinct_hub_playbook):
    checkpoint = _checkpoint(migration_backups=_journal(), argocd_repause_required=_marker("post_activation"))
    run = run_distinct_hub_playbook(
        primary_applications=[_running("primary-owned")],
        secondary_applications=[_running("secondary-owned")],
        checkpoint_record=checkpoint,
        variables=_variables(),
        secondary_patch_failure_status=500,
    )
    output = _output(run)

    assert run.completed.returncode != 0, output
    assert "Argo CD re-pause before post_activation failed" in output
    assert "the retry stays at post_activation and re-pauses again" in output
    assert run.checkpoint["operational_data"]["argocd_repause_required"] == _marker("post_activation")
    assert run.checkpoint["completed_phases"] == ["preflight", "primary_prep"]
    # No phase work and no resume of what the failed re-pause left.
    assert not [request for request in run.secondary_requests if _restore_read(request)]
    assert "Resume Argo CD under the migration journal after failure" not in output


def test_a_repause_blocked_on_the_secondary_hub_patches_neither_hub(run_distinct_hub_playbook):
    """#638: the re-pause checks both hubs before its first patch, as primary preparation does."""
    root = application("argocd", "root", automated=True, acm_touching=False, children=("secondary-owned",))
    run = run_distinct_hub_playbook(
        primary_applications=[_running("primary-owned")],
        secondary_applications=[_running("secondary-owned"), root],
        checkpoint_record=_checkpoint(migration_backups=_journal(), argocd_repause_required=_marker()),
        variables=_variables(),
    )
    output = _output(run)

    assert run.completed.returncode != 0, output
    assert "Argo CD re-pause before activation failed" in output
    assert "parent-application-managed" in output
    assert run.primary_patches == [] and run.secondary_patches == []
    assert run.checkpoint["operational_data"]["argocd_repause_required"] == _marker()


def test_a_repause_finds_a_parent_in_a_namespace_that_was_not_saved(run_distinct_hub_playbook):
    """#638: the parent came after the first pause, in a namespace that is not in the checkpoint."""
    child = _running("fleet")
    child["metadata"]["annotations"]["argocd.argoproj.io/tracking-id"] = "fleet:argoproj.io/Application:argocd/fleet"
    # An Application of the saved namespace has the parent's name and lists the child, but it does not manage it.
    child["status"]["resources"].append(
        {"group": "argoproj.io", "kind": "Application", "namespace": "argocd", "name": "fleet"}
    )
    parent = application("new-team", "fleet", automated=True, acm_touching=False)
    variables = _variables()
    del variables["acm_switchover_argocd"]["namespace"]
    run = run_distinct_hub_playbook(
        primary_applications=[_running("primary-owned")],
        secondary_applications=[child, parent],
        checkpoint_record=_checkpoint(migration_backups=_journal(), argocd_repause_required=_marker()),
        variables=variables,
    )
    output = _output(run)

    assert run.completed.returncode != 0, output
    assert "Argo CD re-pause before activation failed" in output
    assert "auto-syncing Application new-team/fleet (named by the child's" in output
    assert run.primary_patches == [] and run.secondary_patches == []
    assert run.checkpoint["operational_data"]["argocd_repause_required"] == _marker()


@pytest.mark.parametrize("repause_fails", [False, True], ids=["later-phase-failed", "repause-failed"])
def test_a_resume_restores_what_a_repause_paused_in_a_namespace_that_was_not_saved(
    tmp_path, run_distinct_hub_playbook, repause_fails
):
    """#638: the re-pause reads the whole hub but does not update the saved namespaces, so resume reads it too."""
    phase = "activation" if repause_fails else "post_activation"
    checkpoint = _checkpoint(migration_backups=_journal(), argocd_repause_required=_marker(phase))
    if not repause_fails:
        checkpoint["phase"] = "activation"
        checkpoint["completed_phases"].append("activation")
    variables = _variables(resume_on_failure=False)
    del variables["acm_switchover_argocd"]["namespace"]
    foreign = application("new-team", "foreign", automated=False, run_id="another-run")
    run = run_distinct_hub_playbook(
        primary_applications=[_running("owned"), application("new-team", "late", automated=True), foreign],
        secondary_applications=[_running("secondary-owned")],
        checkpoint_record=checkpoint,
        variables=variables,
        secondary_patch_failure_status=500 if repause_fails else None,
    )
    output = _output(run)
    assert run.completed.returncode != 0, output
    assert ("Argo CD re-pause before activation failed" in output) is repause_fails
    paused = [("argocd", "owned"), ("new-team", "late")]
    assert sorted((patch["namespace"], patch["name"]) for patch in run.primary_patches) == paused
    data = run.checkpoint["operational_data"]
    assert ("argocd_repause_required" in data) is repause_fails
    assert data["argocd_discovery_namespaces"]["primary"] == ["argocd"]

    primary = FakeArgoCDHub(
        cluster_uid="LIVE-PRIMARY",
        applications=[application(*identity, automated=False, run_id=RUN_ID) for identity in paused] + [foreign],
    )
    secondary = FakeArgoCDHub(cluster_uid="LIVE-SECONDARY", applications=[])
    try:
        resumed = _run_playbook(
            tmp_path,
            "ansible_collections/tomazb/acm_switchover/playbooks/argocd_resume.yml",
            {
                "acm_switchover_hubs": _write_hub_inputs(tmp_path, primary, secondary),
                "acm_switchover_operation": _RESUME_OPERATION,
                "acm_switchover_execution": {
                    "mode": "execute",
                    "checkpoint": {"enabled": True, "backend": "file", "path": run.checkpoint_path},
                },
            },
        )
        output = resumed.stdout + resumed.stderr
        assert resumed.returncode == 0, output
        assert sorted((patch["namespace"], patch["name"]) for patch in primary.patches) == paused
        assert all("automated" in primary.get_application(*identity)["spec"]["syncPolicy"] for identity in paused)
        assert "Argo CD standalone resume summary: restored=2 primary=2 secondary=0" in output
        assert "Skipped new-team/foreign" in output
    finally:
        primary.close()
        secondary.close()


@pytest.mark.parametrize("native_check", [False, True])
def test_a_preview_reports_the_repause_and_writes_nothing(run_distinct_hub_playbook, native_check):
    checkpoint = _checkpoint(migration_backups=_journal(), argocd_repause_required=_marker())
    variables = _variables()
    # A dry run proves identity through the non-live override the checkpoint was bound to.
    variables["acm_switchover_test_overrides"] = {
        "non_live_hub_identities": {
            "primary": {"cluster_uid": "LIVE-PRIMARY"},
            "secondary": {"cluster_uid": "LIVE-SECONDARY"},
        }
    }
    run = run_distinct_hub_playbook(
        primary_applications=[_running("primary-owned")],
        secondary_applications=[_running("secondary-owned")],
        checkpoint_record=checkpoint,
        variables=variables,
        mode="execute" if native_check else "dry_run",
        native_check=native_check,
    )
    output = _output(run)

    assert "Would re-pause Argo CD auto-sync on the primary, secondary hub(s) before activation" in output
    assert run.checkpoint_after == run.checkpoint_before
    assert _writes(run.primary_requests) == [] and _writes(run.secondary_requests) == []


def test_without_a_durable_marker_no_application_is_resumed(run_distinct_hub_playbook):
    run = run_distinct_hub_playbook(
        primary_applications=[_paused("primary-owned")],
        secondary_applications=[_paused("secondary-owned")],
        checkpoint_record=_checkpoint(migration_backups=_journal()),
        variables=_variables(),
        checkpoint_dir_read_only=True,
    )
    output = _output(run)

    assert run.completed.returncode != 0, output
    assert "Argo CD resume-on-failure refused" in output
    assert "No Application was resumed" in output
    assert run.checkpoint_after == run.checkpoint_before
    assert run.primary_patches == [] and run.secondary_patches == []


def test_an_invalid_journal_still_takes_the_journal_rescue(run_distinct_hub_playbook):
    invalid = {"schema_version": 9}
    run = run_distinct_hub_playbook(
        primary_applications=[_paused("primary-owned")],
        secondary_applications=[_paused("secondary-owned")],
        checkpoint_record=_checkpoint(migration_backups=invalid),
        variables=_variables(),
    )

    assert run.completed.returncode != 0
    assert run.checkpoint["operational_data"]["argocd_repause_required"]["failed_phase"] == "activation"
    assert run.checkpoint["operational_data"]["migration_backups"] == invalid
    assert run.checkpoint["completed_phases"] == ["preflight", "primary_prep"]


def test_a_restore_only_identity_failure_never_resumes_applications(run_distinct_hub_playbook):
    """Review finding 2: the secondary context now resolves to another cluster. With a journal
    and a recorded marker, the identity refusal must not reach the resume-enabled rescue."""
    checkpoint = _checkpoint(migration_backups=_journal(), argocd_repause_required=_marker())
    checkpoint["operation_identity"].update(
        primary_context="",
        primary_cluster_uid="",
        secondary_cluster_uid="RECORDED-SECONDARY",
        method="full",
        restore_only=True,
        old_hub_action="none",
    )
    checkpoint["completed_phases"] = ["preflight"]
    run = run_distinct_hub_playbook(
        restore_only=True,
        secondary_applications=[_paused("secondary-owned")],
        checkpoint_record=checkpoint,
        variables=_variables(),
    )
    output = _output(run)

    assert run.completed.returncode != 0
    assert "Checkpoint operation identity does not match the current execution" in output
    assert run.secondary_patches == [] and _writes(run.secondary_requests) == []
    assert run.checkpoint_after == run.checkpoint_before


def test_a_visible_marker_whose_write_was_not_acknowledged_resumes_nothing(run_distinct_hub_playbook):
    """Review finding 1: the fail transition's replace lands, its directory fsync fails. The
    marker is visible on a reread but not proven durable, so no Application is resumed."""
    run = run_distinct_hub_playbook(
        primary_applications=[_paused("primary-owned")],
        secondary_applications=[_paused("secondary-owned")],
        checkpoint_record=_checkpoint(migration_backups=_journal()),
        variables=_variables(),
        fail_directory_fsync_after_marker=True,
    )
    output = _output(run)

    assert run.completed.returncode != 0
    assert "directory durability could not be acknowledged" in output
    # The marker is visible, yet the play rescue resumes nothing.
    assert run.checkpoint["operational_data"]["argocd_repause_required"]["failed_phase"] == "activation"
    assert run.primary_patches == [] and run.secondary_patches == []
    assert "Argo CD resume-on-failure refused" in output


def test_a_journal_free_restore_only_identity_failure_never_resumes_applications(run_distinct_hub_playbook):
    """Review finding 2 without a journal: only the playbook structure keeps the journal-free
    resume (and its ignore_errors) away from a hub whose identity failed."""
    checkpoint = _checkpoint()
    checkpoint["operation_identity"].update(
        primary_context="",
        primary_cluster_uid="",
        secondary_cluster_uid="RECORDED-SECONDARY",
        method="full",
        restore_only=True,
        old_hub_action="none",
    )
    checkpoint["completed_phases"] = ["preflight"]
    run = run_distinct_hub_playbook(
        restore_only=True,
        secondary_applications=[_paused("secondary-owned")],
        checkpoint_record=checkpoint,
        variables=_variables(),
    )
    output = _output(run)

    assert run.completed.returncode != 0
    assert "Checkpoint operation identity does not match the current execution" in output
    assert run.secondary_patches == [] and _writes(run.secondary_requests) == []


def test_a_finalization_cleanup_failure_under_a_journal_records_the_marker(run_distinct_hub_playbook):
    """R4-04 Task 10: the journaled Restore cleanup's own refusal takes the same journal rescue."""
    cases = json.loads(_VECTORS.read_text(encoding="utf-8"))["cases"]
    journal = next(case for case in cases if case["id"] == "journal-cleanup-recovery-required")["input"]["candidate"]
    checkpoint = _checkpoint(migration_backups=journal)
    checkpoint.update(
        phase="post_activation", completed_phases=["preflight", "primary_prep", "activation", "post_activation"]
    )

    run = run_distinct_hub_playbook(
        primary_applications=[_paused("primary-owned")],
        secondary_applications=[_paused("secondary-owned")],
        checkpoint_record=checkpoint,
        variables=_variables(),
    )
    output = _output(run)

    assert run.completed.returncode != 0, output
    assert "cleanup_recovery_required" in output
    data = run.checkpoint["operational_data"]
    assert data["argocd_repause_required"]["failed_phase"] == "finalization"
    assert data["migration_backups"] == journal
    assert run.checkpoint["errors"][-1]["phase"] == "finalization"
    assert [patch["name"] for patch in run.primary_patches] == ["primary-owned"]


# -- Compositions: a rescue run, then its retry against the same checkpoint (D-42) ----------------


def _vector_journal(case_id):
    cases = json.loads(_VECTORS.read_text(encoding="utf-8"))["cases"]
    return next(case for case in cases if case["id"] == case_id)["input"]["candidate"]


def _restore_only_checkpoint(**operational_data):
    checkpoint = _checkpoint(**operational_data)
    checkpoint["operation_identity"].update(
        primary_context="",
        primary_cluster_uid="",
        method="full",
        restore_only=True,
        old_hub_action="none",
    )
    checkpoint.update(phase="preflight", completed_phases=["preflight"])
    return checkpoint


def test_a_restore_only_rescue_then_its_retry_repauses_the_secondary_hub_first(run_distinct_hub_playbook):
    journal = _journal()
    rescued = run_distinct_hub_playbook(
        restore_only=True,
        secondary_applications=[_paused("secondary-owned")],
        checkpoint_record=_restore_only_checkpoint(migration_backups=journal),
        variables=_variables(),
    )
    output = _output(rescued)

    assert rescued.completed.returncode != 0, output
    assert rescued.checkpoint["operational_data"]["argocd_repause_required"]["failed_phase"] == "activation"
    assert rescued.checkpoint["completed_phases"] == ["preflight"]
    assert [patch["name"] for patch in rescued.secondary_patches] == ["secondary-owned"]

    # The retry against the same checkpoint: the resumed Application is running again.
    retry = run_distinct_hub_playbook(
        restore_only=True,
        secondary_applications=[_running("secondary-owned")],
        checkpoint_record=None,
        variables=_variables(manage=False, resume_on_failure=False),
    )
    output = _output(retry)

    assert retry.completed.returncode != 0, output
    assert "argocd_repause_required" not in retry.checkpoint["operational_data"]
    assert retry.checkpoint["operational_data"]["migration_backups"] == journal
    assert [patch["name"] for patch in retry.secondary_patches] == ["secondary-owned"]
    assert retry.secondary_patches[0]["body"]["metadata"]["annotations"]["acm-switchover.argoproj.io/paused-by"] == (
        RUN_ID
    )
    assert retry.primary_requests == []
    requests = retry.secondary_requests
    assert _first_index(requests, lambda r: r["method"] == "PATCH") < _first_index(requests, _restore_read)


def test_a_post_activation_rescue_then_its_retry_repauses_before_post_activation(run_distinct_hub_playbook):
    journal = _vector_journal("journal-completed-passive-patch-legacy")
    checkpoint = _checkpoint(migration_backups=journal)
    checkpoint.update(phase="activation", completed_phases=["preflight", "primary_prep", "activation"])
    rescued = run_distinct_hub_playbook(
        primary_applications=[_paused("primary-owned")],
        secondary_applications=[_paused("secondary-owned")],
        checkpoint_record=checkpoint,
        variables=_variables(),
    )
    output = _output(rescued)

    assert rescued.completed.returncode != 0, output
    data = rescued.checkpoint["operational_data"]
    assert data["argocd_repause_required"]["failed_phase"] == "post_activation"
    assert data["migration_backups"] == journal
    assert rescued.checkpoint["completed_phases"] == ["preflight", "primary_prep", "activation"]
    assert rescued.checkpoint["errors"][-1]["phase"] == "post_activation"
    assert [patch["name"] for patch in rescued.primary_patches] == ["primary-owned"]
    assert [patch["name"] for patch in rescued.secondary_patches] == ["secondary-owned"]

    retry = run_distinct_hub_playbook(
        primary_applications=[_running("primary-owned")],
        secondary_applications=[_running("secondary-owned")],
        checkpoint_record=None,
        variables=_variables(manage=False, resume_on_failure=False),
    )
    output = _output(retry)

    assert retry.completed.returncode != 0, output
    assert "argocd_repause_required" not in retry.checkpoint["operational_data"]
    assert retry.checkpoint["operational_data"]["migration_backups"] == journal
    assert retry.checkpoint["completed_phases"] == ["preflight", "primary_prep", "activation"]
    for patches, name in ((retry.primary_patches, "primary-owned"), (retry.secondary_patches, "secondary-owned")):
        assert [patch["name"] for patch in patches] == [name]
    # The re-pause precedes the post-activation phase's first hub read.
    requests = retry.secondary_requests
    assert _first_index(requests, lambda r: r["method"] == "PATCH") < _first_index(requests, _restore_read)


def test_a_partial_resume_keeps_the_marker_and_its_retry_repauses(run_distinct_hub_playbook):
    journal = _journal()
    rescued = run_distinct_hub_playbook(
        primary_applications=[_paused("primary-owned")],
        secondary_applications=[_paused("secondary-owned")],
        checkpoint_record=_checkpoint(migration_backups=journal),
        variables=_variables(),
        primary_patch_failure_status=500,
    )
    output = _output(rescued)

    # The secondary hub resumed, the primary did not: visible, with the obligation kept.
    assert rescued.completed.returncode != 0, output
    assert [patch["name"] for patch in rescued.secondary_patches] == ["secondary-owned"]
    assert rescued.primary_patches == []
    assert "Argo CD resume-on-failure failed" in output
    data = rescued.checkpoint["operational_data"]
    assert data["argocd_repause_required"]["failed_phase"] == "activation"
    assert data["migration_backups"] == journal
    assert rescued.checkpoint["completed_phases"] == ["preflight", "primary_prep"]
    assert "ignored=0" in output

    # The retry finds one hub running and one still paused; it re-pauses before phase work.
    retry = run_distinct_hub_playbook(
        primary_applications=[_paused("primary-owned")],
        secondary_applications=[_running("secondary-owned")],
        checkpoint_record=None,
        variables=_variables(manage=False, resume_on_failure=False),
    )
    output = _output(retry)

    assert retry.completed.returncode != 0, output
    assert "argocd_repause_required" not in retry.checkpoint["operational_data"]
    assert retry.checkpoint["operational_data"]["migration_backups"] == journal
    assert [patch["name"] for patch in retry.secondary_patches] == ["secondary-owned"]
    requests = retry.secondary_requests
    assert _first_index(requests, lambda r: r["method"] == "PATCH") < _first_index(requests, _restore_read)


def test_a_finalization_retry_repauses_then_refuses_an_incomplete_journal(run_distinct_hub_playbook):
    """D-41 composed, as the Python CLI: re-pause first, then refuse the journal lacking post-activation."""
    journal = _vector_journal("journal-completed-passive-patch-legacy")
    checkpoint = _checkpoint(migration_backups=journal, argocd_repause_required=_marker("finalization"))
    checkpoint.update(
        phase="post_activation", completed_phases=["preflight", "primary_prep", "activation", "post_activation"]
    )
    run = run_distinct_hub_playbook(
        primary_applications=[_running("primary-owned")],
        secondary_applications=[_running("secondary-owned")],
        checkpoint_record=checkpoint,
        variables=_variables(manage=False, resume_on_failure=False),
    )
    output = _output(run)

    assert run.completed.returncode != 0, output
    assert "post_activation_not_completed" in output
    # The marker clear after a successful re-pause precedes the completed-marker refusal.
    assert output.index("Clear the Argo CD re-pause marker after the re-pause") < output.index(
        "Require the evidence a completed post_activation marker claims"
    )
    for patches, name in ((run.primary_patches, "primary-owned"), (run.secondary_patches, "secondary-owned")):
        assert [patch["name"] for patch in patches] == [name]
        assert patches[0]["body"]["metadata"]["annotations"]["acm-switchover.argoproj.io/paused-by"] == RUN_ID
    assert "argocd_repause_required" not in run.checkpoint["operational_data"]
    assert run.checkpoint["operational_data"]["migration_backups"] == journal
    # No Restore mutation and no phase read after the refusal.
    assert not [
        request for request in _writes(run.secondary_requests) if request["path"].startswith(RESTORE_API_PREFIX)
    ]
    assert not [request for request in run.secondary_requests if _restore_read(request)]


@pytest.mark.parametrize("recorded_run_id", [False, True], ids=["no-run-id", "recorded-run-id"])
def test_a_restore_only_resume_past_preflight_refuses_a_changed_lane_before_any_pause(
    run_distinct_hub_playbook, recorded_run_id
):
    """#422 (amendment 2026-12-01 section 4.2 rule 2): under a recorded journal the ordinary restore-only
    pause never runs. A run resumed at activation with no re-pause marker sends no Application PATCH
    and writes no pause record before activation refuses a journal frozen on ACM 2.14 on a destination
    since upgraded to 2.15. The Python CLI does not pause there either (lib/operation_runners.py)."""
    journal = _vector_journal("journal-pre-mutation-full-restore-legacy")
    checkpoint = _restore_only_checkpoint(migration_backups=journal)
    checkpoint.update(phase="activation", phase_status="fail")
    if not recorded_run_id:
        del checkpoint["operational_data"]["argocd_run_id"]
    variables = _variables(resume_on_failure=False)
    if not recorded_run_id:
        del variables["acm_switchover_argocd"]["run_id"]
    variables["acm_secondary_mch_info"] = {
        "resources": [{"metadata": {"name": "multiclusterhub"}, "status": {"currentVersion": "2.15.1"}}]
    }
    run = run_distinct_hub_playbook(
        restore_only=True,
        secondary_applications=[_running("secondary-owned")],
        checkpoint_record=checkpoint,
        variables=variables,
    )
    output = _output(run)

    assert run.completed.returncode != 0, output
    assert "(controller_lane_changed)" in output
    assert run.secondary_patches == [] and _writes(run.secondary_requests) == []
    for task in (
        "Pause Argo CD auto-sync on secondary hub before restore",
        "Persist Argo CD pause run_id in checkpoint for standalone resume",
    ):
        assert re.search(rf"TASK \[{re.escape(task)}\] \*+\nskipping", output), task
    stored = run.checkpoint["operational_data"]
    assert stored["migration_backups"] == journal
    assert ("argocd_run_id" in stored) is recorded_run_id


@pytest.mark.parametrize("resume_on_failure", [True, False], ids=["resume-on-failure", "no-resume-on-failure"])
def test_a_finalization_retry_repauses_then_refuses_a_changed_controller_lane(
    run_distinct_hub_playbook, resume_on_failure
):
    """#422 (amendment 2026-12-01 section 4.2 rule 2), as the Python CLI: re-pause first, then refuse a
    journal frozen on ACM 2.14 on a destination since upgraded to 2.15, though its cleanup is terminal.

    Both resume-on-failure settings, as they are today (an open owner ruling, not decided): on, the
    refusal takes the journal rescue, which resumes Argo CD again and records a new marker; off, the
    marker stays cleared and Argo CD stays paused."""
    journal = _vector_journal("journal-cleanup-completed")
    checkpoint = _checkpoint(migration_backups=journal, argocd_repause_required=_marker("finalization"))
    checkpoint.update(
        phase="post_activation", completed_phases=["preflight", "primary_prep", "activation", "post_activation"]
    )
    # argocd.manage stays on in both cases: only resume_on_failure differs (manage off alone would
    # disable both the re-pause and the rescue).
    variables = _variables(manage=True, resume_on_failure=resume_on_failure)
    variables["acm_secondary_mch_info"] = {
        "resources": [{"metadata": {"name": "multiclusterhub"}, "status": {"currentVersion": "2.15.1"}}]
    }
    run = run_distinct_hub_playbook(
        primary_applications=[_running("primary-owned")],
        secondary_applications=[_running("secondary-owned")],
        checkpoint_record=checkpoint,
        variables=variables,
    )
    output = _output(run)

    assert run.completed.returncode != 0, output
    assert "(controller_lane_changed)" in output
    assert output.index("Clear the Argo CD re-pause marker after the re-pause") < output.index(
        "(controller_lane_changed)"
    )
    stored = run.checkpoint["operational_data"]
    assert stored["migration_backups"] == journal
    if resume_on_failure:
        # Pause, refusal, resume: the rescue resumes each hub's Application again, and a new
        # marker for the failed finalization is recorded for the next retry.
        for patches, name in ((run.primary_patches, "primary-owned"), (run.secondary_patches, "secondary-owned")):
            assert [patch["name"] for patch in patches] == [name, name]
            assert [_automated(patch["body"]) for patch in patches] == [False, True]
        assert len(_writes(run.primary_requests)) == len(_writes(run.secondary_requests)) == 2
        assert "Argo CD resume-on-failure resumed the paused Applications" in output
        assert stored["argocd_repause_required"]["failed_phase"] == "finalization"
        assert stored["argocd_repause_required"] != _marker("finalization")
    else:
        # Pause, refusal, marker cleared, left paused: the re-pause patches are the only writes.
        for patches, name in ((run.primary_patches, "primary-owned"), (run.secondary_patches, "secondary-owned")):
            assert [patch["name"] for patch in patches] == [name]
            assert [_automated(patch["body"]) for patch in patches] == [False]
        assert len(_writes(run.primary_requests)) == len(_writes(run.secondary_requests)) == 1
        assert "argocd_repause_required" not in stored


def _automated(body) -> bool:
    """Whether an Application patch body leaves auto-sync on (a resume) or removes it (a pause).

    As the product's own predicate (plugins/module_utils/argocd.py): an `automated` key that is
    present and not null is auto-sync on, `automated: {}` included."""
    policy = (body.get("spec") or {}).get("syncPolicy") or {}
    return "automated" in policy and policy["automated"] is not None


# -- #422 round 2: the ordinary restore-only pause runs exactly when no journal is recorded -------

_PAUSE_TASK = "Pause Argo CD auto-sync on secondary hub before restore"
_PERSIST_TASK = "Persist Argo CD pause run_id in checkpoint for standalone resume"
_EARLY_ACTIVATION_CHECK = (
    "tomazb.acm_switchover.activation : Require a recorded migration journal to belong to this run before any "
    "activation write"
)
_RESTORE_API = "/apis/cluster.open-cluster-management.io/v1beta1"


def _restore_only_vars(*, resume_on_failure=False, minor="2.14.3", run_id=True):
    variables = _variables(resume_on_failure=resume_on_failure)
    if not run_id:
        del variables["acm_switchover_argocd"]["run_id"]
    variables["acm_secondary_mch_info"] = {
        "resources": [{"metadata": {"name": "multiclusterhub"}, "status": {"currentVersion": minor}}]
    }
    return variables


def _index(requests, predicate):
    return next((index for index, request in enumerate(requests) if predicate(request)), None)


def _paused_before_activation(run) -> bool:
    """The ordinary pause ran before activation: its task precedes the activation role's first task,
    and its PATCH precedes activation's request to the Restore API (the run's last, since preflight's
    Restore reads come earlier and these runs fail in activation's Restore discovery or later)."""
    output, requests = _output(run), run.secondary_requests
    pause = _index(requests, lambda request: request["method"] == "PATCH")
    restore_api = [index for index, request in enumerate(requests) if request["path"].startswith(_RESTORE_API)]
    pause_task = output.find(f"TASK [{_PAUSE_TASK}]")
    activation_task = output.find("TASK [tomazb.acm_switchover.activation : ")
    return (
        pause is not None
        and bool(restore_api)
        and pause < restore_api[-1]
        and not _skipped(output, _PAUSE_TASK)
        and -1 < pause_task < activation_task
    )


def _skipped(output, task) -> bool:
    return re.search(rf"TASK \[{re.escape(task)}\] \*+\nskipping", output) is not None


@pytest.mark.parametrize("state", ["first-run", "failed-preflight", "stopped-before-activation"])
def test_a_journal_free_restore_only_run_pauses_before_activation(run_distinct_hub_playbook, state):
    """#422 round 2: without a journal the ordinary pause runs on every run, as at the base. A first
    run, a run whose preflight failed, and a run stopped after preflight before activation entry each
    pause the running Application before activation's first Restore request, and record the pause."""
    checkpoint = None if state == "first-run" else _restore_only_checkpoint()
    if state == "failed-preflight":
        checkpoint.update(phase_status="fail", completed_phases=[])
    denied_get_paths: tuple[str, ...] = ()
    if state != "stopped-before-activation":
        # Activation's strict target read refuses before writing the journal. Restore-only
        # preflight never reads this target, so the deny leaves the earlier pause in place.
        denied_get_paths = (f"{RESTORE_API_PREFIX}/restores/restore-acm-full",)
    run = run_distinct_hub_playbook(
        restore_only=True,
        secondary_applications=[_running("secondary-owned")],
        secondary_denied_get_paths=denied_get_paths,
        checkpoint_record=checkpoint,
        variables=_restore_only_vars(),
    )
    output = _output(run)

    assert [_automated(patch["body"]) for patch in run.secondary_patches] == [False], output
    assert _paused_before_activation(run), run.secondary_requests
    assert run.checkpoint["operational_data"]["argocd_run_id"] == RUN_ID
    assert "migration_backups" not in run.checkpoint["operational_data"]


def test_a_journal_free_restore_only_retry_after_a_rescue_pauses_again(run_distinct_hub_playbook):
    """#422 round 2: run 1 pauses, fails in activation before any journal exists, and its rescue
    resumes Argo CD (resume_on_failure on), leaving no journal and no re-pause marker. The retry
    against the same checkpoint, stored at activation, pauses again before activation's first Restore
    request. The Python CLI reaches this by rewinding a journal-free rescue to preflight."""
    variables = _restore_only_vars(resume_on_failure=True)
    first = run_distinct_hub_playbook(
        restore_only=True,
        secondary_applications=[_running("secondary-owned")],
        checkpoint_record=_restore_only_checkpoint(),
        variables=variables,
    )
    assert first.completed.returncode != 0, _output(first)
    assert (first.checkpoint["phase"], first.checkpoint["phase_status"]) == ("activation", "fail")
    assert "migration_backups" not in first.checkpoint["operational_data"]
    assert "argocd_repause_required" not in first.checkpoint["operational_data"]
    assert [_automated(patch["body"]) for patch in first.secondary_patches] == [False, True]

    retry = run_distinct_hub_playbook(
        restore_only=True,
        secondary_applications=[_running("secondary-owned")],
        checkpoint_record=None,
        variables=variables,
    )
    output = _output(retry)

    assert retry.completed.returncode != 0, output
    assert [_automated(patch["body"]) for patch in retry.secondary_patches] == [False, True], output
    assert _paused_before_activation(retry), retry.secondary_requests


def test_a_journal_free_checkpoint_past_activation_still_pauses_as_at_the_base(run_distinct_hub_playbook):
    """#422 round 2, noticed and not changed: a checkpoint without a journal whose activation completed
    (a state a release through 1.7.10 can leave) still takes the ordinary pause, as at the base, before
    post-activation refuses it with journal_required. The Python CLI does not pause there (its handler
    runs at preflight only); behaviour without a journal stays as it was (PR C section 2.2 rule 1)."""
    checkpoint = _restore_only_checkpoint()
    checkpoint.update(phase="post_activation", phase_status="fail", completed_phases=["preflight", "activation"])
    run = run_distinct_hub_playbook(
        restore_only=True,
        secondary_applications=[_running("secondary-owned")],
        checkpoint_record=checkpoint,
        variables=_restore_only_vars(),
    )
    output = _output(run)

    assert run.completed.returncode != 0, output
    assert "journal_required" in output
    assert [_automated(patch["body"]) for patch in run.secondary_patches] == [False], output


# The run's own bookkeeping an executing refusal writes: the phase entry (resume summary, phase) and
# the failure record. Neither is the pause's record, which would set argocd_run_id or the namespaces.
_ENTRY_AND_FAILURE_KEYS = {"errors", "updated_at", "phase", "phase_status"}
_ENTRY_AND_FAILURE_DATA = {"resume_summary", "auto_import_strategy_changed"}


@pytest.mark.parametrize("mode", ["execute", "check"])
@pytest.mark.parametrize(
    "shape", ["reset-from-post-activation", "retained-preflight-phase"], ids=["reset-from", "retained-preflight"]
)
def test_a_journaled_restore_only_run_pauses_nothing_before_the_lane_refusal(run_distinct_hub_playbook, shape, mode):
    """#422 round 2: under a recorded journal the ordinary pause and its record never run, whatever
    phase the checkpoint stores. With checkpoint.reset_from the identity barrier's preflight enter
    rewrites the stored phase to preflight; a checkpoint can also keep phase preflight beside an
    activation journal. Either way no Application PATCH and no pause record precede the refusal of a
    journal frozen on ACM 2.14 on a destination since upgraded to 2.15. In check mode the checkpoint
    stays byte-identical; an executing run writes only its phase entry and the refusal's failure
    record (open owner ruling 1)."""
    if shape == "reset-from-post-activation":
        journal = _vector_journal("journal-completed-full-restore-legacy")
        checkpoint = _restore_only_checkpoint(migration_backups=journal)
        checkpoint.update(phase="post_activation", phase_status="fail", completed_phases=["preflight", "activation"])
        variables = _restore_only_vars(minor="2.15.1")
        variables["acm_switchover_execution"] = {"checkpoint": {"reset_from": "post_activation"}}
    else:
        journal = _vector_journal("journal-pre-mutation-full-restore-legacy")
        checkpoint = _restore_only_checkpoint(migration_backups=journal)
        variables = _restore_only_vars(minor="2.15.1")
    run = run_distinct_hub_playbook(
        restore_only=True,
        secondary_applications=[_running("secondary-owned")],
        checkpoint_record=checkpoint,
        variables=variables,
        native_check=mode == "check",
    )
    output = _output(run)

    assert run.completed.returncode != 0, output
    assert "(controller_lane_changed)" in output
    assert run.secondary_patches == [] and _writes(run.secondary_requests) == []
    assert _skipped(output, _PAUSE_TASK) and _skipped(output, _PERSIST_TASK), output
    if mode == "check":
        assert run.checkpoint_after == run.checkpoint_before
        return
    before = json.loads(run.checkpoint_before)
    after = run.checkpoint
    changed = {key for key in set(before) | set(after) if before.get(key) != after.get(key)}
    data_before, data_after = before["operational_data"], after["operational_data"]
    changed_data = {key for key in set(data_before) | set(data_after) if data_before.get(key) != data_after.get(key)}
    assert changed - {"operational_data"} <= _ENTRY_AND_FAILURE_KEYS, changed
    assert changed_data <= _ENTRY_AND_FAILURE_DATA, changed_data
    assert data_after["migration_backups"] == journal


def test_open_ruling_a_journaled_retry_that_turns_argocd_management_on_pauses_nothing(run_distinct_hub_playbook):
    """Pins a decision put to the owner (#422 round 2, open owner ruling 3), not a settled rule.

    Run 1 ran with argocd.manage off, froze the journal and failed in activation: no re-pause marker
    and no Argo CD run_id. This retry turns argocd.manage on, over a journal on the destination's own
    lane. Today it pauses nothing: no Application PATCH, the journal check passes, and activation goes
    on to its Restore work with auto-sync as it is. The Python CLI does not pause there either. A retry
    after the Applications were resumed by hand (the standalone resume) reaches the same checkpoint
    state from the retry's point of view, so this one case covers both."""
    journal = _vector_journal("journal-pre-mutation-full-restore-legacy")
    checkpoint = _restore_only_checkpoint(migration_backups=journal)
    checkpoint.update(phase="activation", phase_status="fail")
    del checkpoint["operational_data"]["argocd_run_id"]
    run = run_distinct_hub_playbook(
        restore_only=True,
        secondary_applications=[_running("secondary-owned")],
        checkpoint_record=checkpoint,
        variables=_restore_only_vars(run_id=False),
    )
    output = _output(run)

    assert run.secondary_patches == [] and _writes(run.secondary_requests) == []
    assert _skipped(output, _PAUSE_TASK) and _skipped(output, _PERSIST_TASK), output
    assert re.search(rf"TASK \[{re.escape(_EARLY_ACTIVATION_CHECK)}\] \*+\nok:", output), output
    assert "controller_lane_changed" not in output
    assert _index(run.secondary_requests, lambda request: request["path"].startswith(_RESTORE_API)) is not None
    assert "argocd_run_id" not in run.checkpoint["operational_data"]


def test_repause_rejects_conflicting_explicit_run_id_without_clearing_marker(run_distinct_hub_playbook):
    variables = _variables(manage=False, resume_on_failure=False)
    variables["acm_switchover_argocd"]["run_id"] = "conflicting-run-id"
    run = run_distinct_hub_playbook(
        primary_applications=[_paused("primary-owned")],
        secondary_applications=[_paused("secondary-owned")],
        checkpoint_record=_checkpoint(migration_backups=_journal(), argocd_repause_required=_marker()),
        variables=variables,
    )
    output = _output(run)

    assert run.completed.returncode != 0
    assert "conflicting-run-id" in output
    assert RUN_ID in output
    assert run.checkpoint["operational_data"]["argocd_repause_required"] == _marker()
    assert _writes(run.primary_requests) == []
    assert _writes(run.secondary_requests) == []


@pytest.mark.parametrize("restore_only", [False, True], ids=["switchover", "restore-only"])
def test_the_rescue_identity_proof_passes_over_a_journal_without_a_preflight_marker(
    run_distinct_hub_playbook, restore_only
):
    """#681 round 9: --start-at-task is the one way past a playbook's preflight barrier, which
    refuses this record itself. The hubs match, so the rescue's proof must not be refused for a
    preflight nobody asks to run again; the journal rules then govern the resume as always."""
    journal = _journal()
    checkpoint = (_restore_only_checkpoint if restore_only else _checkpoint)(migration_backups=journal)
    checkpoint.update(phase="activation", phase_status="fail", completed_phases=[])
    run = run_distinct_hub_playbook(
        restore_only=restore_only,
        primary_applications=[] if restore_only else [_paused("primary-owned")],
        secondary_applications=[_paused("secondary-owned")],
        checkpoint_record=checkpoint,
        variables=_variables(),
        internal_vars={"acm_switchover_backup_completed_assessed": False},
        cli_args=("--start-at-task", "Run activation"),
    )
    output = _output(run)

    assert run.completed.returncode != 0, output
    assert "Refusing to run phase 'preflight' again" not in output
    assert "The failure rescue then proved the hub identity again and was refused" not in output
    data = run.checkpoint["operational_data"]
    assert data["argocd_repause_required"]["failed_phase"] == "activation"
    assert data["migration_backups"] == journal
    assert [patch["name"] for patch in run.secondary_patches] == ["secondary-owned"]
    assert [patch["name"] for patch in run.primary_patches] == ([] if restore_only else ["primary-owned"])


# #517 case 3: the replay's hubs, phase, proof and run ID binding are internal control
# state. Supplied as extra vars, each is refused before the replay or any phase work.
@pytest.mark.parametrize(
    "restore_only, mode, reserved",
    [
        (False, "execute", {"_argocd_repause_hubs": ["secondary"]}),
        (False, "execute", {"_acm_repause_marker_durable": True}),
        (False, "execute", {"acm_switchover_argocd_mock_apps": []}),
        (False, "dry_run", {"_argocd_repause_phase": ""}),
        (
            True,
            "execute",
            {"_argocd_repause_cleared": {"argocd_run_id_binding": {"run_id": "forged-run", "scope": "forged"}}},
        ),
    ],
    ids=["skip-a-hub", "durable-marker", "mock-applications", "preview-no-phase", "restore-only-binding"],
)
def test_a_retry_refuses_a_reserved_extra_var_before_the_replay_and_any_phase_work(
    run_distinct_hub_playbook, restore_only, mode, reserved
):
    marker = _marker()
    checkpoint = (
        _restore_only_checkpoint(migration_backups=_journal(), argocd_repause_required=marker)
        if restore_only
        else _checkpoint(migration_backups=_journal(), argocd_repause_required=marker)
    )
    run = run_distinct_hub_playbook(
        restore_only=restore_only,
        mode=mode,
        primary_applications=[] if restore_only else [_running("primary-owned")],
        secondary_applications=[_running("secondary-owned")],
        checkpoint_record=checkpoint,
        variables={**_variables(manage=False, resume_on_failure=False), **reserved},
    )
    output = _output(run)

    assert run.completed.returncode != 0, output
    assert "ACM517_RESERVED_EXTRA_VARS" in output
    for name in reserved:
        assert name in output, name
    # No replay began, no preview claimed one, and nothing was written anywhere.
    assert "Begin the proof of this Argo CD re-pause" not in output
    assert "[DRY-RUN] Would re-pause" not in output
    assert _writes(run.primary_requests) == []
    assert _writes(run.secondary_requests) == []
    assert not [request for request in run.secondary_requests if _restore_read(request)]
    assert run.checkpoint_after == run.checkpoint_before
    assert run.checkpoint["operational_data"]["argocd_repause_required"] == marker


def test_a_retry_through_templated_hub_inputs_attests_each_hub_and_clears_the_marker(
    run_distinct_hub_playbook, tmp_path
):
    """The attested target is the configured hub as templated, never the raw template text."""
    variables = _variables(manage=False, resume_on_failure=False)
    internal_vars = {
        "acm517_hub_dir": str(tmp_path),
        "acm_switchover_hubs": {
            hub: {"kubeconfig": f"{{{{ acm517_hub_dir }}}}/{hub}.kubeconfig", "context": f"{{{{ '{hub}' }}}}-hub"}
            for hub in ("primary", "secondary")
        },
    }
    run = run_distinct_hub_playbook(
        primary_applications=[_running("primary-owned")],
        secondary_applications=[_running("secondary-owned")],
        checkpoint_record=_checkpoint(migration_backups=_journal(), argocd_repause_required=_marker()),
        variables=variables,
        internal_vars=internal_vars,
    )
    output = _output(run)

    assert run.completed.returncode != 0, output
    assert "argocd_repause_required" not in run.checkpoint["operational_data"], output
    for patches, hub in ((run.primary_patches, "primary"), (run.secondary_patches, "secondary")):
        assert [patch["name"] for patch in patches] == [f"{hub}-owned"]
        assert patches[0]["body"]["metadata"]["annotations"]["acm-switchover.argoproj.io/paused-by"] == RUN_ID
    requests = run.secondary_requests
    assert _first_index(requests, lambda r: r["method"] == "PATCH") < _first_index(requests, _restore_read)
