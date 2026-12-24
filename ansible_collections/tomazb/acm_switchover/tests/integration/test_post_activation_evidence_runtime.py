"""Shipped post-activation evidence tasks against a fake destination hub (R4-04 PR C Task 9).

The post_activation role runs in execute mode and check mode with a real checkpoint file.
The ManagedCluster inventory is read strictly; the name evidence and post_activation.completed_at
are journaled through checkpoint_phase status: update, completed_at strictly last.
"""

from __future__ import annotations

import copy
import json
import subprocess
from pathlib import Path

import pytest
import yaml

from ansible_collections.tomazb.acm_switchover.tests.conftest import _ansible_env, split_reserved_vars
from ansible_collections.tomazb.acm_switchover.tests.integration.argocd_fake_api import write_kubeconfig
from ansible_collections.tomazb.acm_switchover.tests.integration.migration_fake_api import FakeMigrationHub
from ansible_collections.tomazb.acm_switchover.tests.settings_payloads import with_complete_settings

_MC_LIST = "/apis/cluster.open-cluster-management.io/v1/managedclusters"
_MCH_LIST = "/apis/operator.open-cluster-management.io/v1/namespaces/open-cluster-management/multiclusterhubs"
_REQUEST = {"scope": "post_activation", "actor": "operator@example.com", "reason": "stale list", "request_id": None}


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[5]


def _vector(case_id: str) -> dict:
    path = _repo_root() / "tests" / "fixtures" / "r4_04_migration_evidence_vectors.json"
    return next(case for case in json.loads(path.read_text(encoding="utf-8"))["cases"] if case["id"] == case_id)


COMPLETED = _vector("post-activation-journal-completed")["input"]["journal"]
RECORDED = _vector("completion-kept-on-resume")["input"]["journal"]
PRE_COMPLETION = _vector("post-activation-journal-pre-completion-blocks")["input"]["journal"]


class Run:
    def __init__(self, completed, hub, before, after, unwritten):
        self.completed = completed
        self.hub = hub
        self.before = before
        self.after = after
        # The checkpoint file kept its inode and mtime: nothing was written, not even identical bytes.
        self.unwritten = unwritten

    @property
    def output(self) -> str:
        return self.completed.stdout + self.completed.stderr

    @property
    def checkpoint(self) -> dict:
        return json.loads(self.after)

    @property
    def journal(self):
        return (self.checkpoint.get("operational_data") or {}).get("migration_backups")

    @property
    def mc_reads(self) -> int:
        return sum(1 for request in self.hub.requests if request["path"] == _MC_LIST)


@pytest.fixture
def run_post_activation(tmp_path):
    def _run(
        hub,
        *,
        journal=COMPLETED,
        names=("cluster-a",),
        check=False,
        waiver=None,
        extra=None,
        injected=None,
        mode="execute",
        post_activation_done=False,
    ):
        checkpoint_path = tmp_path / "checkpoint.json"
        data = {"expected_managed_cluster_names": list(names), "expected_managed_cluster_count": len(names)}
        if journal is not None:
            data["migration_backups"] = copy.deepcopy(journal)
        checkpoint_path.write_text(
            json.dumps(
                {
                    "schema_version": "2.0",
                    "phase": "post_activation" if post_activation_done else "activation",
                    "phase_status": "pass",
                    "completed_phases": ["preflight", "primary_prep", "activation"]
                    + (["post_activation"] if post_activation_done else []),
                    "operational_data": data,
                    "operation_identity": {
                        "primary_context": "primary-hub",
                        "secondary_context": "secondary-hub",
                        "primary_cluster_uid": "uid-primary",
                        "secondary_cluster_uid": "uid-secondary",
                        "method": "passive",
                        "activation_method": "patch",
                        "restore_only": False,
                        "old_hub_action": "secondary",
                        "collection_version": "",
                    },
                    "errors": [],
                    "report_refs": [],
                }
            ),
            encoding="utf-8",
        )
        kubeconfig = tmp_path / "secondary.kubeconfig"
        write_kubeconfig(kubeconfig, context="secondary-hub", server=hub.url, token="fixture-token")
        # #681: the direct entry proves each hub's kube-system UID against the checkpoint identity.
        primary_hub = FakeMigrationHub(cluster_uid="uid-primary")
        primary_kubeconfig = tmp_path / "primary.kubeconfig"
        write_kubeconfig(primary_kubeconfig, context="primary-hub", server=primary_hub.url, token="fixture-token")
        operation = {"restore_only": False, "method": "passive", "activation_method": "patch"}
        operation["old_hub_action"] = "secondary"
        if waiver is not None:
            operation.update(skip_managed_cluster_expectations=True, managed_cluster_expectation_waiver=waiver)
        variables = {
            "acm_switchover_hubs": {
                "primary": {"context": "primary-hub", "kubeconfig": str(primary_kubeconfig)},
                "secondary": {"context": "secondary-hub", "kubeconfig": str(kubeconfig)},
            },
            "acm_switchover_operation": operation,
            "acm_switchover_execution": {
                "mode": mode,
                "report_dir": str(tmp_path / "artifacts"),
                "checkpoint": {"enabled": True, "backend": "file", "path": str(checkpoint_path)},
            },
            "_acm_mc_reconcile_pause_seconds": 0,
            "_acm_mc_readiness_poll_delays": [0],
            **(extra or {}),
        }
        # #517: internal knobs reach the role as play vars; an injection test passes its
        # reserved key through extra_vars so it stays a real extra-vars submission.
        play_vars, extra_vars = split_reserved_vars(variables)
        extra_vars.update(injected or {})
        playbook = tmp_path / "post_activation.yml"
        playbook.write_text(
            yaml.safe_dump(
                [
                    {
                        "hosts": "localhost",
                        "connection": "local",
                        "gather_facts": False,
                        "vars": play_vars,
                        "tasks": [
                            {
                                "name": "Run post_activation",
                                "ansible.builtin.include_role": {"name": "tomazb.acm_switchover.post_activation"},
                            },
                            {
                                "name": "Report the discovered inventory",
                                "ansible.builtin.debug": {
                                    "msg": "MC_INFO={{ (acm_secondary_managed_clusters_info | default({}))"
                                    ".get('resources', []) | map(attribute='metadata.name') | sort | join(',') }}"
                                },
                            },
                            {"name": "Report the phase", "ansible.builtin.debug": {"msg": "POST_ACTIVATION=ok"}},
                        ],
                    }
                ],
                sort_keys=False,
            ),
            encoding="utf-8",
        )
        vars_file = tmp_path / "vars.yml"
        # A supplied settings dictionary must carry every documented key (#630).
        extra_vars = with_complete_settings(extra_vars)
        vars_file.write_text(yaml.safe_dump(extra_vars, sort_keys=False), encoding="utf-8")
        before = checkpoint_path.read_bytes()
        stat_before = checkpoint_path.stat()
        command = ["ansible-playbook", str(playbook), "-i", "localhost,", "-e", f"@{vars_file}"]
        if check:
            command.append("--check")
        try:
            completed = subprocess.run(
                command,
                cwd=_repo_root(),
                capture_output=True,
                text=True,
                check=False,
                env=_ansible_env(_repo_root(), tmp_path),
                timeout=300,
            )
        finally:
            primary_hub.close()
        stat_after = checkpoint_path.stat()
        unwritten = (stat_after.st_ino, stat_after.st_mtime_ns) == (stat_before.st_ino, stat_before.st_mtime_ns)
        return Run(completed, hub, before, checkpoint_path.read_bytes(), unwritten)

    return _run


@pytest.fixture
def hub():
    fake = FakeMigrationHub(cluster_uid="uid-secondary", managed_clusters=["cluster-a"])
    yield fake
    fake.close()


def test_names_evidence_then_completion_are_journaled(run_post_activation, hub):
    run = run_post_activation(hub)
    assert run.completed.returncode == 0, run.output
    assert "POST_ACTIVATION=ok" in run.output
    post = run.journal["post_activation"]
    assert post["names_verified_at"] and post["completed_at"]
    assert run.journal["waiver"] is None
    assert {key: run.journal[key] for key in ("restore", "backups", "run_id")} == {
        key: COMPLETED[key] for key in ("restore", "backups", "run_id")
    }
    assert run.checkpoint["completed_phases"][-1] == "post_activation"
    assert hub.writes == []


_PREVIEW_MC_FIXTURE = {
    "acm_switchover_test_overrides": {
        "migration_reads": {
            "managedclusters": {"read_status": "error", "resources": [], "resource_version": None},
        },
    },
}


@pytest.mark.parametrize("check", [False, True])
def test_execute_reads_managed_clusters_with_preview_fixture_configured(run_post_activation, hub, check):
    """The documented preview seam is ignored by an executing run: the live hub is read."""
    run = run_post_activation(hub, check=check, extra=_PREVIEW_MC_FIXTURE)
    assert run.completed.returncode == 0, run.output
    assert run.mc_reads >= 1
    assert "MC_INFO=cluster-a,local-cluster" in run.output
    assert not hub.writes
    if check:
        assert run.unwritten


@pytest.mark.parametrize("check", [False, True])
def test_private_fixture_authority_from_extra_vars_is_refused(run_post_activation, hub, check):
    """#517: the private fixture-authority key is refused as an extra var before any read or write."""
    run = run_post_activation(hub, check=check, extra=_PREVIEW_MC_FIXTURE, injected={"_acm_read_allow_fixtures": True})
    assert run.completed.returncode != 0, run.output
    assert "ACM517_RESERVED_EXTRA_VARS" in run.output
    assert "_acm_read_allow_fixtures" in run.output
    assert hub.requests == []
    assert run.after == run.before
    assert run.unwritten


def test_a_failed_strict_inventory_fails_the_phase_and_records_nothing(run_post_activation, hub):
    hub.failures[("GET", _MC_LIST)] = 403
    run = run_post_activation(hub)
    assert run.completed.returncode != 0
    assert "ManagedCluster inventory read failed" in run.output
    assert run.journal == COMPLETED
    # The phase rescue recorded the failure: the retry stays at post_activation.
    assert (run.checkpoint["phase"], run.checkpoint["phase_status"]) == ("post_activation", "fail")


@pytest.mark.parametrize(
    "names, unavailable",
    [(("cluster-a", "cluster-b"), ()), (("cluster-a",), ("cluster-a",))],
    ids=["missing-expected-name", "not-available"],
)
def test_an_unready_inventory_records_no_evidence(run_post_activation, hub, names, unavailable):
    hub.unavailable_clusters.update(unavailable)
    run = run_post_activation(hub, names=names)
    assert run.completed.returncode != 0
    assert "Post activation verification failed" in run.output
    assert run.journal == COMPLETED


def test_a_post_activation_waiver_substitutes_only_for_the_name_check(run_post_activation, hub):
    hub.managed_clusters.append("cluster-c")  # the count floor of two still holds
    run = run_post_activation(hub, names=("cluster-a", "cluster-b"), waiver=_REQUEST)
    assert run.completed.returncode == 0, run.output
    journal = run.journal
    assert {key: journal["waiver"][key] for key in _REQUEST} == _REQUEST
    assert journal["waiver"]["flag"] == "acm_switchover_operation.skip_managed_cluster_expectations"
    assert journal["waiver"]["outcome"] == "waived"
    assert journal["post_activation"]["names_verified_at"] is None
    assert journal["post_activation"]["completed_at"]


def test_a_waiver_never_lifts_readiness(run_post_activation, hub):
    hub.managed_clusters.append("cluster-c")
    hub.unavailable_clusters.add("cluster-a")
    run = run_post_activation(hub, names=("cluster-a", "cluster-b"), waiver=_REQUEST)
    assert run.completed.returncode != 0
    assert "Post activation verification failed: cluster-a, managed-cluster-status-timeout" in run.output
    assert run.journal["post_activation"] == COMPLETED["post_activation"]


def test_an_executing_run_without_a_journal_refuses_before_any_inventory_read(run_post_activation, hub):
    run = run_post_activation(hub, journal=None)
    assert run.completed.returncode != 0
    assert "Migration evidence refused (journal_required:" in run.output
    assert run.mc_reads == 0
    assert run.journal is None


@pytest.mark.parametrize("mode", ["execute", "validate", "check"])
def test_a_changed_controller_lane_refuses_before_any_evidence(run_post_activation, hub, mode):
    """#422 (amendment 2026-12-01 section 4.2 rule 2): a journal frozen on ACM 2.14 refuses on a
    destination now on 2.15 before any ManagedCluster read or evidence write, as the Python CLI does,
    in validate and native check mode too (operator decision 3). dry_run ends this phase before its
    evidence inputs and reads nothing."""
    hub.version = "2.15.1"
    run = run_post_activation(hub, mode="execute" if mode == "check" else mode, check=mode == "check")
    assert run.completed.returncode != 0
    assert "(controller_lane_changed)" in run.output
    assert hub.writes == []
    assert run.mc_reads == 0
    assert run.journal == COMPLETED
    if mode != "execute":
        assert run.after == run.before


def test_an_unreadable_destination_refuses_as_a_read_failure_before_any_evidence(run_post_activation, hub):
    """#422 review: with a recorded journal, a failed destination MultiClusterHub read refuses as the
    read failure, never as a lane change and never by going on, before any ManagedCluster read."""
    hub.failures[("GET", _MCH_LIST)] = 503
    run = run_post_activation(hub)
    assert run.completed.returncode != 0
    assert "MultiClusterHub read failed" in run.output
    assert "controller_lane_changed" not in run.output
    assert hub.writes == []
    assert run.mc_reads == 0
    assert run.journal == COMPLETED


def test_resume_revalidates_and_keeps_the_recorded_evidence(run_post_activation, hub):
    run = run_post_activation(hub, journal=RECORDED)
    assert run.completed.returncode == 0, run.output
    assert run.journal == RECORDED
    assert run.mc_reads >= 1


def test_a_failed_revalidation_keeps_the_recorded_evidence(run_post_activation, hub):
    run = run_post_activation(hub, journal=RECORDED, names=("cluster-a", "cluster-b"))
    assert run.completed.returncode != 0
    assert run.journal == RECORDED


def test_check_mode_reads_but_journals_nothing(run_post_activation, hub):
    run = run_post_activation(hub, check=True)
    assert run.completed.returncode == 0, run.output
    assert run.after == run.before
    assert hub.writes == []


def test_a_later_cleanup_failure_leaves_completion_absent(run_post_activation, hub):
    # The fake hub refuses the annotation removal, so the stale annotation stays and cleanup fails.
    hub.annotated_clusters.add("cluster-a")
    run = run_post_activation(hub)
    assert run.completed.returncode != 0
    post = run.journal["post_activation"]
    assert post["names_verified_at"] and post["completed_at"] is None
    assert (run.checkpoint["phase"], run.checkpoint["phase_status"]) == ("post_activation", "fail")


def test_a_direct_validate_entry_writes_nothing(run_post_activation, hub):
    """Task 8 round-2 finding 1: validate previews like a dry run; the stale annotation stays."""
    hub.annotated_clusters.add("cluster-a")
    run = run_post_activation(hub, mode="validate")
    assert run.completed.returncode == 0, run.output
    assert hub.writes == []
    assert run.after == run.before


# -- Task 9 review findings B2, B3 and W1 --------------------------------------------------------


@pytest.mark.parametrize("journal", [COMPLETED, PRE_COMPLETION], ids=["post-evidence-null", "restore-not-completed"])
def test_b2_a_completed_phase_marker_without_its_evidence_is_refused(run_post_activation, hub, journal):
    run = run_post_activation(hub, journal=journal, post_activation_done=True)
    assert run.completed.returncode != 0
    code = "post_activation_not_completed" if journal is COMPLETED else "restore_not_completed"
    assert f"Migration evidence refused ({code}:" in run.output
    assert run.mc_reads == 0
    assert run.journal == journal


def test_b2_a_completed_phase_marker_with_its_evidence_is_honoured(run_post_activation, hub):
    run = run_post_activation(hub, journal=RECORDED, post_activation_done=True)
    assert run.completed.returncode == 0, run.output
    assert run.mc_reads == 0
    assert run.after == run.before


def test_b3_klusterlet_candidates_come_from_the_accepted_poll_inventory(run_post_activation, hub):
    # Discovery sees only local-cluster; the readiness poll then sees cluster-a.
    hub.managed_cluster_reads.append([])
    run = run_post_activation(hub)
    assert run.completed.returncode == 0, run.output
    assert '"msg": "MC_INFO=cluster-a,local-cluster"' in run.output


def test_w1_the_readiness_wait_stops_at_the_first_ready_poll(run_post_activation, hub):
    run = run_post_activation(hub, extra={"_acm_mc_readiness_poll_delays": [0, 0, 0, 0]})
    assert run.completed.returncode == 0, run.output
    # Discovery, one readiness poll, and the cleanup read before and after.
    assert run.mc_reads == 4


def _invalid_journal(invalid, base):
    """The malformed journal, or `base` with the controller_contract another minor's (2.14 -> active_2_17)."""
    if invalid == "malformed_journal":
        return {"schema_version": 9}
    journal = copy.deepcopy(base)
    journal["restore"]["controller_contract"] = "active_2_17"
    return journal


@pytest.mark.parametrize("invalid", ["malformed_journal", "controller_contract_mismatch"])
@pytest.mark.parametrize("mode", ["dry_run", "check", "execute"])
def test_an_invalid_recorded_journal_is_refused_in_every_mode(run_post_activation, hub, mode, invalid):
    """As the Python CLI's dry run, a preview never reports an invalid journal as skipped."""
    journal = _invalid_journal(invalid, COMPLETED)
    run = run_post_activation(hub, journal=journal, mode="execute" if mode == "check" else mode, check=mode == "check")
    assert run.completed.returncode != 0
    assert f"The recorded migration journal is invalid and blocks post-activation: {invalid}:" in run.output
    assert hub.writes == []
    assert run.journal == journal
    if mode != "execute":
        assert run.after == run.before
        assert run.unwritten  # the preview fail transition writes nothing


def test_a_dry_run_with_a_valid_journal_still_previews(run_post_activation, hub):
    run = run_post_activation(hub, mode="dry_run")
    assert run.completed.returncode == 0, run.output
    assert hub.writes == []
    assert run.after == run.before


@pytest.mark.parametrize("invalid", ["malformed_journal", "controller_contract_mismatch"])
@pytest.mark.parametrize("preview", ["dry_run", "check"])
def test_a_completed_phase_preview_refuses_an_invalid_recorded_journal(run_post_activation, hub, preview, invalid):
    """The skipped completed phase still refuses an invalid journal, as the Python CLI's resume does."""
    run = run_post_activation(
        hub,
        journal=_invalid_journal(invalid, RECORDED),
        post_activation_done=True,
        mode="dry_run" if preview == "dry_run" else "execute",
        check=preview == "check",
    )
    assert run.completed.returncode != 0
    assert f"The recorded migration journal is invalid and blocks post-activation: {invalid}:" in run.output
    assert hub.writes == []
    assert run.after == run.before
    assert run.unwritten


@pytest.mark.parametrize("status_override", [None, {"conditions": None}], ids=["null-status", "null-conditions"])
def test_null_managed_cluster_status_or_conditions_fails_cleanly_without_crashing(
    run_post_activation,
    hub,
    status_override,
):
    """#464: acm_managedcluster_status must not traceback on null status or conditions during soft-fail polling."""
    hub.managed_cluster_status_overrides["cluster-a"] = status_override
    run = run_post_activation(hub)
    assert run.completed.returncode != 0
    assert "Post activation verification failed" in run.output
    assert "MODULE FAILURE" not in run.output
    assert "TypeError" not in run.output
    assert "AttributeError" not in run.output
    assert hub.writes == []
    assert run.journal == COMPLETED


def test_unready_managed_clusters_abort_before_cleanup_and_observability(run_post_activation, hub):
    """#465: Post-activation failure without remediation must not mutate annotations or wait on Observability."""
    hub.unavailable_clusters.add("cluster-a")
    hub.annotated_clusters.add("cluster-a")
    run = run_post_activation(
        hub,
        extra={
            "acm_switchover_secondary_has_observability": True,
        },
    )
    assert run.completed.returncode != 0
    assert "Post activation verification failed" in run.output
    assert hub.writes == []
    assert run.mc_reads == 2
    assert not [
        req
        for req in hub.requests
        if "open-cluster-management-observability" in req["path"] or "/apis/apps/v1" in req["path"]
    ]
    assert run.journal == COMPLETED
