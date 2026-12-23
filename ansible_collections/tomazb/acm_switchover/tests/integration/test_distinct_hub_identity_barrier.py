"""Adversarial shipped-playbook tests for the trusted hub identity barrier."""

from __future__ import annotations

import json

import pytest

from ansible_collections.tomazb.acm_switchover.tests.conftest import COLLECTION_VERSION
from ansible_collections.tomazb.acm_switchover.tests.integration.argocd_fake_api import (
    application,
)

IDENTITY_PATH = "/api/v1/namespaces/kube-system"
WRITE_METHODS = {"POST", "PATCH", "PUT", "DELETE"}
EQUAL_UID_REFUSAL = (
    "Primary and secondary hubs resolve to the same physical Kubernetes cluster. "
    "Refusing the normal two-hub switchover."
)
ROLE_REFUSAL = (
    "Unable to verify the {role} hub physical identity from the live kube-system Namespace UID. "
    "Refusing the normal two-hub switchover."
)
SAME_CONTEXT_REFUSAL = "Primary and secondary Kubernetes context names must differ for a normal two-hub switchover."
CHECKPOINT_MISMATCH = "Checkpoint operation identity does not match the current execution."
LEAK_SENTINELS = (
    "ssa01-secret-kubeconfig-KP71",
    "ssa01-secret-token-TK72",
    "ssa01-secret-api-body-BD73",
    "ssa01-secret-raw-exception-EX74",
    "ssa01-secret-uid-UID75",
    "ssa01-secret-context-CTX76",
    "ssa01-secret-credential-CR77",
)


_FORGED_PREFLIGHT_VERDICT = {"passed": True, "critical_failures": 0, "warning_failures": 0}


def _spoofed_identities(primary_uid: str, secondary_uid: str) -> dict:
    return {
        "primary": {"context": "spoof-primary", "cluster_uid": primary_uid},
        "secondary": {"context": "spoof-secondary", "cluster_uid": secondary_uid},
    }


def _internal_identity_variables(primary_uid: str, secondary_uid: str) -> dict:
    """Usable-looking identity through the collection's reserved internal names (#517).

    Extra vars outrank every source a role writes, so these are refused before any
    hub read or checkpoint write; see test_internal_identity_values_from_extra_vars_are_refused.
    """
    identities = _spoofed_identities(primary_uid, secondary_uid)
    operational_facts = {
        "expected_managed_cluster_names": [],
        "expected_managed_cluster_count": 0,
        "primary_has_observability": False,
        "secondary_has_observability": False,
    }
    return {
        "_acm_primary_identity_namespace": {
            "resources": [{"metadata": {"uid": primary_uid}}],
        },
        "_acm_secondary_identity_namespace": {
            "resources": [{"metadata": {"uid": secondary_uid}}],
        },
        "_acm_switchover_verified_hub_identities": identities,
        "_checkpoint_enter": {
            "failed": False,
            "skipped_phase": True,
            "facts": operational_facts,
            "hub_identities": identities,
        },
        "_acm_identity_barrier_result": {
            "failed": False,
            "passed": True,
            "hub_identities": identities,
        },
        "acm_switchover_primary_prep_result": {"status": "pass"},
        "_acm_input_validation": dict(_FORGED_PREFLIGHT_VERDICT, failed=False, results=[]),
    }


def _malicious_identity_variables(primary_uid: str, secondary_uid: str) -> dict:
    """Supply usable-looking identity through every caller-addressable name the collection accepts."""
    identities = _spoofed_identities(primary_uid, secondary_uid)
    return {
        "acm_switchover_hub_identities": identities,
        "acm_switchover_distinct_hubs_verified": True,
        "hub_identities": identities,
        "trusted_uids": identities,
        "trusted_local_hub_identities": identities,
        "sanitized_local_hubs": {
            "primary": {"context": "spoof-primary"},
            "secondary": {"context": "spoof-secondary"},
        },
        "expected_operation_identity": {
            "primary_cluster_uid": primary_uid,
            "secondary_cluster_uid": secondary_uid,
        },
        "acm_switchover_preflight_result": {"status": "pass"},
        "acm_switchover_report": {"identity": identities, "status": "pass"},
        "acm_switchover_hubs": {
            "primary": {"cluster_uid": primary_uid},
            "secondary": {"cluster_uid": secondary_uid},
        },
        "acm_switchover_test_overrides": {
            "non_live_hub_identities": identities,
        },
    }


def _identity_gets(requests: list[dict]) -> list[dict]:
    return [request for request in requests if request == {"method": "GET", "path": IDENTITY_PATH}]


def _write_requests(run) -> list[dict]:
    return [request for request in run.primary_requests + run.secondary_requests if request["method"] in WRITE_METHODS]


def _visible_output(run) -> str:
    return run.completed.stdout + run.completed.stderr + json.dumps(run.report, sort_keys=True)


def _schema_2_checkpoint(
    *,
    primary_uid: str,
    secondary_uid: str,
    completed_phases: list[str] | None = None,
    operational_data: dict | None = None,
) -> dict:
    return {
        "schema_version": "2.0",
        "phase": "preflight",
        "phase_status": "pass" if completed_phases else "enter",
        "completed_phases": list(completed_phases or []),
        "operational_data": dict(operational_data or {}),
        "operation_identity": {
            "primary_context": "primary-hub",
            "secondary_context": "secondary-hub",
            "primary_cluster_uid": primary_uid,
            "secondary_cluster_uid": secondary_uid,
            "method": "passive",
            "activation_method": "patch",
            "restore_only": False,
            "old_hub_action": "secondary",
            "collection_version": COLLECTION_VERSION,
        },
        "errors": [],
        "report_refs": [],
        "created_at": "2026-08-20T00:00:00+00:00",
        "updated_at": "2026-08-20T00:00:00+00:00",
    }


def test_same_live_cluster_rejects_spoofed_distinct_extra_vars(
    run_distinct_hub_playbook,
):
    run = run_distinct_hub_playbook(
        primary_uid="LIVE-SAME",
        secondary_uid="LIVE-SAME",
        variables=_malicious_identity_variables("FAKE-A", "FAKE-B"),
    )
    output = _visible_output(run)

    assert run.completed.returncode != 0
    assert EQUAL_UID_REFUSAL in output
    assert len(_identity_gets(run.primary_requests)) == 1
    assert len(_identity_gets(run.secondary_requests)) == 1
    assert run.checkpoint_after is None
    assert "Mark checkpoint phase completion" not in output
    assert "Run primary prep" not in output
    assert "Reset primary prep checkpoint after Argo CD resume on failure" not in output
    assert _write_requests(run) == []


def test_missing_execution_mode_is_refused_before_any_identity_read(
    run_distinct_hub_playbook,
):
    # #630: an execution dictionary without mode is no longer read as execute; it is refused
    # before the first read, so the malicious identity overrides are never consulted either.
    run = run_distinct_hub_playbook(
        primary_uid="LIVE-SAME",
        secondary_uid="LIVE-SAME",
        omit_execution_mode=True,
        checkpoint_enabled=False,
        variables=_malicious_identity_variables("OVERRIDE-A", "OVERRIDE-B"),
    )
    output = _visible_output(run)

    assert run.completed.returncode != 0
    assert "acm_switchover_execution is missing mode." in output
    assert EQUAL_UID_REFUSAL not in output
    assert _identity_gets(run.primary_requests) == []
    assert _identity_gets(run.secondary_requests) == []
    assert run.checkpoint_after is None
    assert _write_requests(run) == []


def test_same_context_refusal_report_artifact_omits_sensitive_inputs(
    run_distinct_hub_playbook,
):
    context_with_sentinels = "|".join(LEAK_SENTINELS)
    run = run_distinct_hub_playbook(
        primary_context=context_with_sentinels,
        secondary_context=context_with_sentinels,
        primary_kubeconfig_name="ssa01-secret-kubeconfig-KP71-primary",
        secondary_kubeconfig_name="ssa01-secret-kubeconfig-KP71-secondary",
        primary_uid="ssa01-secret-uid-UID75",
        secondary_uid="ssa01-secret-uid-UID75",
    )
    serialized = json.dumps(run.preflight_report, sort_keys=True)

    assert run.completed.returncode != 0
    assert run.preflight_report["status"] == "fail"
    assert SAME_CONTEXT_REFUSAL in serialized
    leaked = [sentinel for sentinel in LEAK_SENTINELS if sentinel in serialized]
    assert leaked == []
    assert run.primary_requests == []
    assert run.secondary_requests == []
    assert _write_requests(run) == []


@pytest.mark.parametrize(
    ("failed_role", "primary_gets", "secondary_gets"),
    [("primary", 1, 0), ("secondary", 1, 1)],
)
def test_unavailable_live_uid_rejects_spoofed_identity(
    run_distinct_hub_playbook,
    failed_role,
    primary_gets,
    secondary_gets,
):
    failure_body = {
        "apiVersion": "v1",
        "kind": "Status",
        "status": "Failure",
        "reason": "InternalError",
        "code": 503,
        "message": " ".join(LEAK_SENTINELS),
        "details": {
            "uid": "ssa01-secret-uid-UID75",
            "exception": "ssa01-secret-raw-exception-EX74",
        },
    }
    run = run_distinct_hub_playbook(
        variables=_malicious_identity_variables("FAKE-A", "FAKE-B"),
        primary_context=("ssa01-secret-context-CTX76" if failed_role == "primary" else "primary-hub"),
        secondary_context=("ssa01-secret-context-CTX76" if failed_role == "secondary" else "secondary-hub"),
        primary_kubeconfig_name=("ssa01-secret-kubeconfig-KP71" if failed_role == "primary" else "primary.kubeconfig"),
        secondary_kubeconfig_name=(
            "ssa01-secret-kubeconfig-KP71" if failed_role == "secondary" else "secondary.kubeconfig"
        ),
        primary_identity_status=(503 if failed_role == "primary" else 200),
        secondary_identity_status=(503 if failed_role == "secondary" else 200),
        primary_identity_body=(failure_body if failed_role == "primary" else None),
        secondary_identity_body=(failure_body if failed_role == "secondary" else None),
    )
    visible = _visible_output(run)

    assert run.completed.returncode != 0
    assert ROLE_REFUSAL.format(role=failed_role) in visible
    assert len(_identity_gets(run.primary_requests)) == primary_gets
    assert len(_identity_gets(run.secondary_requests)) == secondary_gets
    assert _write_requests(run) == []
    for sentinel in LEAK_SENTINELS:
        assert sentinel not in visible


@pytest.mark.parametrize("drift_role", ["primary", "secondary"])
def test_checkpoint_drift_rejects_spoofed_stored_identity(
    run_distinct_hub_playbook,
    drift_role,
):
    stored = {"primary": "STORED-A", "secondary": "STORED-B"}
    live = dict(stored)
    live[drift_role] = f"LIVE-DRIFT-{drift_role.upper()}"
    checkpoint = _schema_2_checkpoint(
        primary_uid=stored["primary"],
        secondary_uid=stored["secondary"],
        completed_phases=["preflight"],
    )
    run = run_distinct_hub_playbook(
        primary_uid=live["primary"],
        secondary_uid=live["secondary"],
        checkpoint_record=checkpoint,
        variables=_malicious_identity_variables(stored["primary"], stored["secondary"]),
    )
    output = _visible_output(run)

    assert run.completed.returncode != 0
    assert CHECKPOINT_MISMATCH in output
    assert len(_identity_gets(run.primary_requests)) == 1
    assert len(_identity_gets(run.secondary_requests)) == 1
    assert run.checkpoint_after == run.checkpoint_before
    assert run.checkpoint == checkpoint
    assert _write_requests(run) == []


def test_pre_barrier_failure_ignores_spoofed_recovery_values(
    run_distinct_hub_playbook,
):
    variables = _malicious_identity_variables("FAKE-A", "FAKE-B")
    variables.update(
        {
            "acm_switchover_features": {
                "argocd": {"manage": True, "resume_on_failure": True},
            },
            "acm_switchover_argocd": {"run_id": "spoofed-recovery-run"},
        }
    )
    run = run_distinct_hub_playbook(
        primary_identity_status=503,
        primary_identity_body={
            "kind": "Status",
            "status": "Failure",
            "reason": "InternalError",
            "code": 503,
            "message": "trusted identity is unavailable",
        },
        variables=variables,
    )
    output = _visible_output(run)

    assert run.completed.returncode != 0
    assert ROLE_REFUSAL.format(role="primary") in output
    assert "Attempt Argo CD resume on secondary hub after failure" not in output
    assert "Attempt Argo CD resume on primary hub after failure" not in output
    assert "Reset primary prep checkpoint after Argo CD resume on failure" not in output
    assert _write_requests(run) == []


def test_post_barrier_failure_retains_recovery(run_distinct_hub_playbook):
    run_id = "controlled-recovery-run"
    # #517: a completed preflight whose checkpoint lacks the operational metadata is real
    # skipped-preflight evidence; extra vars cannot supply the phase-entry result.
    checkpoint = _schema_2_checkpoint(
        primary_uid="LIVE-PRIMARY",
        secondary_uid="LIVE-SECONDARY",
        completed_phases=["preflight"],
    )
    run = run_distinct_hub_playbook(
        primary_applications=[
            application("argocd", "primary-owned", automated=False, run_id=run_id),
        ],
        secondary_applications=[
            application("argocd", "secondary-owned", automated=False, run_id=run_id),
        ],
        checkpoint_record=checkpoint,
        variables={
            "acm_switchover_features": {
                "argocd": {"manage": True, "resume_on_failure": True},
            },
            "acm_switchover_argocd": {
                "mode": "pause",
                "run_id": run_id,
                "namespace": "argocd",
            },
        },
    )
    output = _visible_output(run)

    assert run.completed.returncode != 0
    assert "Skipped preflight checkpoint is missing required operational metadata" in output
    assert "Attempt Argo CD resume on secondary hub after failure" in output
    assert "Attempt Argo CD resume on primary hub after failure" in output
    assert "Reset primary prep checkpoint after Argo CD resume on failure" in output
    # The preflight barrier, then the failure rescue's own identity proof ahead of its writes.
    assert len(_identity_gets(run.primary_requests)) == 2
    assert len(_identity_gets(run.secondary_requests)) == 2
    assert run.primary_patches == [
        {
            "namespace": "argocd",
            "name": "primary-owned",
            "changed": True,
            "body": {
                "apiVersion": "argoproj.io/v1alpha1",
                "kind": "Application",
                "metadata": {
                    "name": "primary-owned",
                    "namespace": "argocd",
                    "resourceVersion": "1",
                    "annotations": {
                        "acm-switchover.argoproj.io/paused-by": None,
                        "acm-switchover.argoproj.io/original-sync-policy": None,
                    },
                },
                "spec": {
                    "syncPolicy": {
                        "automated": {"prune": True, "selfHeal": True},
                    }
                },
            },
        }
    ]
    assert run.secondary_patches == [
        {
            "namespace": "argocd",
            "name": "secondary-owned",
            "changed": True,
            "body": {
                "apiVersion": "argoproj.io/v1alpha1",
                "kind": "Application",
                "metadata": {
                    "name": "secondary-owned",
                    "namespace": "argocd",
                    "resourceVersion": "1",
                    "annotations": {
                        "acm-switchover.argoproj.io/paused-by": None,
                        "acm-switchover.argoproj.io/original-sync-policy": None,
                    },
                },
                "spec": {
                    "syncPolicy": {
                        "automated": {"prune": True, "selfHeal": True},
                    }
                },
            },
        }
    ]
    for requests in (run.primary_requests, run.secondary_requests):
        identity_reads = [
            i for i, request in enumerate(requests) if request == {"method": "GET", "path": IDENTITY_PATH}
        ]
        assert identity_reads[-1] < next(i for i, request in enumerate(requests) if request["method"] == "PATCH")
    assert run.checkpoint["phase"] == "primary_prep"
    assert run.checkpoint["phase_status"] == "reset"
    # The rewind leaves the binding the barrier recorded (#681).
    identity = run.checkpoint["operation_identity"]
    assert (identity["primary_cluster_uid"], identity["secondary_cluster_uid"]) == ("LIVE-PRIMARY", "LIVE-SECONDARY")


@pytest.mark.parametrize(
    ("secondary_uid", "expect_refusal"),
    [("LIVE-SECONDARY", False), ("LIVE-PRIMARY", True)],
)
def test_execute_check_mode_uses_fresh_uids_without_mutation(
    run_distinct_hub_playbook,
    secondary_uid,
    expect_refusal,
):
    # #517: a qualifying run reaches finalization through real checkpoint evidence of the
    # completed phases, never through a phase-entry result supplied as an extra var. The
    # refusal case stays a fresh run, which must create no checkpoint.
    checkpoint = (
        None
        if expect_refusal
        else _schema_2_checkpoint(
            primary_uid="LIVE-PRIMARY",
            secondary_uid="LIVE-SECONDARY",
            completed_phases=["preflight", "primary_prep", "activation", "post_activation"],
            operational_data={
                "expected_managed_cluster_names": [],
                "expected_managed_cluster_count": 0,
                "primary_has_observability": False,
                "secondary_has_observability": False,
            },
        )
    )
    run = run_distinct_hub_playbook(
        primary_uid="LIVE-PRIMARY",
        secondary_uid=secondary_uid,
        native_check=True,
        checkpoint_record=checkpoint,
        variables=_malicious_identity_variables("STALE-A", "STALE-B"),
    )
    output = _visible_output(run)

    # One preflight read per hub; a qualifying run also reaches the independent
    # read-only entry barriers of primary_prep, activation, post_activation (#681) and
    # finalization. The fake hubs serve no BackupSchedules, so that run then fails in
    # finalization and its rescue proves the identity once more. Equality refuses at preflight.
    expected_reads = 1 if expect_refusal else 6
    assert ("BackupSchedule inventory on the secondary hub could not be read" in output) is not expect_refusal
    assert len(_identity_gets(run.primary_requests)) == expected_reads, output
    assert len(_identity_gets(run.secondary_requests)) == expected_reads
    assert (EQUAL_UID_REFUSAL in output) is expect_refusal
    assert ("Validate required checkpoint data when preflight is skipped" in output) is not expect_refusal
    if expect_refusal:
        assert run.completed.returncode != 0
        assert run.checkpoint_after is None
    else:
        assert run.checkpoint_after == run.checkpoint_before
    assert _write_requests(run) == []


def test_checkpoint_disabled_still_rejects_live_uid_equality(
    run_distinct_hub_playbook,
):
    run = run_distinct_hub_playbook(
        primary_uid="LIVE-SAME",
        secondary_uid="LIVE-SAME",
        checkpoint_enabled=False,
        variables=_malicious_identity_variables("FAKE-A", "FAKE-B"),
    )

    assert run.completed.returncode != 0
    assert EQUAL_UID_REFUSAL in _visible_output(run)
    assert len(_identity_gets(run.primary_requests)) == 1
    assert len(_identity_gets(run.secondary_requests)) == 1
    assert run.checkpoint_after is None
    assert _write_requests(run) == []


def test_dry_run_uses_explicit_override_without_api_writes(
    run_distinct_hub_playbook,
):
    # #517: the skipped preflight comes from a real completed-preflight checkpoint record.
    checkpoint = _schema_2_checkpoint(
        primary_uid="OVERRIDE-A",
        secondary_uid="OVERRIDE-B",
        completed_phases=["preflight"],
        operational_data={
            "expected_managed_cluster_names": [],
            "expected_managed_cluster_count": 0,
            "primary_has_observability": False,
            "secondary_has_observability": False,
        },
    )
    run = run_distinct_hub_playbook(
        primary_uid="LIVE-SAME",
        secondary_uid="LIVE-SAME",
        mode="dry_run",
        checkpoint_record=checkpoint,
        variables=_malicious_identity_variables("OVERRIDE-A", "OVERRIDE-B"),
    )
    output = _visible_output(run)

    assert run.completed.returncode == 0, output
    assert EQUAL_UID_REFUSAL not in output
    assert _identity_gets(run.primary_requests) == []
    assert _identity_gets(run.secondary_requests) == []
    assert _write_requests(run) == []
    assert run.checkpoint_after == run.checkpoint_before


_RESERVED_RECOVERY_EVIDENCE = {
    "acm_switchover_argocd_installed": True,
    "acm_switchover_argocd_discovery_status": {"status": "ok"},
    "acm_switchover_argocd_all_apps": [
        application("argocd", "spoofed", automated=False, run_id="spoofed-recovery-run")
    ],
    "acm_switchover_argocd_acm_apps": [
        application("argocd", "spoofed", automated=False, run_id="spoofed-recovery-run")
    ],
    "acm_switchover_argocd_summary": {"paused": 1, "restored": 1},
}


@pytest.mark.parametrize("mode", ["execute", "dry_run"])
def test_internal_identity_values_from_extra_vars_are_refused(run_distinct_hub_playbook, mode):
    """#517: substituted internal identity, phase-entry and recovery values refuse before any write."""
    variables = {
        **_malicious_identity_variables("FAKE-A", "FAKE-B"),
        **_internal_identity_variables("FAKE-A", "FAKE-B"),
        **_RESERVED_RECOVERY_EVIDENCE,
        "acm_switchover_features": {"argocd": {"manage": True, "resume_on_failure": True}},
    }
    checkpoint = _schema_2_checkpoint(primary_uid="LIVE-SAME", secondary_uid="LIVE-SAME")
    run = run_distinct_hub_playbook(
        primary_uid="LIVE-SAME",
        secondary_uid="LIVE-SAME",
        mode=mode,
        checkpoint_record=checkpoint,
        variables=variables,
    )
    output = _visible_output(run)

    assert run.completed.returncode != 0
    assert "ACM517_RESERVED_EXTRA_VARS" in output
    for name in sorted(set(_internal_identity_variables("A", "B")) | set(_RESERVED_RECOVERY_EVIDENCE)):
        assert name in output, name
    assert EQUAL_UID_REFUSAL not in output
    assert "Attempt Argo CD resume" not in output
    assert _write_requests(run) == []
    assert run.checkpoint_after == run.checkpoint_before


@pytest.mark.parametrize("playbook", ["preflight.yml", "switchover.yml"])
@pytest.mark.parametrize(
    "injected",
    [
        {"acm_switchover_preflight_summary": _FORGED_PREFLIGHT_VERDICT},
        {"acm_switchover_validation_results": []},
        {"_acm_input_validation": {**_FORGED_PREFLIGHT_VERDICT, "results": []}},
    ],
    ids=lambda injected: next(iter(injected)),
)
def test_a_forged_preflight_verdict_cannot_admit_an_invalid_input(run_distinct_hub_playbook, playbook, injected):
    """#517: the operation method is invalid; the supplied verdict would let the run reach the hubs."""
    variables = {"acm_switchover_operation": {"method": "bogus-517"}, **injected}
    run = run_distinct_hub_playbook(playbook=playbook, variables=variables)
    output = _visible_output(run)

    assert run.completed.returncode != 0
    assert "ACM517_RESERVED_EXTRA_VARS" in output and next(iter(injected)) in output, output
    assert "Merge input validation results into preflight accumulator" not in output
    assert run.primary_requests == [] and run.secondary_requests == []
    assert run.checkpoint_after is None
    assert run.preflight_report == {}


def test_the_former_input_validation_register_name_no_longer_reaches_the_verdict(run_distinct_hub_playbook):
    """Control: the name is not internal any more, so the invalid input is reported as usual."""
    run = run_distinct_hub_playbook(
        playbook="preflight.yml",
        variables={
            "acm_switchover_operation": {"method": "bogus-517"},
            "acm_input_validation": {**_FORGED_PREFLIGHT_VERDICT, "results": []},
        },
    )
    output = _visible_output(run)

    assert run.completed.returncode != 0
    assert "ACM517_" not in output
    assert "Preflight failed with 1 critical finding(s)." in output, output
    assert run.primary_requests == [] and run.secondary_requests == []
    assert run.preflight_report["status"] == "fail"


def test_the_checkpoint_requirement_cannot_be_switched_off_from_extra_vars(run_distinct_hub_playbook):
    """#517: with checkpointing disabled this flag alone let an executing run past its refusal."""
    run = run_distinct_hub_playbook(
        checkpoint_enabled=False, variables={"_acm_identity_barrier_requires_checkpoint": False}
    )
    output = _visible_output(run)

    assert run.completed.returncode != 0
    assert "ACM517_RESERVED_EXTRA_VARS" in output, output
    assert "_acm_identity_barrier_requires_checkpoint" in output
    assert run.primary_requests == [] and run.secondary_requests == []


def test_completed_preflight_rereads_before_using_skipped_phase(
    run_distinct_hub_playbook,
):
    checkpoint = _schema_2_checkpoint(
        primary_uid="LIVE-PRIMARY",
        secondary_uid="LIVE-SECONDARY",
        completed_phases=["preflight"],
        operational_data={
            "expected_managed_cluster_names": [],
            "expected_managed_cluster_count": 0,
            "primary_has_observability": False,
            "secondary_has_observability": False,
        },
    )
    run = run_distinct_hub_playbook(
        checkpoint_record=checkpoint,
        native_check=True,
    )
    output = _visible_output(run)

    # The preflight barrier rereads each hub before the skipped phase is used; the primary_prep
    # and activation entries each repeat the read-only proof, and the failure rescue proves it
    # once more before its recovery writes (#681).
    assert len(_identity_gets(run.primary_requests)) == 4
    assert len(_identity_gets(run.secondary_requests)) == 4
    barrier_task = "Enter checkpointed phase"
    skipped_validation_task = "Validate required checkpoint data when preflight is skipped"
    skipped_restore_task = "Restore operational facts from checkpoint when preflight is skipped"
    assert output.index(barrier_task) < output.index(skipped_validation_task) < output.index(skipped_restore_task)
    assert run.checkpoint_after == run.checkpoint_before
    assert _write_requests(run) == []


@pytest.mark.parametrize("restore_only", [False, True], ids=["switchover", "restore-only"])
def test_an_executing_run_without_checkpointing_is_refused_before_any_mutation(run_distinct_hub_playbook, restore_only):
    """Activation needs the checkpoint for its journal, so the refusal precedes primary_prep and the Argo CD pause."""
    run = run_distinct_hub_playbook(
        checkpoint_enabled=False,
        restore_only=restore_only,
        primary_applications=[application("argocd", "primary-app", automated=True)],
        secondary_applications=[application("argocd", "secondary-app", automated=True)],
        variables={"acm_switchover_features": {"argocd": {"manage": True, "resume_on_failure": True}}},
    )
    output = _visible_output(run)

    assert run.completed.returncode != 0
    assert "Activation records its migration evidence in the checkpoint before any Restore mutation" in output
    assert len(_identity_gets(run.secondary_requests)) == 1
    assert "Run primary prep" not in output
    assert "Pause Argo CD auto-sync on secondary hub before restore" not in output
    assert "Attempt Argo CD resume" not in output
    assert _write_requests(run) == []
    assert run.checkpoint_after is None


ARGOCD_RECOVERY_VARIABLES = {
    "acm_switchover_features": {"argocd": {"manage": True, "resume_on_failure": True}},
    "acm_switchover_argocd": {"mode": "pause", "run_id": "controlled-recovery-run", "namespace": "argocd"},
}
ROLE_ENTRY_RESCUE_TASKS = (
    "Attempt Argo CD resume on secondary hub after failure",
    "Attempt Argo CD resume on primary hub after failure",
    "Reset primary prep checkpoint after Argo CD resume on failure",
    "Resume Argo CD under the migration journal after failure",
)


def _play_task_status(stdout: str, task: str) -> str | None:
    """First result line after a play task's header: 'ok', 'skipping', 'fatal', ... or None if never run."""
    lines = stdout.splitlines()
    for index, line in enumerate(lines):
        if line.startswith(f"TASK [{task}]"):
            for later in lines[index + 1 :]:
                if later.startswith("TASK ["):
                    return None
                for status in ("ok", "skipping", "fatal", "changed", "failed", "included"):
                    if later.startswith(f"{status}:"):
                        return status
            return None
    return None


def _secondary_changes_on_second_identity_read(monkeypatch) -> list[str]:
    """The secondary answers its first kube-system read as itself and every later one as cluster C."""
    from ansible_collections.tomazb.acm_switchover.tests.integration.argocd_fake_api import FakeArgoCDHub

    observed: list[str] = []
    original = FakeArgoCDHub._configured_kube_system_response

    def changed(self, path):
        if path == IDENTITY_PATH and self.cluster_uid in ("LIVE-SECONDARY", "C"):
            if observed:
                self.cluster_uid = "C"
            observed.append(self.cluster_uid)
        return original(self, path)

    monkeypatch.setattr(FakeArgoCDHub, "_configured_kube_system_response", changed)
    return observed


RESCUE_GUARD_REFUSAL = "The failure rescue then proved the hub identity again and was refused"
RESCUE_GUARD_TASK = "Refuse every failure-rescue write on the unproven hub identity"
# Every tag selection that still runs the untagged phase roles and rescue writers: the default,
# the two that drop the always-tagged pre_tasks, and the explicit selection of untagged tasks.
TAG_SELECTIONS = {
    "default": ((), {}),
    "skip-always": ((), {"ANSIBLE_SKIP_TAGS": "always"}),
    "skip-tagged": (("--skip-tags", "tagged"), {}),
    "tags-untagged": (("--tags", "untagged"), {}),
}
MARKERS = {"marker-absent": {}, "marker-false": {"_acm_role_entry_identity_refused": False}}


def _recovery_checkpoint(*, restore_only: bool, operational_data: dict | None = None) -> dict:
    if operational_data is None:
        operational_data = {
            "expected_managed_cluster_names": [],
            "expected_managed_cluster_count": 0,
            "primary_has_observability": False,
            "secondary_has_observability": False,
        }
    if restore_only:
        checkpoint = _schema_2_checkpoint(
            primary_uid="",
            secondary_uid="LIVE-SECONDARY",
            completed_phases=["preflight"],
            operational_data=operational_data,
        )
        checkpoint["operation_identity"].update(
            primary_context="", method="full", restore_only=True, old_hub_action="none"
        )
        return checkpoint
    return _schema_2_checkpoint(
        primary_uid="LIVE-PRIMARY",
        secondary_uid="LIVE-SECONDARY",
        completed_phases=["preflight", "primary_prep"],
        operational_data=operational_data,
    )


def _drifting_recovery_run(run_distinct_hub_playbook, *, restore_only: bool, variables=None, **kwargs):
    """The review's C3 fixture: a journal-free checkpoint, a paused secondary Application, Argo
    CD recovery on, and a secondary that answers as cluster C from its second identity read."""
    return run_distinct_hub_playbook(
        restore_only=restore_only,
        checkpoint_record=_recovery_checkpoint(restore_only=restore_only),
        secondary_applications=[
            application("argocd", "secondary-owned", automated=False, run_id="controlled-recovery-run")
        ],
        variables={**ARGOCD_RECOVERY_VARIABLES, **(variables or {})},
        **kwargs,
    )


def _assert_no_recovery_write(run, *, pause_run_id_persisted: bool = False) -> None:
    assert run.completed.returncode != 0
    assert run.secondary_patches == []
    assert run.primary_patches == []
    assert _write_requests(run) == []
    if not pause_run_id_persisted:
        assert run.checkpoint_after == run.checkpoint_before
        assert run.checkpoint_stat_after == run.checkpoint_stat_before
    else:
        _assert_only_the_pause_run_id_was_persisted(run)
    # The rescue stopped at its identity proof: no writer task was even evaluated.
    for task in ROLE_ENTRY_RESCUE_TASKS:
        assert _play_task_status(run.completed.stdout, task) is None, task


def _assert_retry_keeps_the_pause(
    run, *, restore_only: bool, resumed: str = "No Application was resumed; they stay paused."
) -> None:
    """The refusal separates a retry, which needs the pause, from abandoning the operation, the
    only case that names the standalone resume."""
    output = " ".join(_visible_output(run).split())
    operation, hubs = ("restore", "the secondary hub") if restore_only else ("switchover", "both hubs")
    retry = f"To retry the {operation}, do not resume them"
    verify = f"verify that auto-sync is still off on {hubs} for every Application the {operation} paused"
    abandon = f"Only to abandon the {operation}, resume them with playbooks/argocd_resume.yml after review."
    for sentence in (resumed, "restore the pause where it is not"):
        assert sentence in output
    assert output.index(retry) < output.index(verify) < output.index(abandon)
    assert "Resume them manually" not in output


def _assert_only_the_pause_run_id_was_persisted(run) -> None:
    # restore_only.yml records the Argo CD pause run_id before activation, while the secondary
    # still answers as itself. That is the checkpoint's one write: no rewind, no rescue marker.
    assert _play_task_status(
        run.completed.stdout, "Persist Argo CD pause run_id in checkpoint for standalone resume"
    ) in (
        "ok",
        "changed",
    )
    expected = json.loads(run.checkpoint_before)
    expected["operational_data"].update(
        argocd_run_id="controlled-recovery-run",
        # The run names its Argo CD namespace, so discovery has none of its own to record.
        argocd_discovery_namespaces={},
    )
    after = json.loads(run.checkpoint_after)
    assert {**after, "updated_at": None} == {**expected, "updated_at": None}


@pytest.mark.parametrize("restore_only", [False, True], ids=["switchover", "restore-only"])
def test_a_standalone_resume_finds_what_a_run_with_a_named_argocd_namespace_paused(
    run_distinct_hub_playbook, restore_only
):
    """Such a run saves an empty namespace map. The resume reads its run ID from the checkpoint and
    the same named namespace from its own variables."""
    record = _recovery_checkpoint(restore_only=restore_only)
    record["operational_data"].update(argocd_run_id="controlled-recovery-run", argocd_discovery_namespaces={})
    paused = {
        hub: [application("argocd", f"{hub}-owned", automated=False, run_id="controlled-recovery-run")]
        for hub in ("primary", "secondary")
    }
    run = run_distinct_hub_playbook(
        playbook="argocd_resume.yml",
        restore_only=restore_only,
        checkpoint_record=record,
        primary_applications=[] if restore_only else paused["primary"],
        secondary_applications=paused["secondary"],
        variables={
            "acm_switchover_argocd": {"namespace": "argocd"},
            # The fixture's own run ID would replace the recorded one.
            "acm_switchover_execution": {"run_id": ""},
        },
    )
    output = _visible_output(run)

    assert run.completed.returncode == 0, output
    assert [patch["name"] for patch in run.secondary_patches] == ["secondary-owned"], output
    assert [patch["name"] for patch in run.primary_patches] == ([] if restore_only else ["primary-owned"])
    lists = [request["path"] for request in run.secondary_requests if request["path"].endswith("/applications")]
    assert lists and set(lists) == {"/apis/argoproj.io/v1alpha1/namespaces/argocd/applications"}


@pytest.mark.parametrize("restore_only", [False, True], ids=["switchover", "restore-only"])
def test_a_role_entry_identity_refusal_is_only_reported_by_the_failure_rescue(
    run_distinct_hub_playbook, monkeypatch, restore_only
):
    """C3: a phase role entry refuses cluster C; the rescue proves the identity again, is refused
    too, and resumes nothing and rewinds nothing."""
    observed = _secondary_changes_on_second_identity_read(monkeypatch)
    run = _drifting_recovery_run(run_distinct_hub_playbook, restore_only=restore_only)

    _assert_no_recovery_write(run, pause_run_id_persisted=restore_only)
    # The preflight barrier reads B; the role entry and the rescue's proof read C.
    assert observed == ["LIVE-SECONDARY", "C", "C"]
    assert CHECKPOINT_MISMATCH in _visible_output(run)
    assert RESCUE_GUARD_REFUSAL in _visible_output(run)
    # The switchover case is a journal-free checkpoint that keeps primary_prep complete, so a
    # retry skips the pause: the refusal must not send the operator to a resume first.
    if not restore_only:
        assert "primary_prep" in run.checkpoint["completed_phases"]
        assert "migration_backups" not in run.checkpoint["operational_data"]
    _assert_retry_keeps_the_pause(run, restore_only=restore_only)


@pytest.mark.parametrize("marker", tuple(MARKERS))
@pytest.mark.parametrize("selection", tuple(TAG_SELECTIONS))
@pytest.mark.parametrize("restore_only", [False, True], ids=["switchover", "restore-only"])
def test_no_tag_selection_or_supplied_marker_lets_the_rescue_write_to_a_rejected_hub(
    run_distinct_hub_playbook, monkeypatch, restore_only, selection, marker
):
    """C3 round 3: the review's reproduction is skip-always with marker-false. Skipping the
    always-tagged rejection and supplying the marker as false must still leave the rescue unable
    to write to cluster C, because the rescue proves the identity from live reads itself."""
    observed = _secondary_changes_on_second_identity_read(monkeypatch)
    cli_args, env_update = TAG_SELECTIONS[selection]
    run = _drifting_recovery_run(
        run_distinct_hub_playbook,
        restore_only=restore_only,
        internal_vars=MARKERS[marker],
        cli_args=cli_args,
        env_update=env_update,
    )

    rejected_up_front = marker == "marker-false" and selection in ("default", "tags-untagged")
    _assert_no_recovery_write(run, pause_run_id_persisted=restore_only and not rejected_up_front)
    output = _visible_output(run)
    if rejected_up_front:
        # The always-tagged rejection still runs and refuses before any hub read.
        assert "_acm_role_entry_identity_refused is an internal variable" in output
        assert observed == []
    else:
        assert observed == ["LIVE-SECONDARY", "C", "C"]
        assert CHECKPOINT_MISMATCH in output
        assert RESCUE_GUARD_REFUSAL in output


@pytest.mark.parametrize("restore_only", [False, True], ids=["switchover", "restore-only"])
def test_a_hub_that_changes_during_an_ordinary_phase_failure_gets_no_recovery_write(
    run_distinct_hub_playbook, monkeypatch, restore_only
):
    """No role entry refuses here, so no marker is ever set: the phase fails on its own, and the
    secondary answers as cluster C only when the rescue proves the identity again."""
    observed = _secondary_changes_on_second_identity_read(monkeypatch)
    run = run_distinct_hub_playbook(
        restore_only=restore_only,
        primary_applications=(
            []
            if restore_only
            else [application("argocd", "primary-owned", automated=False, run_id="controlled-recovery-run")]
        ),
        secondary_applications=[
            application("argocd", "secondary-owned", automated=False, run_id="controlled-recovery-run")
        ],
        checkpoint_record=_recovery_checkpoint(restore_only=restore_only, operational_data={}),
        variables=ARGOCD_RECOVERY_VARIABLES,
    )
    output = _visible_output(run)

    assert run.completed.returncode != 0
    assert run.primary_patches == []
    assert run.secondary_patches == []
    assert run.checkpoint.get("phase_status") != "reset"
    identity_reads = [i for i, r in enumerate(run.secondary_requests) if r["path"] == IDENTITY_PATH]
    assert [r for r in run.secondary_requests[identity_reads[1] :] if r["method"] in WRITE_METHODS] == []
    assert observed == ["LIVE-SECONDARY", "C"]
    assert "Skipped preflight checkpoint is missing required operational metadata" in output
    assert CHECKPOINT_MISMATCH in output
    assert RESCUE_GUARD_REFUSAL in output
    for task in ROLE_ENTRY_RESCUE_TASKS:
        assert _play_task_status(run.completed.stdout, task) is None, task


@pytest.mark.parametrize("restore_only", [False, True], ids=["switchover", "restore-only"])
def test_starting_at_the_activation_task_still_proves_the_hub_before_any_rescue_write(
    run_distinct_hub_playbook, restore_only
):
    """--start-at-task skips the pre_tasks, the Backup continuity assessment and the preflight
    barrier. Supplying the assessment's result as a host variable lets the run reach activation; the
    activation entry and the rescue's own proof still refuse a hub that answers as cluster C."""
    run = run_distinct_hub_playbook(
        restore_only=restore_only,
        secondary_uid="C",
        checkpoint_record=_recovery_checkpoint(restore_only=restore_only),
        secondary_applications=[
            application("argocd", "secondary-owned", automated=False, run_id="controlled-recovery-run")
        ],
        variables={
            **ARGOCD_RECOVERY_VARIABLES,
        },
        internal_vars={**MARKERS["marker-false"], "acm_switchover_backup_completed_assessed": False},
        cli_args=("--start-at-task", "Run activation"),
    )

    _assert_no_recovery_write(run)
    output = _visible_output(run)
    assert "is undefined" not in output
    assert CHECKPOINT_MISMATCH in output
    assert RESCUE_GUARD_REFUSAL in output


@pytest.mark.parametrize("selection", tuple(TAG_SELECTIONS))
@pytest.mark.parametrize("restore_only", [False, True], ids=["switchover", "restore-only"])
def test_an_externally_supplied_role_entry_refusal_marker_is_rejected(
    run_distinct_hub_playbook, restore_only, selection
):
    """A supplied marker is refused before any hub read; it could only confuse the report. Where
    the tag selection drops the always-tagged rejection, the preflight barrier admits first (#517)."""
    cli_args, env_update = TAG_SELECTIONS[selection]
    run = run_distinct_hub_playbook(
        restore_only=restore_only,
        variables=MARKERS["marker-false"],
        cli_args=cli_args,
        env_update=env_update,
    )
    assert run.completed.returncode != 0
    rejected_up_front = selection in ("default", "tags-untagged")
    refusal = (
        "_acm_role_entry_identity_refused is an internal variable"
        if rejected_up_front
        else "ACM517_RESERVED_EXTRA_VARS"
    )
    assert refusal in _visible_output(run)
    assert _identity_gets(run.primary_requests) == []
    assert _identity_gets(run.secondary_requests) == []
    assert _write_requests(run) == []
    assert run.checkpoint_after == run.checkpoint_before


# #681 round 4.
UNRECORDED_PRIMARY = "The checkpoint records no primary hub identity"
C2_REFUSAL = "primary_prep refuses a restore-only operation"
RESTORE_ONLY_OPERATION = {
    "restore_only": True,
    "method": "full",
    "activation_method": "patch",
    "old_hub_action": "none",
}


def _restore_only_checkpoint_under_switchover(run_distinct_hub_playbook, **kwargs):
    """C3b: switchover.yml with a restore-only operation and a restore-only checkpoint bound to
    the secondary alone, a configured primary C, and paused Applications on both hubs."""
    return run_distinct_hub_playbook(
        primary_uid="C",
        checkpoint_record=_recovery_checkpoint(restore_only=True),
        primary_applications=[
            application("argocd", "primary-owned", automated=False, run_id="controlled-recovery-run")
        ],
        secondary_applications=[
            application("argocd", "secondary-owned", automated=False, run_id="controlled-recovery-run")
        ],
        variables={
            **ARGOCD_RECOVERY_VARIABLES,
            "acm_switchover_operation": RESTORE_ONLY_OPERATION,
        },
        internal_vars={"acm_switchover_backup_completed_assessed": False},
        **kwargs,
    )


def test_switchover_recovery_never_trusts_a_secondary_only_identity_for_a_primary_write(run_distinct_hub_playbook):
    """C3b: primary_prep refuses the restore-only operation, and the switchover rescue, whose
    writers resume both hubs, must not accept a proof of the secondary alone. The checkpoint
    records no primary identity, so the rescue refuses before any read of the primary."""
    run = _restore_only_checkpoint_under_switchover(
        run_distinct_hub_playbook, cli_args=("--start-at-task", "Run primary prep")
    )

    _assert_no_recovery_write(run)
    output = _visible_output(run)
    assert C2_REFUSAL in output
    assert UNRECORDED_PRIMARY in output
    assert RESCUE_GUARD_REFUSAL in output
    assert _identity_gets(run.primary_requests) == []


def test_a_restore_only_operation_is_refused_from_the_top_of_switchover_before_any_read(run_distinct_hub_playbook):
    """C3b reachability: from the top of switchover.yml the untagged pre_task refuses the
    restore-only operation before the phase block, so neither the role nor the rescue runs."""
    run = _restore_only_checkpoint_under_switchover(run_distinct_hub_playbook)

    assert run.completed.returncode != 0
    assert "restore_only mode must use playbooks/restore_only.yml" in _visible_output(run)
    assert _identity_gets(run.primary_requests) == []
    assert _identity_gets(run.secondary_requests) == []
    assert _write_requests(run) == []
    assert run.checkpoint_after == run.checkpoint_before
    assert run.checkpoint_stat_after == run.checkpoint_stat_before


def _secondary_unavailable_on_second_identity_read(monkeypatch, *, recovers: bool = False) -> list[int]:
    """The secondary answers its first kube-system read as itself and every later one with 503, or
    only the second one when it recovers."""
    from ansible_collections.tomazb.acm_switchover.tests.integration.argocd_fake_api import FakeArgoCDHub

    statuses: list[int] = []
    original = FakeArgoCDHub._configured_kube_system_response

    def unavailable(self, path):
        if path == IDENTITY_PATH and self.cluster_uid == "LIVE-SECONDARY":
            status = 503 if len(statuses) == 1 or (statuses and not recovers) else 200
            statuses.append(status)
            if status == 503:
                return 503, {
                    "apiVersion": "v1",
                    "kind": "Status",
                    "status": "Failure",
                    "message": "identity read unavailable",
                    "reason": "ServiceUnavailable",
                    "code": 503,
                }
        return original(self, path)

    monkeypatch.setattr(FakeArgoCDHub, "_configured_kube_system_response", unavailable)
    return statuses


@pytest.mark.parametrize("restore_only", [False, True], ids=["switchover", "restore-only"])
def test_an_unavailable_rescue_identity_read_keeps_the_error_and_separates_retry_from_abandon(
    run_distinct_hub_playbook, monkeypatch, restore_only
):
    """H4: the rescue's identity read fails (503, not a mismatch). It resumes and rewinds
    nothing, keeps the original phase error, and tells the operator to keep the pause for a
    retry and to resume the Applications only when abandoning the operation."""
    statuses = _secondary_unavailable_on_second_identity_read(monkeypatch)
    run = run_distinct_hub_playbook(
        restore_only=restore_only,
        primary_applications=(
            []
            if restore_only
            else [application("argocd", "primary-owned", automated=False, run_id="controlled-recovery-run")]
        ),
        secondary_applications=[
            application("argocd", "secondary-owned", automated=False, run_id="controlled-recovery-run")
        ],
        checkpoint_record=_recovery_checkpoint(restore_only=restore_only, operational_data={}),
        variables=ARGOCD_RECOVERY_VARIABLES,
    )
    output = " ".join(_visible_output(run).split())

    assert run.completed.returncode == 2
    assert run.primary_patches == []
    assert run.secondary_patches == []
    assert run.checkpoint.get("phase_status") != "reset"
    assert statuses == [200, 503]
    assert "Skipped preflight checkpoint is missing required operational metadata" in output
    assert RESCUE_GUARD_REFUSAL in output
    assert "Unable to verify the secondary hub physical identity" in output
    _assert_retry_keeps_the_pause(run, restore_only=restore_only)
    for task in ROLE_ENTRY_RESCUE_TASKS:
        assert _play_task_status(run.completed.stdout, task) is None, task


@pytest.mark.parametrize("managed", [True, False], ids=["argocd-managed", "argocd-unmanaged"])
@pytest.mark.parametrize("restore_only", [False, True], ids=["switchover", "restore-only"])
def test_a_role_entry_refusal_the_rescue_proof_does_not_repeat_still_tells_how_to_keep_the_pause(
    run_distinct_hub_playbook, monkeypatch, restore_only, managed
):
    """#681 round 9: the secondary's identity read fails only at the role entry. The rescue's own
    proof passes, its writers still stay off, and the report says what that leaves paused."""
    statuses = _secondary_unavailable_on_second_identity_read(monkeypatch, recovers=True)
    variables = (
        {} if managed else {"acm_switchover_features": {"argocd": {"manage": False, "resume_on_failure": False}}}
    )
    run = run_distinct_hub_playbook(
        restore_only=restore_only,
        checkpoint_record=_recovery_checkpoint(restore_only=restore_only),
        secondary_applications=[
            application("argocd", "secondary-owned", automated=False, run_id="controlled-recovery-run")
        ],
        variables={**ARGOCD_RECOVERY_VARIABLES, **variables},
    )
    output = " ".join(_visible_output(run).split())

    assert run.completed.returncode == 2
    assert statuses[:3] == [200, 503, 200]
    assert _write_requests(run) == []
    if restore_only and managed:
        _assert_only_the_pause_run_id_was_persisted(run)
    else:
        assert run.checkpoint_after == run.checkpoint_before
    # The original refusal is kept, the rescue's proof passed, and every writer was skipped.
    assert "Unable to verify the secondary hub physical identity" in output
    assert RESCUE_GUARD_REFUSAL not in output
    for task in ROLE_ENTRY_RESCUE_TASKS:
        assert _play_task_status(run.completed.stdout, task) in (
            (None, "skipping") if restore_only else ("skipping",)
        ), task
    if managed:
        operation = "restore" if restore_only else "switchover"
        resumed = f"No Application was resumed; any the {operation} paused stay paused."
        assert "the failure rescue rewound no checkpoint" in output
        _assert_retry_keeps_the_pause(run, restore_only=restore_only, resumed=resumed)
    else:
        assert "No Application was resumed" not in output
        assert "argocd_resume.yml" not in output
