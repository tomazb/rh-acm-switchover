"""Direct role entry guards (docs/variable-reference.md) at runtime.

Including activation, post_activation or finalization without the playbook's preflight
still proves the operator inputs, the waiver's expected names and, for an executing
activation, the checkpoint that carries the migration journal, before any cluster
request beyond the read-only identity proof (#681: activation and post_activation read
each hub's kube-system UID first when the checkpoint is enabled) is made.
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
from ansible_collections.tomazb.acm_switchover.tests.integration.r3_02_fake_api import FakeR302API
from ansible_collections.tomazb.acm_switchover.tests.settings_payloads import with_complete_settings

WAIVER = {"actor": "operator@example.com", "reason": "stale inventory", "request_id": None}
IDENTITY_PATH = "/api/v1/namespaces/kube-system"
# The API discovery the Kubernetes client performs before the identity read.
DISCOVERY = {"/api", "/apis", "/version", "/api/v1"}


def _assert_only_the_identity_proof(requests: list[dict], role: str, kwargs: dict) -> None:
    """Exactly the read-only identity proof, one kube-system read per bound hub, and nothing else.

    finalization proves identity only after its input guard, and a disabled checkpoint has no
    recorded identity to prove, so those entries make no request at all.
    """
    if role == "finalization" or kwargs.get("checkpoint") is False:
        assert requests == []
        return
    hubs = 1 if kwargs.get("restore_only") else 2
    assert [request for request in requests if request["path"] == IDENTITY_PATH] == [
        {"method": "GET", "path": IDENTITY_PATH}
    ] * hubs
    assert [request for request in requests if request["path"] not in {IDENTITY_PATH, *DISCOVERY}] == []


def _beyond_identity_proof(requests: list[dict]) -> list[dict]:
    """The requests left once the direct entry's read-only identity proof is set aside."""
    return [request for request in requests if request["path"] not in {IDENTITY_PATH, *DISCOVERY}]


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[5]


def _identity(restore_only: bool) -> dict:
    return {
        "primary_context": "" if restore_only else "primary-hub",
        "secondary_context": "secondary-hub",
        "primary_cluster_uid": "" if restore_only else "uid-primary",
        "secondary_cluster_uid": "uid-secondary",
        "method": "full" if restore_only else "passive",
        "activation_method": "patch",
        "restore_only": restore_only,
        "old_hub_action": "none" if restore_only else "secondary",
        "collection_version": "",
    }


def _run_role(
    tmp_path, role, *, restore_only=False, waiver_scope=None, recorded_names=(), checkpoint=True, check=False
):
    # #681: each hub serves the kube-system UID the checkpoint identity is bound to.
    api = FakeR302API(cluster_uid="uid-secondary")
    primary_api = FakeR302API(cluster_uid="uid-primary")
    try:
        kubeconfig = tmp_path / "secondary.kubeconfig"
        write_kubeconfig(kubeconfig, context="secondary-hub", server=api.url, token="fixture-token")
        primary_kubeconfig = tmp_path / "primary.kubeconfig"
        write_kubeconfig(primary_kubeconfig, context="primary-hub", server=primary_api.url, token="fixture-token")
        checkpoint_path = tmp_path / "checkpoint.json"
        phases = ["preflight"] if restore_only else ["preflight", "primary_prep"]
        phases += {
            "activation": [],
            "post_activation": ["activation"],
            "finalization": ["activation", "post_activation"],
        }[role]
        checkpoint_path.write_text(
            json.dumps(
                {
                    "schema_version": "2.0",
                    "phase": phases[-1],
                    "phase_status": "pass",
                    "completed_phases": phases,
                    "operational_data": (
                        {}
                        if recorded_names is None
                        else {
                            "expected_managed_cluster_names": list(recorded_names),
                            "expected_managed_cluster_count": len(recorded_names),
                        }
                    ),
                    "operation_identity": _identity(restore_only),
                    "errors": [],
                    "report_refs": [],
                }
            ),
            encoding="utf-8",
        )
        operation = {
            "restore_only": restore_only,
            "method": "full" if restore_only else "passive",
            "old_hub_action": "none" if restore_only else "secondary",
            "activation_method": "patch",
        }
        if waiver_scope is not None:
            operation["skip_managed_cluster_expectations"] = True
            operation["managed_cluster_expectation_waiver"] = dict(WAIVER, scope=waiver_scope)
        variables = {
            "acm_switchover_hubs": {
                "primary": {
                    "context": "" if restore_only else "primary-hub",
                    "kubeconfig": "" if restore_only else str(primary_kubeconfig),
                },
                "secondary": {"context": "secondary-hub", "kubeconfig": str(kubeconfig)},
            },
            "acm_switchover_operation": operation,
            "acm_switchover_execution": {
                "mode": "execute",
                "report_dir": str(tmp_path / "artifacts"),
                "checkpoint": {"enabled": checkpoint, "backend": "file", "path": str(checkpoint_path)},
            },
        }
        # A supplied settings dictionary must carry every documented key (#630).
        variables = with_complete_settings(variables)
        playbook = tmp_path / "direct-role.yml"
        playbook.write_text(
            yaml.safe_dump(
                [
                    {
                        "hosts": "localhost",
                        "connection": "local",
                        "gather_facts": False,
                        "vars": variables,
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
        completed = subprocess.run(
            ["ansible-playbook", str(playbook), "-i", "localhost,"] + (["--check"] if check else []),
            cwd=_repo_root(),
            capture_output=True,
            text=True,
            check=False,
            env=_ansible_env(_repo_root(), tmp_path),
            timeout=300,
        )
        return completed, primary_api.requests + api.requests
    finally:
        api.close()
        primary_api.close()


def _output(completed) -> str:
    return completed.stdout + completed.stderr


@pytest.mark.parametrize(
    "role, kwargs, message",
    [
        (
            "activation",
            {"restore_only": True, "waiver_scope": "activation"},
            "waiver_expected_names_empty: restore_only records no expected ManagedCluster name",
        ),
        (
            "post_activation",
            {"restore_only": True, "waiver_scope": "post_activation", "recorded_names": ["a"]},
            "waiver_expected_names_empty: restore_only records no expected ManagedCluster name",
        ),
        ("activation", {"waiver_scope": "both"}, "waiver_expected_names_empty: skip_managed_cluster_expectations"),
        ("activation", {"checkpoint": False}, "Activation records its migration evidence in the checkpoint"),
        (
            "post_activation",
            {"waiver_scope": "post_activation"},
            "waiver_expected_names_empty: skip_managed_cluster_expectations",
        ),
        (
            "finalization",
            {"waiver_scope": "activation", "recorded_names": []},
            "waiver_expected_names_empty: skip_managed_cluster_expectations",
        ),
    ],
    ids=[
        "restore-only-activation-waiver",
        "restore-only-post-activation-waiver",
        "waiver-without-names",
        "checkpoint-disabled",
        "post-activation",
        "finalization",
    ],
)
def test_a_direct_role_entry_refuses_before_any_cluster_request(tmp_path, role, kwargs, message):
    completed, requests = _run_role(tmp_path, role, **kwargs)
    output = _output(completed)
    assert completed.returncode != 0, output
    assert message in output
    _assert_only_the_identity_proof(requests, role, kwargs)


@pytest.mark.parametrize(
    "kwargs",
    [{"restore_only": True}, {"waiver_scope": "post_activation", "recorded_names": ["a"]}],
    ids=["restore-only-without-waiver", "names-to-waive"],
)
def test_a_valid_direct_activation_entry_passes_its_guard(tmp_path, kwargs):
    completed, requests = _run_role(tmp_path, "activation", **kwargs)
    output = _output(completed)
    assert "Refuse invalid operator inputs before any role work] ***\nskipping" in output
    assert "waiver_expected_names_empty" not in output
    assert "Activation records its migration evidence" not in output
    # Past the guard, activation reaches its first read of the destination hub.
    assert "Discover secondary hub resources" in output
    assert _beyond_identity_proof(requests)


@pytest.mark.parametrize("role", ["activation", "post_activation"])
def test_a_direct_entry_without_a_recorded_expectation_is_refused(tmp_path, role):
    """Review finding 3: nothing recorded and no explicit minimum, so the check is never skipped."""
    completed, requests = _run_role(tmp_path, role, recorded_names=None)
    output = _output(completed)
    assert completed.returncode != 0, output
    assert "No managed-cluster expectation is recorded in the checkpoint" in output
    _assert_only_the_identity_proof(requests, role, {})


def test_a_check_mode_direct_entry_without_a_recorded_expectation_is_not_refused(tmp_path):
    """A preview performs no ManagedCluster check, so the missing expectation does not refuse it."""
    completed, _requests = _run_role(tmp_path, "activation", recorded_names=None, check=True)
    output = _output(completed)
    assert "Refuse a direct role entry without a recorded ManagedCluster expectation] ***\nskipping" in output
    assert "No managed-cluster expectation is recorded in the checkpoint" not in output


def _completed_post_activation_journal() -> dict:
    path = _repo_root() / "tests" / "fixtures" / "r4_04_migration_evidence_vectors.json"
    cases = json.loads(path.read_text(encoding="utf-8"))["cases"]
    return copy.deepcopy(
        next(case for case in cases if case["id"] == "post-activation-journal-completed")["input"]["journal"]
    )


def _run_direct_obs_role(
    tmp_path: Path,
    *,
    role: str,
    primary_hub,
    secondary_hub,
    completed_phases: list[str],
    primary_has_observability: bool,
    secondary_has_observability: bool,
    skip_observability_checks: bool = False,
    extra_vars: dict | None = None,
    journal: dict | None = None,
):
    primary_kubeconfig = tmp_path / "primary.kubeconfig"
    secondary_kubeconfig = tmp_path / "secondary.kubeconfig"
    write_kubeconfig(primary_kubeconfig, context="primary-hub", server=primary_hub.url, token="fixture-token")
    write_kubeconfig(secondary_kubeconfig, context="secondary-hub", server=secondary_hub.url, token="fixture-token")
    checkpoint_path = tmp_path / "checkpoint.json"
    operational_data: dict = {
        "expected_managed_cluster_names": ["cluster-a"],
        "expected_managed_cluster_count": 1,
        "primary_has_observability": primary_has_observability,
        "secondary_has_observability": secondary_has_observability,
    }
    if journal is not None:
        operational_data["migration_backups"] = journal
    checkpoint_path.write_text(
        json.dumps(
            {
                "schema_version": "2.0",
                "phase": completed_phases[-1],
                "phase_status": "pass",
                "completed_phases": completed_phases,
                "operational_data": operational_data,
                "operation_identity": _identity(False),
                "errors": [],
                "report_refs": [],
            }
        ),
        encoding="utf-8",
    )
    variables = {
        "acm_switchover_hubs": {
            "primary": {"context": "primary-hub", "kubeconfig": str(primary_kubeconfig)},
            "secondary": {"context": "secondary-hub", "kubeconfig": str(secondary_kubeconfig)},
        },
        "acm_switchover_operation": {
            "restore_only": False,
            "method": "passive",
            "old_hub_action": "secondary",
            "activation_method": "patch",
        },
        "acm_switchover_execution": {
            "mode": "execute",
            "report_dir": str(tmp_path / "artifacts"),
            "checkpoint": {"enabled": True, "backend": "file", "path": str(checkpoint_path)},
        },
        "acm_switchover_features": {
            "manage_auto_import_strategy": False,
            "skip_rbac_validation": True,
            "skip_observability_checks": skip_observability_checks,
            "argocd": {"manage": False},
        },
        "_acm_mc_reconcile_pause_seconds": 0,
        "_acm_mc_readiness_poll_delays": [0],
        **(extra_vars or {}),
    }
    # #517: the reconcile and readiness knobs reach the role entry as play vars.
    play_vars, extra_vars = split_reserved_vars(variables)
    playbook = tmp_path / f"direct-{role}.yml"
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
                            "name": f"Enter {role} directly",
                            "ansible.builtin.include_role": {"name": f"tomazb.acm_switchover.{role}"},
                        }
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
    vars_file.write_text(json.dumps(extra_vars), encoding="utf-8")
    return subprocess.run(
        ["ansible-playbook", str(playbook), "-i", "localhost,", "-e", f"@{vars_file}"],
        cwd=_repo_root(),
        capture_output=True,
        text=True,
        check=False,
        env=_ansible_env(_repo_root(), tmp_path),
        timeout=300,
    )


OBSERVATORIUM_DEPLOYMENT_PATH = (
    "/apis/apps/v1/namespaces/open-cluster-management-observability/deployments/observability-observatorium-api"
)


def test_direct_post_activation_entry_restores_secondary_observability_from_checkpoint(tmp_path):
    """#456: direct post_activation entry restores secondary_has_observability from checkpoint."""
    hub = FakeMigrationHub(
        cluster_uid="uid-secondary",
        version="2.14.3",
        managed_clusters=["cluster-a"],
        advertise_apps_v1=True,
    )
    hub.failures[("GET", OBSERVATORIUM_DEPLOYMENT_PATH)] = 500
    primary = FakeMigrationHub(cluster_uid="uid-primary")
    try:
        completed = _run_direct_obs_role(
            tmp_path,
            role="post_activation",
            primary_hub=primary,
            secondary_hub=hub,
            completed_phases=["preflight", "primary_prep", "activation"],
            primary_has_observability=False,
            secondary_has_observability=True,
            journal=_completed_post_activation_journal(),
        )
        hub_requests = list(hub.requests)
    finally:
        hub.close()
        primary.close()

    output = _output(completed)
    assert completed.returncode != 0
    assert "Read the Observability workloads on the secondary hub" in output
    assert any(req["path"] == OBSERVATORIUM_DEPLOYMENT_PATH for req in hub_requests)


@pytest.mark.parametrize(
    ("skip_obs", "extra_vars"),
    [
        (False, {"acm_switchover_secondary_has_observability": False}),
        (True, {}),
    ],
    ids=["explicit-override-false", "skip-observability-checks"],
)
def test_direct_post_activation_entry_honors_caller_override_and_skip_flag(tmp_path, skip_obs, extra_vars):
    """#456: explicit caller override or skip_observability_checks suppresses checkpoint restoration."""
    hub = FakeMigrationHub(
        cluster_uid="uid-secondary",
        version="2.14.3",
        managed_clusters=["cluster-a"],
        advertise_apps_v1=True,
    )
    hub.failures[("GET", OBSERVATORIUM_DEPLOYMENT_PATH)] = 500
    primary = FakeMigrationHub(cluster_uid="uid-primary")
    try:
        completed = _run_direct_obs_role(
            tmp_path,
            role="post_activation",
            primary_hub=primary,
            secondary_hub=hub,
            completed_phases=["preflight", "primary_prep", "activation"],
            primary_has_observability=False,
            secondary_has_observability=True,
            skip_observability_checks=skip_obs,
            extra_vars=extra_vars,
            journal=_completed_post_activation_journal(),
        )
        hub_requests = list(hub.requests)
    finally:
        hub.close()
        primary.close()

    output = _output(completed)
    assert completed.returncode == 0, output
    assert "Read the Observability workloads on the secondary hub" not in output
    assert not any(req["path"] == OBSERVATORIUM_DEPLOYMENT_PATH for req in hub_requests)


def test_direct_primary_prep_entry_restores_primary_observability_from_checkpoint(tmp_path):
    """#456 + #755: direct primary_prep entry restores primary_has_observability and reads compactor by named GET."""
    primary = FakeR302API(
        backup_schedules=[],
        multiclusterhub_version="2.14.3",
        serve_compactor_statefulset=False,
        compactor_statefulset_name="observability-thanos-compact",
        statefulset_list_status=403,
        statefulset_verbs=("get", "patch"),
        cluster_uid="uid-primary",
    )
    secondary = FakeMigrationHub(cluster_uid="uid-secondary", version="2.14.3")
    try:
        completed = _run_direct_obs_role(
            tmp_path,
            role="primary_prep",
            primary_hub=primary,
            secondary_hub=secondary,
            completed_phases=["preflight"],
            primary_has_observability=True,
            secondary_has_observability=False,
        )
        primary_requests = list(primary.requests)
    finally:
        primary.close()
        secondary.close()

    output = _output(completed)
    assert completed.returncode != 0
    assert "Thanos compactor StatefulSet was not found" in output
    assert any(
        req["method"] == "GET"
        and req["path"]
        == "/apis/apps/v1/namespaces/open-cluster-management-observability/statefulsets/observability-thanos-compact"
        for req in primary_requests
    ), primary_requests
    assert not any(
        req["method"] == "GET"
        and req["path"] == "/apis/apps/v1/namespaces/open-cluster-management-observability/statefulsets"
        for req in primary_requests
    ), primary_requests


@pytest.mark.parametrize(
    ("skip_obs", "extra_vars"),
    [
        (False, {"acm_switchover_primary_has_observability": False}),
        (True, {}),
    ],
    ids=["explicit-override-false", "skip-observability-checks"],
)
def test_direct_primary_prep_entry_honors_caller_override_and_skip_flag(tmp_path, skip_obs, extra_vars):
    """#456 + #755: explicit caller override or skip_observability_checks skips compactor discovery and scaling."""
    primary = FakeR302API(
        backup_schedules=[],
        multiclusterhub_version="2.14.3",
        serve_compactor_statefulset=False,
        compactor_statefulset_name="observability-thanos-compact",
        statefulset_list_status=403,
        statefulset_verbs=("get", "patch"),
        cluster_uid="uid-primary",
    )
    secondary = FakeMigrationHub(cluster_uid="uid-secondary", version="2.14.3")
    try:
        completed = _run_direct_obs_role(
            tmp_path,
            role="primary_prep",
            primary_hub=primary,
            secondary_hub=secondary,
            completed_phases=["preflight"],
            primary_has_observability=True,
            secondary_has_observability=False,
            skip_observability_checks=skip_obs,
            extra_vars=extra_vars,
        )
        primary_requests = list(primary.requests)
    finally:
        primary.close()
        secondary.close()

    output = _output(completed)
    assert completed.returncode == 0, output
    assert "Thanos compactor StatefulSet was not found" not in output
    assert not any("statefulsets" in req["path"] for req in primary_requests), primary_requests


# --- #517 case 1: primary preparation proves its own discovery, pause and completion ----

ADMISSION_REFUSAL = "ACM517_RESERVED_EXTRA_VARS"
PROOF_REFUSAL = "ACM517_INTERNAL_PROOF"
PRIMARY_PREP = "tomazb.acm_switchover.primary_prep"
SCHEDULE_PATH = (
    "/apis/cluster.open-cluster-management.io/v1beta1/namespaces/open-cluster-management-backup/backupschedules"
)


def _schedule(name: str = "acm-schedule", *, paused: bool = False) -> dict:
    return {
        "apiVersion": "cluster.open-cluster-management.io/v1beta1",
        "kind": "BackupSchedule",
        "metadata": {
            "name": name,
            "namespace": "open-cluster-management-backup",
            "uid": f"uid-{name}",
            "resourceVersion": "7",
            "labels": {"app": "acm-517"},
        },
        "spec": {"veleroSchedule": "0 */1 * * *", "veleroTtl": "120h", "paused": paused},
    }


class PrimaryPrepRun:
    def __init__(self, completed, primary, before, checkpoint_path):
        self.completed = completed
        self.primary = primary
        self.before = before
        self.after = checkpoint_path.read_bytes() if checkpoint_path.exists() else None

    @property
    def output(self) -> str:
        return self.completed.stdout + self.completed.stderr

    @property
    def checkpoint(self) -> dict:
        return json.loads(self.after or b"{}")

    @property
    def schedule_patches(self) -> list[dict]:
        return [r for r in self.primary.writes if r["method"] == "PATCH" and r["path"].startswith(SCHEDULE_PATH)]

    @property
    def schedule_reads(self) -> list[dict]:
        return [r for r in self.primary.requests if r["method"] == "GET" and r["path"] == SCHEDULE_PATH]


def _run_primary_prep(
    tmp_path: Path,
    *,
    schedules: list[dict] | None = None,
    mode: str = "execute",
    check: bool = False,
    checkpoint_enabled: bool = True,
    completed_phases: tuple[str, ...] = ("preflight",),
    tasks: list[dict] | None = None,
    extra_plays: tuple[list[dict], ...] = (),
    injected: dict | None = None,
    public_extra: dict | None = None,
    start_at: str | None = None,
    acm_version: str = "2.14.3",
    argocd_manage: bool = False,
    recorded_run_id: str | None = None,
    collections: Path | None = None,
    environ: dict[str, str] | None = None,
) -> PrimaryPrepRun:
    """Run primary_prep against the loopback primary and secondary hubs.

    ``tasks`` replaces the default role include; ``extra_plays`` follow as later plays of
    the same playbook. ``injected`` is passed as real extra vars (intentional negatives).
    ``collections`` runs the role from an installed collection archive instead of the checkout.
    """
    primary = FakeR302API(
        backup_schedules=[_schedule()] if schedules is None else schedules,
        multiclusterhub_version=acm_version,
        serve_compactor_statefulset=False,
        cluster_uid="uid-primary",
    )
    secondary = FakeMigrationHub(cluster_uid="uid-secondary", version=acm_version)
    try:
        primary_kubeconfig = tmp_path / "primary.kubeconfig"
        secondary_kubeconfig = tmp_path / "secondary.kubeconfig"
        write_kubeconfig(primary_kubeconfig, context="primary-hub", server=primary.url, token="fixture-token")
        write_kubeconfig(secondary_kubeconfig, context="secondary-hub", server=secondary.url, token="fixture-token")
        checkpoint_path = tmp_path / "checkpoint.json"
        checkpoint_path.write_text(
            json.dumps(
                {
                    "schema_version": "2.0",
                    "phase": completed_phases[-1],
                    "phase_status": "pass",
                    "completed_phases": list(completed_phases),
                    "operational_data": {
                        "expected_managed_cluster_names": ["cluster-a"],
                        "expected_managed_cluster_count": 1,
                        "primary_has_observability": False,
                        "secondary_has_observability": False,
                        **({"argocd_run_id": recorded_run_id} if recorded_run_id else {}),
                    },
                    "operation_identity": _identity(False),
                    "errors": [],
                    "report_refs": [],
                }
            ),
            encoding="utf-8",
        )
        before = checkpoint_path.read_bytes()
        variables = {
            "acm_switchover_hubs": {
                "primary": {"context": "primary-hub", "kubeconfig": str(primary_kubeconfig)},
                "secondary": {"context": "secondary-hub", "kubeconfig": str(secondary_kubeconfig)},
            },
            "acm_switchover_operation": {
                "restore_only": False,
                "method": "passive",
                "old_hub_action": "secondary",
                "activation_method": "patch",
            },
            "acm_switchover_execution": {
                "mode": mode,
                "report_dir": str(tmp_path / "artifacts"),
                "checkpoint": {"enabled": checkpoint_enabled, "backend": "file", "path": str(checkpoint_path)},
            },
            "acm_switchover_features": {
                "manage_auto_import_strategy": False,
                "skip_rbac_validation": True,
                "skip_observability_checks": True,
                "argocd": {"manage": argocd_manage},
            },
            **(public_extra or {}),
        }
        default_tasks = [{"name": "Enter primary_prep", "ansible.builtin.include_role": {"name": PRIMARY_PREP}}]
        plays = [tasks or default_tasks, *extra_plays]
        playbook = tmp_path / "primary-prep.yml"
        playbook.write_text(
            yaml.safe_dump(
                [
                    {"hosts": "localhost", "connection": "local", "gather_facts": False, "tasks": play_tasks}
                    for play_tasks in plays
                ],
                sort_keys=False,
            ),
            encoding="utf-8",
        )
        vars_file = tmp_path / "vars.yml"
        # A supplied settings dictionary must carry every documented key (#630).
        vars_file.write_text(json.dumps({**with_complete_settings(variables), **(injected or {})}), encoding="utf-8")
        command = ["ansible-playbook", str(playbook), "-i", "localhost,", "-e", f"@{vars_file}"]
        if check:
            command.append("--check")
        if start_at:
            command.extend(["--start-at-task", start_at])
        env = _ansible_env(_repo_root(), tmp_path)
        cwd = _repo_root()
        if collections is not None:
            env["ANSIBLE_COLLECTIONS_PATH"] = f"{collections}:{Path('~/.ansible/collections').expanduser()}"
            # Only the compatibility shim stays importable; the checkout's ansible_collections does not.
            env["PYTHONPATH"] = env["PYTHONPATH"].split(":")[0]
            cwd = tmp_path
        env.update(environ or {})
        completed = subprocess.run(command, cwd=cwd, capture_output=True, text=True, check=False, env=env, timeout=300)
        return PrimaryPrepRun(completed, primary, before, checkpoint_path)
    finally:
        primary.close()
        secondary.close()


def _failed_task(output: str) -> str | None:
    """The name of the first task that failed, as the default callback banners it."""
    task = None
    for line in output.splitlines():
        if line.startswith("TASK ["):
            task = line[len("TASK [") : line.rindex("]")].split(" : ", 1)[-1]
        elif line.startswith("fatal: "):
            return task
    return None


def _assert_refused(run: PrimaryPrepRun, code: str, at: str | None = None) -> None:
    assert run.completed.returncode != 0, run.output
    assert code in run.output, run.output
    if at is not None:
        assert _failed_task(run.output) == at, run.output
    assert run.schedule_patches == []
    assert run.after == run.before, "a refusal must leave the checkpoint byte-for-byte unchanged"


def test_primary_prep_pauses_the_one_live_schedule_and_records_its_body(tmp_path):
    """Rows 5, 10, 12: the normal workflow patches exactly the observed schedule and saves its body."""
    run = _run_primary_prep(tmp_path)
    assert run.completed.returncode == 0, run.output
    assert len(run.schedule_reads) == 1
    assert [r["path"] for r in run.schedule_patches] == [f"{SCHEDULE_PATH}/acm-schedule"]
    data = run.checkpoint
    assert data["completed_phases"][-1] == "primary_prep"
    saved = data["operational_data"]["saved_backup_schedule"]
    assert saved["metadata"]["name"] == "acm-schedule"
    assert saved["metadata"]["labels"] == {"app": "acm-517"}
    assert saved["spec"]["veleroSchedule"] == "0 */1 * * *"


@pytest.mark.parametrize(
    "schedules, expect",
    [([], "absent"), ([_schedule(paused=True)], "already-paused")],
    ids=["absent", "already-paused"],
)
def test_primary_prep_genuine_no_op_attests_and_passes(tmp_path, schedules, expect):
    """Rows 10, 11, 13: a real empty list or an already paused schedule is a proved no-op."""
    run = _run_primary_prep(tmp_path, schedules=schedules)
    assert run.completed.returncode == 0, run.output
    assert len(run.schedule_reads) == 1
    assert run.schedule_patches == []
    data = run.checkpoint
    assert data["completed_phases"][-1] == "primary_prep"
    if expect == "absent":
        assert "saved_backup_schedule" not in data["operational_data"]
    else:
        assert data["operational_data"]["saved_backup_schedule"]["metadata"]["name"] == "acm-schedule"


def test_primary_prep_unsupported_acm_keeps_its_operational_failure(tmp_path):
    """Row 11: the planner's own refusal stays an ordinary phase failure, recorded as before."""
    run = _run_primary_prep(tmp_path, acm_version="2.10.0")
    assert run.completed.returncode != 0, run.output
    assert ADMISSION_REFUSAL not in run.output and PROOF_REFUSAL not in run.output
    assert run.schedule_patches == []
    assert run.checkpoint["phase"] == "primary_prep"
    assert run.checkpoint["phase_status"] == "fail"


@pytest.mark.parametrize("checkpoint_enabled", [True, False], ids=["checkpoint", "checkpoint-disabled"])
@pytest.mark.parametrize(
    "injected",
    [
        {"_checkpoint_enter": {"skipped_phase": True, "facts": {}}},
        {"_acm_primary_prep_backup_schedules_live_info": {"resources": [], "R517": "sentinel"}},
        {"_acm_primary_prep_compactor_live_info": {"resources": []}},
        {"_acm_effective_compactor_info": {"resources": []}},
        {"acm_switchover_saved_backup_schedule": {"metadata": {"name": "forged-517"}}},
        {"_acm_primary_prep_inputs": {"backup_schedules": {"resources": []}}},
        {"_backup_patch_results": {"results": [], "changed": False}},
        {"_acm_effective_argocd": {"run_id": "forged-517"}},
        {"_acm_effective_operation": {"restore_only": False}},
        {"_acm_observability_resume_rules_applied": True},
    ],
    ids=[
        "skip",
        "schedule-read",
        "compactor-read",
        "effective-compactor",
        "saved-body",
        "inputs",
        "patches",
        "run-id",
        "operation",
        "observability-rules",
    ],
)
def test_primary_prep_refuses_reserved_extra_vars_before_any_read_or_write(tmp_path, checkpoint_enabled, injected):
    """Rows 2, 3, 9, 12, 13, 70: a substituted internal value is refused, never consumed."""
    run = _run_primary_prep(tmp_path, checkpoint_enabled=checkpoint_enabled, injected=injected)
    _assert_refused(
        run, ADMISSION_REFUSAL, at="Refuse a restore-only operation before any checkpoint action or hub read"
    )
    assert run.schedule_reads == []
    assert next(iter(injected)) in run.output


def test_primary_prep_genuine_completed_skip_reads_and_writes_nothing(tmp_path):
    """Row 3: a real completed checkpoint is the skip; it pauses nothing and passes nothing again."""
    run = _run_primary_prep(tmp_path, completed_phases=("preflight", "primary_prep"))
    assert run.completed.returncode == 0, run.output
    assert run.schedule_reads == []
    assert run.schedule_patches == []
    assert run.after == run.before


@pytest.mark.parametrize("mode", ["execute", "dry_run"])
def test_direct_discovery_entry_stays_read_only_and_usable(tmp_path, mode):
    """Rows 4, 9, 10: the read-only discovery file still runs alone and attests nothing."""
    tasks = [
        {
            "name": "Discover directly",
            "ansible.builtin.include_role": {"name": PRIMARY_PREP, "tasks_from": "discover_resources"},
        },
        {
            "name": "Report the direct discovery",
            "ansible.builtin.debug": {
                "msg": "ATTESTED={{ _acm_primary_prep_discovery.attested }} "
                "SCHEDULES={{ acm_primary_prep_backup_schedules_info.resources | map(attribute='metadata.name') | join(',') }}"
            },
        },
    ]
    run = _run_primary_prep(tmp_path, tasks=tasks, mode=mode)
    assert run.completed.returncode == 0, run.output
    assert "ATTESTED=False SCHEDULES=acm-schedule" in run.output
    assert len(run.schedule_reads) == 1
    assert run.primary.writes == []
    assert run.after == run.before


def test_direct_pause_entry_without_this_attempts_discovery_refuses(tmp_path):
    """Rows 5, 11, 13: a partial pause entry cannot plan, patch or report without its producer."""
    tasks = [
        {
            "name": "Discover directly",
            "ansible.builtin.include_role": {"name": PRIMARY_PREP, "tasks_from": "discover_resources"},
        },
        {
            "name": "Pause directly",
            "ansible.builtin.include_role": {"name": PRIMARY_PREP, "tasks_from": "pause_backups"},
        },
    ]
    run = _run_primary_prep(tmp_path, tasks=tasks)
    _assert_refused(run, PROOF_REFUSAL, at="Verify the primary_prep discovery of this attempt before planning")


def test_a_previous_plays_primary_prep_cannot_feed_a_later_partial_pause(tmp_path):
    """Rows 3, 5: leftovers of a completed earlier play on the same host attest nothing."""
    later = [
        {
            "name": "Pause directly in a later play",
            "ansible.builtin.include_role": {"name": PRIMARY_PREP, "tasks_from": "pause_backups"},
        }
    ]
    run = _run_primary_prep(tmp_path, extra_plays=(later,))
    assert run.completed.returncode != 0, run.output
    assert PROOF_REFUSAL in run.output
    assert len(run.schedule_patches) == 1, "only the first play's real pause may patch"


@pytest.mark.parametrize(
    "start_at",
    ["Verify the pause of this attempt before the primary_prep result", "Mark checkpoint phase completion"],
    ids=["result-publication", "phase-completion"],
)
def test_starting_at_publication_or_completion_without_current_proof_refuses(tmp_path, start_at):
    """Rows 6, 7, 8: no success result and no checkpoint write without this attempt's proof.

    ``--start-at-task`` reaches a role task only through a static role entry.
    """
    tasks = [{"name": "Enter primary_prep statically", "ansible.builtin.import_role": {"name": PRIMARY_PREP}}]
    run = _run_primary_prep(tmp_path, tasks=tasks, start_at=start_at)
    _assert_refused(run, PROOF_REFUSAL, at=start_at)
    assert run.schedule_reads == []


def test_starting_at_discovery_refuses_before_the_argocd_pause_that_follows_it(tmp_path):
    """The workflow's own discovery needs this attempt, so nothing after it runs without one."""
    tasks = [{"name": "Enter primary_prep statically", "ansible.builtin.import_role": {"name": PRIMARY_PREP}}]
    run = _run_primary_prep(
        tmp_path, tasks=tasks, start_at="Discover primary hub resources", argocd_manage=True, recorded_run_id="run-517"
    )
    _assert_refused(run, PROOF_REFUSAL, at="Attest the primary_prep discovery of this attempt")
    assert len(run.schedule_reads) == 1
    assert run.primary.writes == []


@pytest.mark.parametrize("check", [False, True])
def test_preview_and_native_check_keep_their_semantics(tmp_path, check):
    """Row 9: a preseeded preview fixture still serves dry_run; execute --check reads live."""
    if check:
        run = _run_primary_prep(tmp_path, check=True)
        assert run.completed.returncode == 0, run.output
        assert len(run.schedule_reads) == 1
        assert run.after == run.before
        return
    fixture = {
        "acm_primary_prep_mch_info": {"resources": [{"status": {"currentVersion": "2.14.3"}}]},
        "acm_primary_prep_backup_schedules_info": {"resources": [_schedule("fixture-schedule")]},
    }
    run = _run_primary_prep(tmp_path, mode="dry_run", public_extra=fixture)
    assert run.completed.returncode == 0, run.output
    assert run.schedule_reads == []
    assert run.primary.writes == []


@pytest.mark.parametrize("acm_version, status", [("2.14.3", "pass"), ("2.10.0", "fail")])
def test_primary_prep_writes_the_recovered_argocd_run_id_back_unchanged(tmp_path, acm_version, status):
    """Row 70: the run ID recovered from the checkpoint survives the pass and the failure record."""
    run = _run_primary_prep(tmp_path, argocd_manage=True, recorded_run_id="run-517-recovered", acm_version=acm_version)
    assert (run.completed.returncode == 0) is (status == "pass"), run.output
    assert run.checkpoint["phase_status"] == status
    assert run.checkpoint["operational_data"]["argocd_run_id"] == "run-517-recovered"


def test_a_refused_run_id_never_overwrites_the_recovered_one(tmp_path):
    """Row 70: a substituted Argo CD run ID is refused; the recorded one stays byte-for-byte."""
    run = _run_primary_prep(
        tmp_path,
        argocd_manage=True,
        recorded_run_id="run-517-recovered",
        injected={"_acm_effective_argocd": {"run_id": "forged-517"}},
    )
    _assert_refused(run, ADMISSION_REFUSAL)
    assert run.checkpoint["operational_data"]["argocd_run_id"] == "run-517-recovered"


@pytest.mark.parametrize(
    "injected",
    [
        {"_acm_primary_prep_mch_live_info": {"resources": [{"status": {"currentVersion": "2.14.3"}}]}},
        {"_acm_primary_prep_backup_schedules_live_info": {"resources": []}},
        {"acm_switchover_saved_backup_schedule": {"metadata": {"name": "forged-517"}}},
    ],
    ids=["mch-read", "schedule-read", "saved-body"],
)
def test_direct_discovery_refuses_reserved_extra_vars_before_any_read(tmp_path, injected):
    """Rows 4, 9, 10: the read-only discovery file admits first when entered directly too."""
    tasks = [
        {
            "name": "Discover directly",
            "ansible.builtin.include_role": {"name": PRIMARY_PREP, "tasks_from": "discover_resources"},
        }
    ]
    run = _run_primary_prep(tmp_path, tasks=tasks, injected=injected)
    _assert_refused(run, ADMISSION_REFUSAL, at="Read primary MultiClusterHub when not pre-seeded by tests")
    assert run.primary.requests == []


def test_starting_inside_the_phase_block_with_reserved_extra_vars_refuses_in_the_rescue_too(tmp_path):
    """Rows 6, 7: a task selected inside the block admits, and so does the rescue it fails into."""
    tasks = [{"name": "Enter primary_prep statically", "ansible.builtin.import_role": {"name": PRIMARY_PREP}}]
    run = _run_primary_prep(
        tmp_path,
        tasks=tasks,
        start_at="Publish primary_prep result contract",
        injected={"acm_switchover_primary_prep_result": {"status": "pass"}},
    )
    _assert_refused(run, ADMISSION_REFUSAL, at="Publish primary_prep result contract")
    assert "primary_prep : Re-raise a policy refusal before failure bookkeeping]" in run.output
    assert run.schedule_reads == []


def test_a_proof_refusal_reaches_the_enclosing_rescue_still_marked_as_a_refusal(tmp_path):
    """Row 7: the role rescue re-raises a proof refusal so the playbook's rescue can tell it
    from an operational failure (it carries no reserved key the outer rescue could see)."""
    tasks = [
        {
            "name": "Enclosing workflow",
            "block": [{"name": "Enter primary_prep statically", "ansible.builtin.import_role": {"name": PRIMARY_PREP}}],
            "rescue": [
                {
                    "name": "Enclosing rescue",
                    "ansible.builtin.debug": {
                        "msg": "OUTER={{ ansible_failed_result.acm_switchover_policy_refusal | default('LOST') }}"
                    },
                }
            ],
        }
    ]
    run = _run_primary_prep(
        tmp_path, tasks=tasks, start_at="Verify the pause of this attempt before the primary_prep result"
    )
    assert f'"msg": "OUTER={PROOF_REFUSAL}"' in run.output, run.output
    assert run.schedule_patches == []
    assert run.after == run.before


def test_the_packaged_role_binds_its_proofs_to_the_role_entry_and_play(tmp_path, installed_collection):
    """Rows 3, 5, 8: the attempt scope (process, play, role entry) holds in the installed archive:
    the full entry pauses and passes, a later play's partial pause refuses."""
    later = [
        {
            "name": "Pause directly in a later play",
            "ansible.builtin.include_role": {"name": PRIMARY_PREP, "tasks_from": "pause_backups"},
        }
    ]
    run = _run_primary_prep(tmp_path, extra_plays=(later,), collections=installed_collection)
    assert run.completed.returncode != 0, run.output
    assert _failed_task(run.output) == "Verify the primary_prep discovery of this attempt before planning"
    assert PROOF_REFUSAL in run.output
    assert [r["path"] for r in run.schedule_patches] == [f"{SCHEDULE_PATH}/acm-schedule"]
    assert run.checkpoint["completed_phases"][-1] == "primary_prep"
    assert run.checkpoint["operational_data"]["saved_backup_schedule"]["metadata"]["name"] == "acm-schedule"


@pytest.mark.parametrize(
    "injected, environ",
    [
        (None, {"ANSIBLE_INJECT_FACT_VARS": "False"}),
        ({"ansible_facts": {}}, {}),
        ({"ansible_facts": {}}, {"ANSIBLE_INJECT_FACT_VARS": "False"}),
    ],
    ids=["injection-off", "facts-replaced", "both"],
)
def test_the_proofs_need_no_fact_injection_and_no_ansible_facts(tmp_path, injected, environ):
    """The evidence travels in registered variables: neither setting reaches or replaces it."""
    later = [
        {
            "name": "Pause directly in a later play",
            "ansible.builtin.include_role": {"name": PRIMARY_PREP, "tasks_from": "pause_backups"},
        }
    ]
    run = _run_primary_prep(tmp_path, extra_plays=(later,), injected=injected, environ=environ)
    assert _failed_task(run.output) == "Verify the primary_prep discovery of this attempt before planning", run.output
    assert PROOF_REFUSAL in run.output
    assert len(run.schedule_patches) == 1, "the full entry pauses once; the later partial entry patches nothing"
    assert run.checkpoint["completed_phases"][-1] == "primary_prep"


def test_the_proofs_never_reach_a_persistent_fact_cache(tmp_path):
    """A later ansible-playbook process finds no evidence of an earlier one in the fact cache."""
    cache = tmp_path / "facts"
    environ = {
        "ANSIBLE_CACHE_PLUGIN": "ansible.builtin.jsonfile",
        "ANSIBLE_CACHE_PLUGIN_CONNECTION": str(cache),
        "ANSIBLE_GATHERING": "smart",
    }
    marker = [{"name": "Cache a fact", "ansible.builtin.set_fact": {"cached_517": True, "cacheable": True}}]
    run = _run_primary_prep(tmp_path, extra_plays=(marker,), environ=environ)
    assert run.completed.returncode == 0, run.output
    cached = "".join(path.read_text(encoding="utf-8") for path in cache.iterdir())
    assert "cached_517" in cached, "the cache under test must be in use"
    assert "primary_prep" not in cached

    second = tmp_path / "second"
    second.mkdir()
    direct = [
        {
            "name": "Pause directly in a later process",
            "ansible.builtin.include_role": {"name": PRIMARY_PREP, "tasks_from": "pause_backups"},
        }
    ]
    run = _run_primary_prep(second, tasks=direct, environ=environ)
    _assert_refused(run, PROOF_REFUSAL, at="Verify the primary_prep discovery of this attempt before planning")
