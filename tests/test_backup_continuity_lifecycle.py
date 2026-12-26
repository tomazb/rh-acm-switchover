"""Actual historical disk reload through CLI preparation, runners and outcomes.

Fixtures were generated with c197's actual LIST404 fault and real StepContext,
then consumed by059's real CLI adapter/runner. See the blob/hash/trace manifest.
Only API transport and the observation clock are replaced here.
"""

import copy
import hashlib
import json
import logging
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from kubernetes import client as k8s

import acm_switchover as cli
import lib.utils as state_module
import modules.backup_continuity as proof_module
import modules.finalization as finalization_module
from lib.cli_outcomes import run_operation_mode, run_operation_outcome
from lib.kube_client import KubeClient
from lib.run_record import RunRecord
from lib.utils import Phase, StateManager
from lib.workflow import pre_enable_cleanup_retry
from modules.backup_schedule import BackupScheduleManager
from tests.test_finalization_backup_strict import BackupTransport, Clock
from tests.test_finalization_backup_strict import backup as velero_backup
from tests.test_finalization_backup_strict import page

_ARGOCD_DISCOVERY_PATH = "/apis/argoproj.io/v1alpha1"
_BACKUP_CONTINUITY_STEPS = frozenset(
    {
        "enable_backup_schedule",
        "verify_backup_schedule_enabled",
        "fix_backup_collision",
        "verify_new_backups",
        "verify_backup_integrity",
    }
)
HISTORY = Path(__file__).parent / "fixtures/backup_continuity_history"
MANIFEST = json.loads((HISTORY / "manifest.json").read_text())


class LifecycleTransport(BackupTransport):
    def __init__(self, role, backup):
        super().__init__([page([backup])], [backup])
        self.role = role
        self.uid = "cluster-uid-" + role
        self.schedules = []

    def read_namespace(self, name, **kwargs):
        assert name == "kube-system"
        self.requests.append(("physical_uid", self.role, self.uid))
        return k8s.V1Namespace(metadata=k8s.V1ObjectMeta(name=name, uid=self.uid))

    def get_cluster_custom_object(self, **kwargs):
        from kubernetes.client.rest import ApiException

        assert kwargs["group"] == "apiextensions.k8s.io" and kwargs["plural"] == "customresourcedefinitions"
        self.requests.append(("argocd_crd", kwargs["name"]))
        raise ApiException(status=404)

    def list_namespaced_custom_object(self, **kwargs):
        if kwargs["plural"] in ("backupschedules", "restores"):
            self.requests.append(("resource_list", kwargs["plural"]))
            if kwargs["plural"] == "backupschedules":
                return page(self.schedules)
            return {"apiVersion": f"{kwargs['group']}/{kwargs['version']}", "kind": "RestoreList", **page([])}
        return super().list_namespaced_custom_object(**kwargs)

    def get_namespaced_custom_object(self, **kwargs):
        if kwargs["plural"] == "backupschedules":
            from kubernetes.client.rest import ApiException

            self.requests.append(("schedule_get", kwargs["name"]))
            if not self.schedules:
                raise ApiException(status=404)
            return copy.deepcopy(self.schedules[0])
        if kwargs["plural"] == "multiclusterhubs":
            self.requests.append(("mch", kwargs["name"]))
            return {"metadata": {"name": "multiclusterhub"}, "status": {"phase": "Running"}}
        if kwargs["plural"] == "restores":
            from kubernetes.client.rest import ApiException

            self.requests.append(("restore_get", kwargs["name"]))
            raise ApiException(status=404)
        return super().get_namespaced_custom_object(**kwargs)

    def delete_namespaced_custom_object(self, **kwargs):
        assert kwargs["plural"] == "backupschedules"
        self.requests.append(("schedule_delete", kwargs["name"]))
        self.schedules = []
        return {"status": "Success"}

    def create_namespaced_custom_object(self, **kwargs):
        assert kwargs["plural"] == "backupschedules"
        schedule = copy.deepcopy(kwargs["body"])
        schedule["metadata"].update(uid="recreated-schedule-uid", resourceVersion="42")
        self.requests.append(("schedule_create", schedule["metadata"]["name"]))
        self.schedules = [schedule]
        return schedule

    def patch_namespaced_custom_object(self, **kwargs):
        assert kwargs["plural"] == "backupschedules"
        self.requests.append(("schedule_patch", kwargs["name"]))
        patch_spec = (kwargs.get("body") or {}).get("spec") or {}
        if self.schedules:
            self.schedules[0].setdefault("spec", {}).update(patch_spec)
            return copy.deepcopy(self.schedules[0])
        return {"metadata": {"name": kwargs["name"]}, "spec": patch_spec}

    def list_namespaced_pod(self, **kwargs):
        namespace = kwargs["namespace"]
        self.requests.append(("pods", namespace))
        if namespace == "open-cluster-management":
            return k8s.V1PodList(
                items=[
                    k8s.V1Pod(
                        metadata=k8s.V1ObjectMeta(name="multiclusterhub-operator-0"),
                        status=k8s.V1PodStatus(
                            phase="Running",
                            conditions=[k8s.V1PodCondition(type="Ready", status="True")],
                            container_statuses=[],
                        ),
                    )
                ]
            )
        return k8s.V1PodList(items=[])

    def read_namespaced_config_map(self, **kwargs):
        from kubernetes.client.rest import ApiException

        self.requests.append(("configmap", kwargs["name"]))
        raise ApiException(status=404)

    def call_api(self, path, method, **kwargs):
        if path == _ARGOCD_DISCOVERY_PATH:
            assert method == "GET"
            self.requests.append(("argocd_discovery", path))
            return SimpleNamespace(
                data=json.dumps(
                    {"kind": "APIResourceList", "groupVersion": "argoproj.io/v1alpha1", "resources": []}
                ).encode()
            )
        if path.startswith("/apis/cluster.open-cluster-management.io/"):
            return SimpleNamespace(
                data=json.dumps(
                    {
                        "kind": "APIResourceList",
                        "groupVersion": "cluster.open-cluster-management.io/v1beta1",
                        "resources": [
                            {
                                "name": "backupschedules",
                                "kind": "BackupSchedule",
                                "namespaced": True,
                            },
                            {"name": "restores", "kind": "Restore", "namespaced": True},
                        ],
                    }
                ).encode()
            )
        return super().call_api(path, method, **kwargs)


def client(transport):
    result = object.__new__(KubeClient)
    result.context = "iv-" + transport.role
    result.request_timeout = 1
    result.dry_run = False
    result.core_v1 = result.custom_api = result._api_client = transport
    return result


@pytest.fixture
def attempt(tmp_path, monkeypatch):
    def build(restore=False, label="completed", good=False, schedule=False):
        name = ("restore-" if restore else "switchover-") + label + ".json"
        raw = (HISTORY / name).read_bytes()
        assert hashlib.sha256(raw).hexdigest() == MANIFEST["files"][name]
        assert any(r.get("fault") == 404 for r in MANIFEST["traces"][name[:-5]]["secondary"])
        path = tmp_path / name
        path.write_bytes(raw)
        saved = json.loads(raw)
        observed = datetime.fromisoformat(saved["last_updated"].replace("Z", "+00:00")) + timedelta(seconds=1)

        class Observed(datetime):
            @classmethod
            def now(cls, tz=None):
                return observed.astimezone(tz) if tz is not None else observed.replace(tzinfo=None)

        monkeypatch.setattr(state_module, "datetime", Observed)
        monkeypatch.setattr(proof_module, "datetime", Observed)
        monkeypatch.setattr(finalization_module, "datetime", Observed)
        monkeypatch.setattr(proof_module, "time", Clock())
        monkeypatch.setattr(finalization_module, "BACKUP_POLL_INTERVAL", 1)
        backup = next(
            r["body"]["items"][0]
            for r in MANIFEST["traces"][name[:-5]]["secondary"]
            if r["kind"] == "LIST" and "body" in r and r["body"]["items"]
        )
        backup = copy.deepcopy(backup)
        if good:
            timestamp = (observed - timedelta(microseconds=1)).isoformat()
            backup["metadata"].update(creationTimestamp=timestamp, uid="current-qualifying-uid")
            backup["status"].update(startTimestamp=timestamp, completionTimestamp=timestamp, errors=0)
        primary_transport = LifecycleTransport("primary", backup)
        secondary_transport = LifecycleTransport("secondary", backup)
        if schedule:
            secondary_transport.schedules = [
                {
                    "metadata": {"name": "fixture-schedule", "namespace": "open-cluster-management-backup"},
                    "spec": {"paused": False, "veleroSchedule": "*/5 * * * *"},
                }
            ]
        primary = None if restore else client(primary_transport)
        secondary = client(secondary_transport)
        argv = [
            "acm_switchover.py",
            "--secondary-context",
            "iv-secondary",
            "--state-file",
            str(path),
        ]
        argv += (
            ["--restore-only"]
            if restore
            else [
                "--primary-context",
                "iv-primary",
                "--old-hub-action",
                "none",
                "--method",
                "passive",
            ]
        )
        with patch.object(sys, "argv", argv):
            args = cli.parse_args()
        logger = logging.getLogger("backup-lifecycle")
        monkeypatch.setattr(cli, "_initialize_clients", lambda *a, **k: (primary, secondary))
        monkeypatch.setattr(cli, "setup_logging", lambda *a, **k: logger)
        return (
            args,
            path,
            raw,
            primary,
            secondary,
            primary_transport,
            secondary_transport,
            logger,
        )

    return build


@pytest.mark.parametrize("restore", [False, True])
def test_completed_stale_history_refuses_through_real_outer_main(attempt, restore, monkeypatch, caplog):
    args, path, raw, primary, secondary, pt, st, logger = attempt(restore=restore)
    monkeypatch.setattr(cli, "parse_args", lambda: args)
    with caplog.at_level(logging.INFO), pytest.raises(SystemExit) as stopped:
        cli.main()
    assert any(r[0] == "physical_uid" for r in st.requests), st.requests
    assert stopped.value.code != 0, f"Historical COMPLETED returned success without fresh Backup proof: {st.requests!r}"
    assert path.read_bytes() == raw
    assert "Operation completed successfully" not in caplog.text
    assert any(r[0] == "physical_uid" for r in st.requests)
    assert any(r[0] == "LIST" for r in st.requests), "Completed assessment skipped the actual Backup reader"


@pytest.mark.parametrize("restore", [False, True])
@pytest.mark.parametrize("label", ["none", "continuity", "integrity", "both"])
def test_historical_markers_do_not_bypass_entry_proof(attempt, restore, label, monkeypatch):
    args, path, raw, primary, secondary, pt, st, logger = attempt(restore=restore, label=label)
    runtime = cli._prepare_runtime(args, logger, str(path))
    before = runtime.state.capture_state_snapshot()
    original_cleanup = finalization_module.Finalization._run_restore_cleanup_transaction
    with patch.object(
        finalization_module.Finalization,
        "_run_restore_cleanup_transaction",
        autospec=True,
        side_effect=lambda fin: original_cleanup(fin),
    ) as cleanup:
        result = run_operation_mode(
            args,
            runtime.state,
            primary,
            secondary,
            logger,
            should_bind_state=True,
            should_record_state_errors=True,
            hooks=cli._build_cli_operation_hooks(),
            exit_success=0,
            exit_failure=1,
            exit_interrupt=130,
        )
    assert result == 1
    cleanup.assert_not_called()
    after = runtime.state.capture_state_snapshot()
    assert after["config"]["post_switchover_backup_name"] == before["config"]["post_switchover_backup_name"]
    assert after["config"]["backup_schedule_enabled_at"] == before["config"]["backup_schedule_enabled_at"]
    assert after["config"]["migration_backups"] == before["config"]["migration_backups"]
    assert after["hub_identities"] == before["hub_identities"]
    assert [s for s in after["completed_steps"] if s["name"] in ("verify_new_backups", "verify_backup_integrity")] == [
        s for s in before["completed_steps"] if s["name"] in ("verify_new_backups", "verify_backup_integrity")
    ]


@pytest.mark.parametrize("restore", [False, True])
@pytest.mark.parametrize("good", [False, True])
@pytest.mark.parametrize("route", ["outcome", "mode", "main"])
@pytest.mark.parametrize("flags", [{}, {"force": True}, {"dry_run": True}, {"validate_only": True}])
def test_completed_attempt_is_byte_preserving_and_never_writes(
    attempt, restore, good, route, flags, monkeypatch, caplog
):
    args, path, raw, primary, secondary, pt, st, logger = attempt(restore=restore, good=good)
    for key, value in flags.items():
        setattr(args, key, value)
    mtime = path.stat().st_mtime_ns
    writes = []

    def forbid(*args, **kwargs):
        writes.append((args, kwargs))
        raise AssertionError("Completed checkpoint write attempted")

    for method in (
        "save_state",
        "flush_state",
        "_write_state",
        "_set_config",
        "mark_step_completed",
        "add_error",
        "set_phase",
        "reset",
        "restore_state_snapshot",
    ):
        monkeypatch.setattr(StateManager, method, forbid)
    with caplog.at_level(logging.INFO):
        if route == "main":
            monkeypatch.setattr(cli, "parse_args", lambda: args)
            with pytest.raises(SystemExit) as stopped:
                cli.main()
            result = stopped.value.code
        else:
            runtime = cli._prepare_runtime(args, logger, str(path))
            function = run_operation_outcome if route == "outcome" else run_operation_mode
            returned = function(
                args,
                runtime.state,
                primary,
                secondary,
                logger,
                should_bind_state=True,
                should_record_state_errors=True,
                hooks=cli._build_cli_operation_hooks(),
                exit_success=0,
                exit_failure=1,
                exit_interrupt=130,
            )
            result = returned.exit_code if route == "outcome" else returned
            assert runtime.state.capture_state_snapshot() == json.loads(raw)
    assert writes == []
    assert result == (0 if good else 1)
    assert path.read_bytes() == raw and path.stat().st_mtime_ns == mtime
    if not good:
        assert "Operation completed successfully" not in caplog.text
    else:
        assert ("RESTORE ALREADY COMPLETED" if restore else "SWITCHOVER ALREADY COMPLETED") in caplog.text
        assert "No phases were executed on this run" in caplog.text


@pytest.mark.parametrize("restore", [False, True])
@pytest.mark.parametrize(
    "flags",
    [
        {},
        {"force": True},
        {"dry_run": True},
        {"validate_only": True},
        {"force": True, "dry_run": True},
    ],
)
@pytest.mark.parametrize(
    "fault",
    [
        "contexts_missing",
        "contexts_wrong",
        "identities_missing",
        "identity_wrong",
        "identity_incomplete",
        "same_hubs",
        "bad_boundary",
        "marker_no_name",
        "corrupt",
    ],
)
def test_completed_bootstrap_and_assessment_refuse_without_writes(attempt, restore, flags, fault, monkeypatch, caplog):
    args, path, _, primary, secondary, pt, st, logger = attempt(restore=restore, good=True)
    state = json.loads(path.read_text())
    if fault == "contexts_missing":
        state.pop("contexts")
    elif fault == "contexts_wrong":
        state["contexts"]["secondary"] = "other-context"
    elif fault == "identities_missing":
        state.pop("hub_identities")
    elif fault == "identity_wrong":
        state["hub_identities"]["secondary"]["cluster_uid"] = "other-uid"
    elif fault == "identity_incomplete":
        state["hub_identities"]["secondary"].pop("cluster_uid")
    elif fault == "same_hubs":
        if restore:
            st.uid = ""
        else:
            pt.uid = st.uid
    elif fault == "bad_boundary":
        state["config"]["backup_schedule_enabled_at"] = None
    elif fault == "marker_no_name":
        state["config"].pop("post_switchover_backup_name")
    path.write_text("{broken" if fault == "corrupt" else json.dumps(state))
    raw = path.read_bytes()
    mtime = path.stat().st_mtime_ns
    for key, value in flags.items():
        setattr(args, key, value)
    writes = []

    def forbid(*a, **k):
        writes.append((a, k))
        raise AssertionError("Completed mutation attempted")

    for method in (
        "save_state",
        "flush_state",
        "_write_state",
        "_set_config",
        "mark_step_completed",
        "add_error",
        "set_phase",
        "reset",
        "restore_state_snapshot",
    ):
        monkeypatch.setattr(StateManager, method, forbid)
    for method in (
        "patch_custom_resource",
        "create_custom_resource",
        "delete_custom_resource",
        "delete_restore_guarded",
        "create_restore_guarded",
        "patch_managed_cluster",
        "delete_configmap",
        "create_or_patch_configmap",
    ):
        monkeypatch.setattr(KubeClient, method, forbid)
    monkeypatch.setattr(cli, "parse_args", lambda: args)
    with caplog.at_level(logging.INFO), pytest.raises(SystemExit) as stopped:
        cli.main()
    assert stopped.value.code == 1
    assert not writes
    assert path.read_bytes() == raw and path.stat().st_mtime_ns == mtime
    assert "Operation completed successfully" not in caplog.text


@pytest.mark.parametrize("restore", [False, True])
@pytest.mark.parametrize("fault", [RuntimeError("unexpected after real proof"), KeyboardInterrupt()])
def test_completed_outer_exception_after_actual_proof_is_read_only(attempt, restore, fault, monkeypatch):
    args, path, raw, primary, secondary, pt, st, logger = attempt(restore=restore, good=True)
    args.dry_run = True
    original = cli._verify_backup_continuity_entry

    def prove_then_fail(*a, **k):
        assert original(*a, **k) is True
        assert any(r[0] == "GET" for r in st.requests)
        raise fault

    monkeypatch.setattr(cli, "_verify_backup_continuity_entry", prove_then_fail)

    def forbid(*a, **k):
        raise AssertionError("Completed write attempted")

    for method in (
        "save_state",
        "flush_state",
        "_write_state",
        "_set_config",
        "mark_step_completed",
        "add_error",
        "set_phase",
        "reset",
        "restore_state_snapshot",
    ):
        monkeypatch.setattr(StateManager, method, forbid)
    monkeypatch.setattr(cli, "parse_args", lambda: args)
    with pytest.raises(SystemExit) as stopped:
        cli.main()
    assert stopped.value.code == (130 if isinstance(fault, KeyboardInterrupt) else 1)
    assert path.read_bytes() == raw


@pytest.mark.parametrize("restore", [False, True])
def test_failed_finalization_retry_repauses_before_history_proof(attempt, restore, monkeypatch):
    args, path, _, primary, secondary, pt, st, logger = attempt(restore=restore, label="both")
    raw = json.loads(path.read_text())
    raw["current_phase"] = "failed"
    raw["errors"] = [{"phase": "finalization", "error": "fixture interruption"}]
    path.write_text(json.dumps(raw))
    runtime = cli._prepare_runtime(args, logger, str(path))
    events = []
    original = cli._verify_backup_continuity_entry

    def proof(*a, **k):
        events.append("proof")
        return original(*a, **k)

    def repause(*a, **k):
        events.append("repause")
        return True

    monkeypatch.setattr(cli, "_verify_backup_continuity_entry", proof)
    monkeypatch.setattr(cli, "_repause_argocd_after_rescue", repause)
    with patch.object(finalization_module.Finalization, "_run_restore_cleanup_transaction") as cleanup:
        result = run_operation_mode(
            args,
            runtime.state,
            primary,
            secondary,
            logger,
            should_bind_state=True,
            should_record_state_errors=True,
            hooks=cli._build_cli_operation_hooks(),
            exit_success=0,
            exit_failure=1,
            exit_interrupt=130,
        )
    assert result == 1 and events == ["repause", "proof"]
    cleanup.assert_not_called()
    assert runtime.state.state["config"]["backup_schedule_enabled_at"] == raw["config"]["backup_schedule_enabled_at"]
    assert runtime.state.state["config"]["post_switchover_backup_name"] == raw["config"]["post_switchover_backup_name"]


@pytest.mark.parametrize("phase", [Phase.FINALIZATION, Phase.POST_ACTIVATION])
@pytest.mark.parametrize("verified_schedule", [False, True])
def test_historical_restore_only_without_schedule_refuses_before_completion(
    attempt, monkeypatch, caplog, verified_schedule, phase
):
    args, path, raw, _, _, _, transport, _ = attempt(restore=True, label="none", good=True)
    saved = json.loads(raw)
    saved["current_phase"] = phase.value
    saved["config"].pop("post_switchover_backup_name")
    if phase == Phase.POST_ACTIVATION:
        monkeypatch.setattr(cli, "_run_phase_post_activation", lambda *a: True)
    if verified_schedule:
        saved["completed_steps"].extend(
            {"name": step} for step in ("verify_backup_schedule_enabled", "fix_backup_collision")
        )
    path.write_text(json.dumps(saved))
    assert not transport.schedules
    monkeypatch.setattr(cli, "parse_args", lambda: args)

    with pytest.raises(SystemExit) as stopped:
        cli.main()

    after = json.loads(path.read_bytes())
    assert stopped.value.code == 1
    assert "No BackupSchedule found while verifying finalization" in caplog.text
    assert after["current_phase"] != Phase.COMPLETED.value
    assert "post_switchover_backup_name" not in after["config"]
    assert after["config"]["backup_schedule_enabled_at"] == saved["config"]["backup_schedule_enabled_at"]
    assert not {"verify_new_backups", "verify_backup_integrity"} & {step["name"] for step in after["completed_steps"]}


def test_historical_restore_only_with_schedule_records_backup_before_completion(attempt, monkeypatch):
    args, path, raw, _, _, _, transport, _ = attempt(restore=True, label="none", good=True, schedule=True)
    saved = json.loads(raw)
    saved["config"].pop("post_switchover_backup_name")
    path.write_text(json.dumps(saved))
    monkeypatch.setattr(cli, "parse_args", lambda: args)

    with pytest.raises(SystemExit) as stopped:
        cli.main()

    assert stopped.value.code == 0
    after = json.loads(path.read_bytes())
    assert after["current_phase"] == Phase.COMPLETED.value
    assert after["config"]["post_switchover_backup_name"] == transport.objects[0]["metadata"]["name"]
    assert after["config"]["backup_schedule_enabled_at"] == saved["config"]["backup_schedule_enabled_at"]


@pytest.mark.parametrize("restore", [False, True])
@pytest.mark.parametrize("label", ["none", "continuity", "integrity", "both"])
def test_good_current_backup_all_historical_marker_retries_complete(attempt, restore, label):
    args, path, raw, primary, secondary, pt, st, logger = attempt(
        restore=restore, label=label, good=True, schedule=restore
    )
    runtime = cli._prepare_runtime(args, logger, str(path))
    before = runtime.state.capture_state_snapshot()
    result = run_operation_mode(
        args,
        runtime.state,
        primary,
        secondary,
        logger,
        should_bind_state=True,
        should_record_state_errors=True,
        hooks=cli._build_cli_operation_hooks(),
        exit_success=0,
        exit_failure=1,
        exit_interrupt=130,
    )
    assert result == 0
    after = json.loads(path.read_bytes())
    assert after["current_phase"] == "completed"
    for key in ("backup_schedule_enabled_at", "post_switchover_backup_name", "migration_backups"):
        assert after["config"][key] == before["config"][key]
    assert after["hub_identities"] == before["hub_identities"]
    assert any(r[0] == "GET" for r in st.requests)


@pytest.mark.parametrize("restore", [False, True])
@pytest.mark.parametrize("later_valid", [False, True])
def test_disk_retry_after_real_finalization_return_reproves_before_completion(
    attempt, restore, later_valid, monkeypatch
):
    import lib.operation_runners as runners

    args, path, raw, primary, secondary, pt, st, logger = attempt(
        restore=restore, label="none", good=True, schedule=restore
    )
    runtime = cli._prepare_runtime(args, logger, str(path))
    original = runners.log_operation_completion

    def crash(*a, **k):
        assert runtime.state.get_current_phase() == Phase.FINALIZATION
        assert runtime.state.is_step_completed("verify_new_backups")
        assert runtime.state.is_step_completed("verify_backup_integrity")
        raise KeyboardInterrupt()

    monkeypatch.setattr(runners, "log_operation_completion", crash)
    code = run_operation_mode(
        args,
        runtime.state,
        primary,
        secondary,
        logger,
        should_bind_state=True,
        should_record_state_errors=True,
        hooks=cli._build_cli_operation_hooks(),
        exit_success=0,
        exit_failure=1,
        exit_interrupt=130,
    )
    assert code == 130
    disk = json.loads(path.read_bytes())
    assert disk["current_phase"] == "finalization"
    previous_reads = len(st.requests)
    if not later_valid:
        stale = copy.deepcopy(st.objects[0])
        stale["metadata"]["creationTimestamp"] = "2020-01-01T00:00:00Z"
        st.effects = [page([stale])]
        st.objects = [stale]
    monkeypatch.setattr(runners, "log_operation_completion", original)
    reloaded = StateManager(str(path))
    code = run_operation_mode(
        args,
        reloaded,
        primary,
        secondary,
        logger,
        should_bind_state=True,
        should_record_state_errors=True,
        hooks=cli._build_cli_operation_hooks(),
        exit_success=0,
        exit_failure=1,
        exit_interrupt=130,
    )
    assert code == (0 if later_valid else 1)
    assert len(st.requests) > previous_reads
    after = json.loads(path.read_bytes())
    assert (after["current_phase"] == "completed") is later_valid
    for key in ("backup_schedule_enabled_at", "post_switchover_backup_name", "migration_backups"):
        assert after["config"][key] == disk["config"][key]


@pytest.mark.parametrize("restore", [False, True])
@pytest.mark.parametrize("label", ["continuity", "integrity", "both"])
def test_active_marker_without_recorded_name_refuses_before_real_cleanup(attempt, restore, label):
    args, path, _, primary, secondary, pt, st, logger = attempt(restore=restore, label=label, good=True)
    saved = json.loads(path.read_bytes())
    saved["config"].pop("post_switchover_backup_name")
    path.write_text(json.dumps(saved))
    runtime = cli._prepare_runtime(args, logger, str(path))
    assert "post_switchover_backup_name" not in runtime.state.capture_state_snapshot()["config"]
    with patch.object(finalization_module.Finalization, "_run_restore_cleanup_transaction") as cleanup:
        code = run_operation_mode(
            args,
            runtime.state,
            primary,
            secondary,
            logger,
            should_bind_state=True,
            should_record_state_errors=True,
            hooks=cli._build_cli_operation_hooks(),
            exit_success=0,
            exit_failure=1,
            exit_interrupt=130,
        )
    assert code == 1
    cleanup.assert_not_called()
    after = json.loads(path.read_bytes())
    assert "post_switchover_backup_name" not in after["config"]
    assert after["completed_steps"] == saved["completed_steps"]
    assert after["config"]["migration_backups"] == saved["config"]["migration_backups"]


@pytest.mark.parametrize("restore", [False, True])
@pytest.mark.parametrize("boundary", ["absent", None, False, 0, "", "invalid", "2024-01-01T00:00:00"])
def test_completed_raw_boundary_through_actual_loader_is_absent_only_fallback(attempt, restore, boundary, monkeypatch):
    args, path, _, primary, secondary, pt, st, logger = attempt(restore=restore, good=True)
    saved = json.loads(path.read_bytes())
    if boundary == "absent":
        saved["config"].pop("backup_schedule_enabled_at")
    else:
        saved["config"]["backup_schedule_enabled_at"] = boundary
    path.write_text(json.dumps(saved))
    before = path.read_bytes()
    mtime = path.stat().st_mtime_ns

    def forbid(*a, **k):
        raise AssertionError("Completed state write attempted")

    for method in (
        "save_state",
        "flush_state",
        "_write_state",
        "_set_config",
        "mark_step_completed",
        "add_error",
        "set_phase",
        "reset",
        "restore_state_snapshot",
    ):
        monkeypatch.setattr(StateManager, method, forbid)
    monkeypatch.setattr(cli, "parse_args", lambda: args)
    with pytest.raises(SystemExit) as stopped:
        cli.main()
    assert stopped.value.code == (0 if boundary == "absent" else 1)
    assert path.read_bytes() == before and path.stat().st_mtime_ns == mtime


@pytest.mark.parametrize("restore", [False, True])
@pytest.mark.parametrize("label", ["none", "continuity", "integrity", "both"])
def test_real_failed_retry_disposes_repause_obligation_before_backup_proof(attempt, restore, label, monkeypatch):
    args, path, _, primary, secondary, pt, st, logger = attempt(restore=restore, label=label)
    raw = json.loads(path.read_bytes())
    raw["current_phase"] = "failed"
    raw["errors"] = [{"phase": "finalization", "error": "fixture interruption"}]
    path.write_text(json.dumps(raw))
    runtime = cli._prepare_runtime(args, logger, str(path))
    record = RunRecord(runtime.state)
    record.record_argocd_repause_required("finalization", raw["last_updated"])
    original = cli._verify_backup_continuity_entry

    def prove(*a, **k):
        assert record.argocd_repause_required() is None
        assert st.requests.count(("argocd_discovery", _ARGOCD_DISCOVERY_PATH)) == 1
        if not restore:
            assert pt.requests.count(("argocd_discovery", _ARGOCD_DISCOVERY_PATH)) == 1
        return original(*a, **k)

    monkeypatch.setattr(cli, "_verify_backup_continuity_entry", prove)
    with patch.object(finalization_module.Finalization, "_run_restore_cleanup_transaction") as cleanup:
        code = run_operation_mode(
            args,
            runtime.state,
            primary,
            secondary,
            logger,
            should_bind_state=True,
            should_record_state_errors=True,
            hooks=cli._build_cli_operation_hooks(),
            exit_success=0,
            exit_failure=1,
            exit_interrupt=130,
        )
    assert code == 1
    cleanup.assert_not_called()
    assert any(r[0] == "LIST" for r in st.requests)
    for key in ("backup_schedule_enabled_at", "post_switchover_backup_name", "migration_backups"):
        assert runtime.state.state["config"][key] == raw["config"][key]


@pytest.mark.parametrize("restore", [False, True])
@pytest.mark.parametrize("phase", ["finalization", "failed"])
@pytest.mark.parametrize("route", ["mode", "main"])
@pytest.mark.parametrize("dry_run", [False, True])
def test_historical_finalization_without_any_boundary_or_marker_refuses_before_cleanup(
    attempt, restore, phase, route, dry_run, monkeypatch, caplog
):
    args, path, raw, primary, secondary, pt, st, logger = attempt(restore=restore, label="none", good=True)
    args.dry_run = dry_run
    saved = json.loads(raw)
    saved["current_phase"] = phase
    # Generic absent history has no canonical journal authorizing the approved new attempt.
    saved["config"].pop("migration_backups", None)
    if phase == "failed":
        saved["errors"] = [{"phase": "finalization", "error": "fixture interruption before any proof was retained"}]
    for key in ("backup_schedule_enabled_at", "post_switchover_backup_name", "new_backup_detected"):
        saved["config"].pop(key, None)
    saved["completed_steps"] = [
        step
        for step in saved["completed_steps"]
        if step["name"] not in ("enable_backup_schedule", "verify_new_backups", "verify_backup_integrity")
    ]
    path.write_text(json.dumps(saved))
    original = path.read_bytes()
    runtime = cli._prepare_runtime(args, logger, str(path))
    inputs = RunRecord(runtime.state).backup_continuity_inputs()
    assert not inputs["enabled_at_present"] and not inputs["recorded_name_present"]
    assert inputs["legacy_enable_steps"] == inputs["verification_steps"] == []
    original_cleanup = finalization_module.Finalization._run_restore_cleanup_transaction
    original_write = StateManager._write_state
    with caplog.at_level(logging.INFO), patch.object(
        StateManager,
        "_write_state",
        autospec=True,
        side_effect=lambda state, data: original_write(state, data),
    ) as writes, patch.object(
        finalization_module.Finalization,
        "_run_restore_cleanup_transaction",
        autospec=True,
        side_effect=lambda fin: original_cleanup(fin),
    ) as cleanup:
        if route == "main":
            monkeypatch.setattr(cli, "parse_args", lambda: args)
            with pytest.raises(SystemExit) as stopped:
                cli.main()
            code = stopped.value.code
        else:
            code = run_operation_mode(
                args,
                runtime.state,
                primary,
                secondary,
                logger,
                should_bind_state=True,
                should_record_state_errors=True,
                hooks=cli._build_cli_operation_hooks(),
                exit_success=0,
                exit_failure=1,
                exit_interrupt=130,
            )
    cleanup.assert_not_called()
    if dry_run:
        writes.assert_not_called()
        assert path.read_bytes() == original
    assert code == 1 and "missing_enable_boundary" in caplog.text
    after = json.loads(path.read_bytes())
    assert "backup_schedule_enabled_at" not in after["config"]
    assert "post_switchover_backup_name" not in after["config"]
    assert "migration_backups" not in after["config"]
    assert after["hub_identities"] == saved["hub_identities"]
    assert after["completed_steps"] == saved["completed_steps"]
    assert not any(r[0] == "restore_get" or r == ("resource_list", "restores") for r in st.requests), st.requests


@pytest.mark.parametrize(
    "restore,dry_run,no_schedule",
    [(False, False, False), (True, False, False), (False, True, False), (True, True, False), (True, False, True)],
)
def test_fresh_predecessor_without_backup_history_runs_actual_cli(attempt, restore, dry_run, no_schedule, monkeypatch):
    args, path, raw, primary, secondary, pt, st, logger = attempt(restore=restore, label="none", good=True)
    saved = json.loads(raw)
    saved["current_phase"] = Phase.POST_ACTIVATION.value
    for key in ("backup_schedule_enabled_at", "post_switchover_backup_name", "new_backup_detected"):
        saved["config"].pop(key, None)
    saved["completed_steps"] = []
    path.write_text(json.dumps(saved))
    args.dry_run = dry_run
    if not no_schedule:
        st.schedules = [
            {
                "metadata": {"name": "fixture-schedule", "namespace": "open-cluster-management-backup"},
                "spec": {"paused": False, "veleroSchedule": "*/5 * * * *"},
            }
        ]
    current = proof_module.datetime.now(timezone.utc).isoformat()
    for backup in [st.effects[0]["items"][0], st.objects[0]]:
        backup["metadata"]["creationTimestamp"] = current
        backup["status"]["startTimestamp"] = current
        backup["status"]["completionTimestamp"] = current

    def completed_predecessor(args, state, primary, secondary, logger):
        from lib.migration_post_activation import require_post_activation_completed

        require_post_activation_completed(RunRecord(state).migration_backups())
        return True

    monkeypatch.setattr(cli, "_run_phase_post_activation", completed_predecessor)
    monkeypatch.setattr(cli, "parse_args", lambda: args)
    with pytest.raises(SystemExit) as stopped:
        cli.main()
    assert stopped.value.code == 0
    assert ("resource_list", "restores") in st.requests
    after = json.loads(path.read_bytes())
    if dry_run:
        assert after == saved
    else:
        assert after["current_phase"] == "completed"
        assert after["config"]["backup_schedule_enabled_at"] == current
        assert after["config"]["migration_backups"] == saved["config"]["migration_backups"]
        assert after["hub_identities"] == saved["hub_identities"]
        assert any(r[0] == "GET" for r in st.requests) == (not no_schedule)
        completed_names = {step["name"] for step in after["completed_steps"]}
        if no_schedule:
            assert after["config"]["new_backup_detected"] is False
            assert "post_switchover_backup_name" not in after["config"]
            assert not (_BACKUP_CONTINUITY_STEPS & completed_names)
            assert {"verify_mch_health", "handle_old_hub"} <= completed_names
        else:
            assert after["config"]["post_switchover_backup_name"] == st.objects[0]["metadata"]["name"]
            assert _BACKUP_CONTINUITY_STEPS <= completed_names


@pytest.mark.parametrize("restore", [False, True])
@pytest.mark.parametrize("crash_at", ["name", "verify_new_backups", "verify_backup_integrity"])
@pytest.mark.parametrize("later_valid", [False, True])
def test_disk_interrupt_after_each_backup_save_requires_fresh_retry_proof(
    attempt, restore, crash_at, later_valid, monkeypatch
):
    args, path, raw, primary, secondary, pt, st, logger = attempt(restore=restore, label="none", good=True)
    # Explicit non-live input with a retained enable boundary and no selected name.
    # The real current finalizer must select and durably record the current Backup.
    initial = json.loads(raw)
    initial["config"].pop("post_switchover_backup_name")
    st.schedules = [
        {
            "metadata": {"name": "fixture-schedule", "namespace": "open-cluster-management-backup"},
            "spec": {"paused": False, "veleroSchedule": "*/5 * * * *"},
        }
    ]
    path.write_text(json.dumps(initial))
    runtime = cli._prepare_runtime(args, logger, str(path))
    original_save = StateManager.save_state
    interrupted = []

    def crash_after_actual_save(state, *a, **k):
        result = original_save(state, *a, **k)
        persisted = json.loads(path.read_bytes())
        markers = {step["name"] for step in persisted["completed_steps"]}
        reached = "post_switchover_backup_name" in persisted["config"] if crash_at == "name" else crash_at in markers
        if reached and not interrupted:
            interrupted.append(persisted)
            raise KeyboardInterrupt()
        return result

    monkeypatch.setattr(StateManager, "save_state", crash_after_actual_save)
    options = dict(
        should_bind_state=True,
        should_record_state_errors=True,
        hooks=cli._build_cli_operation_hooks(),
        exit_success=0,
        exit_failure=1,
        exit_interrupt=130,
    )
    assert run_operation_mode(args, runtime.state, primary, secondary, logger, **options) == 130
    assert len(interrupted) == 1
    disk = json.loads(path.read_bytes())
    assert disk["current_phase"] == "finalization"
    assert disk["config"]["post_switchover_backup_name"] == st.objects[0]["metadata"]["name"]
    if crash_at != "name":
        assert crash_at in {step["name"] for step in disk["completed_steps"]}
    monkeypatch.setattr(StateManager, "save_state", original_save)
    previous_reads = len(st.requests)
    if not later_valid:
        stale = copy.deepcopy(st.objects[0])
        stale["metadata"]["creationTimestamp"] = "2020-01-01T00:00:00Z"
        st.effects, st.objects = [page([stale])], [stale]
    reloaded = StateManager(str(path))
    assert run_operation_mode(args, reloaded, primary, secondary, logger, **options) == (0 if later_valid else 1)
    assert len(st.requests) > previous_reads
    after = json.loads(path.read_bytes())
    assert (after["current_phase"] == "completed") is later_valid
    for key in ("backup_schedule_enabled_at", "post_switchover_backup_name", "migration_backups"):
        assert after["config"][key] == disk["config"][key]
    assert after["hub_identities"] == disk["hub_identities"]
    assert all(marker in after["completed_steps"] for marker in disk["completed_steps"])


class LostAfterSave(BaseException):
    """Process loss after an actual enable-step write, before the next write can run."""


@pytest.mark.parametrize("restore", [False, True])
@pytest.mark.parametrize("route", ["ordinary", "terminal-journal"])
@pytest.mark.parametrize("window", ["after-enable", "boundary", "detected-marker", "enable-marker"])
def test_enable_step_reentry_keeps_saved_boundary_and_creates_only_a_missing_one(
    attempt, restore, route, window, monkeypatch
):
    args, path, raw, primary, secondary, pt, st, logger = attempt(restore=restore, label="none", good=True)
    saved = json.loads(raw)
    for key in ("backup_schedule_enabled_at", "post_switchover_backup_name", "new_backup_detected"):
        saved["config"].pop(key, None)
    saved["completed_steps"] = []
    assert saved["config"]["migration_backups"]["cleanup"]["state"] == "completed"
    if route == "ordinary":
        saved["current_phase"] = Phase.POST_ACTIVATION.value

        def completed_predecessor(args, state, primary, secondary, logger):
            from lib.migration_post_activation import require_post_activation_completed

            require_post_activation_completed(RunRecord(state).migration_backups())
            return True

        monkeypatch.setattr(cli, "_run_phase_post_activation", completed_predecessor)
    else:
        # The approved history-free terminal-journal attempt (Option B).
        saved["current_phase"] = Phase.FINALIZATION.value
    path.write_text(json.dumps(saved))
    assert pre_enable_cleanup_retry(StateManager(str(path))) is (route == "terminal-journal")
    st.schedules = [
        {
            "metadata": {"name": "fixture-schedule", "namespace": "open-cluster-management-backup"},
            "spec": {"paused": False, "veleroSchedule": "*/5 * * * *"},
        }
    ]
    clock = [proof_module.datetime.now(timezone.utc)]

    class Observed(datetime):
        @classmethod
        def now(cls, tz=None):
            return clock[0].astimezone(tz) if tz is not None else clock[0].replace(tzinfo=None)

    for module in (state_module, proof_module, finalization_module):
        monkeypatch.setattr(module, "datetime", Observed)
    monkeypatch.setattr(cli, "parse_args", lambda: copy.copy(args))

    armed, enables = [True], []
    ensure, original_save = BackupScheduleManager.ensure_enabled, StateManager.save_state

    def ensure_then_lose(manager, version):
        result = ensure(manager, version)
        enables.append(clock[0])
        if armed[0] and window == "after-enable":
            armed[0] = False
            raise LostAfterSave()
        return result

    def save_then_lose(state, *a, **k):
        result = original_save(state, *a, **k)
        persisted = json.loads(path.read_bytes())
        markers = {step["name"] for step in persisted["completed_steps"]}
        reached = {
            "boundary": "backup_schedule_enabled_at" in persisted["config"],
            "detected-marker": "new_backup_detected" in persisted["config"],
            "enable-marker": "enable_backup_schedule" in markers,
        }.get(window, False)
        if armed[0] and reached:
            armed[0] = False
            raise LostAfterSave()
        return result

    monkeypatch.setattr(BackupScheduleManager, "ensure_enabled", ensure_then_lose)
    monkeypatch.setattr(StateManager, "save_state", save_then_lose)
    with pytest.raises(LostAfterSave):
        cli.main()
    monkeypatch.setattr(StateManager, "save_state", original_save)
    before = json.loads(path.read_bytes())
    assert not armed[0] and len(enables) == 1
    assert before["current_phase"] == "finalization"
    assert "post_switchover_backup_name" not in before["config"]
    assert ("backup_schedule_enabled_at" in before["config"]) is (window != "after-enable")
    assert ("enable_backup_schedule" in {s["name"] for s in before["completed_steps"]}) is (window == "enable-marker")
    # Only an interruption before any boundary save may take the new-attempt route again.
    assert pre_enable_cleanup_retry(StateManager(str(path))) is (window == "after-enable")

    first_attempt = clock[0]
    clock[0] += timedelta(seconds=2)
    # A distinct controller event between attempts: after the saved boundary, before the
    # retry; a boundary created by the retry itself needs a Backup at or after it.
    created = clock[0] if window == "after-enable" else first_attempt + timedelta(seconds=1)
    new = velero_backup("acm-managed-clusters-between-attempts", created.isoformat())
    st.effects, st.objects = [page([new])], [new]
    with pytest.raises(SystemExit) as stopped:
        cli.main()
    after = json.loads(path.read_bytes())

    expected_boundary = clock[0] if window == "after-enable" else first_attempt
    assert after["config"]["backup_schedule_enabled_at"] == expected_boundary.isoformat()
    assert stopped.value.code == 0 and after["current_phase"] == "completed"
    assert after["config"]["post_switchover_backup_name"] == new["metadata"]["name"]
    # Idempotent enablement re-runs whenever the enable step marker was not saved.
    assert enables == ([first_attempt] if window == "enable-marker" else [first_attempt, clock[0]])
    assert after["config"]["migration_backups"] == before["config"]["migration_backups"]
    assert after["hub_identities"] == before["hub_identities"]
    assert all(marker in after["completed_steps"] for marker in before["completed_steps"])


def _install_clock(monkeypatch, initial):
    clock = [initial]

    class Observed(datetime):
        @classmethod
        def now(cls, tz=None):
            return clock[0].astimezone(tz) if tz is not None else clock[0].replace(tzinfo=None)

    for module in (state_module, proof_module, finalization_module):
        monkeypatch.setattr(module, "datetime", Observed)
    return clock


def _seed_fresh_restore_only_post_activation(path, raw, monkeypatch):
    saved = json.loads(raw)
    saved["current_phase"] = Phase.POST_ACTIVATION.value
    for key in ("backup_schedule_enabled_at", "post_switchover_backup_name", "new_backup_detected"):
        saved["config"].pop(key, None)
    saved["completed_steps"] = []
    path.write_text(json.dumps(saved))

    def completed_predecessor(args, state, primary, secondary, logger):
        from lib.migration_post_activation import require_post_activation_completed

        require_post_activation_completed(RunRecord(state).migration_backups())
        return True

    monkeypatch.setattr(cli, "_run_phase_post_activation", completed_predecessor)
    return saved


@pytest.mark.parametrize("failure_mode", ["mch_failure", "interrupt_before_complete"])
@pytest.mark.parametrize("schedule_paused", [False, True])
def test_restore_only_no_schedule_failure_then_schedule_creation_and_retry_completes(
    attempt, failure_mode, schedule_paused, monkeypatch, caplog
):
    """#756: a fresh restore-only run without a BackupSchedule records the watch boundary
    without marking continuity steps completed, so a later retry after creating a
    BackupSchedule (enabled or paused) + Backup proves continuity and completes."""
    import lib.operation_runners as runners

    args, path, raw, _primary, _secondary, _pt, st, _logger = attempt(restore=True, label="none", good=True)
    saved = _seed_fresh_restore_only_post_activation(path, raw, monkeypatch)
    assert not st.schedules

    clock = _install_clock(monkeypatch, proof_module.datetime.now(timezone.utc))
    run1_time = clock[0].isoformat()
    monkeypatch.setattr(cli, "parse_args", lambda: copy.copy(args))

    # Run 1: restore-only with no BackupSchedule fails late in finalization (before COMPLETED).
    if failure_mode == "mch_failure":
        original_mch = finalization_module.Finalization._verify_multiclusterhub_health

        def fail_mch_once(self, *a, **k):
            raise finalization_module.SwitchoverError("MultiClusterHub temporarily degraded")

        monkeypatch.setattr(finalization_module.Finalization, "_verify_multiclusterhub_health", fail_mch_once)
        with pytest.raises(SystemExit) as run1:
            cli.main()
        assert run1.value.code == 1
        monkeypatch.setattr(finalization_module.Finalization, "_verify_multiclusterhub_health", original_mch)
    else:
        original_complete = runners.log_operation_completion

        def interrupt_before_complete(*a, **k):
            raise KeyboardInterrupt()

        monkeypatch.setattr(runners, "log_operation_completion", interrupt_before_complete)
        with pytest.raises(SystemExit) as run1:
            cli.main()
        assert run1.value.code == 130
        monkeypatch.setattr(runners, "log_operation_completion", original_complete)

    after_run1 = json.loads(path.read_bytes())
    assert after_run1["current_phase"] == ("failed" if failure_mode == "mch_failure" else "finalization")
    assert after_run1["config"]["backup_schedule_enabled_at"] == run1_time
    assert after_run1["config"]["new_backup_detected"] is False
    assert "post_switchover_backup_name" not in after_run1["config"]
    assert not (_BACKUP_CONTINUITY_STEPS & {s["name"] for s in after_run1["completed_steps"]})

    # Operator creates a BackupSchedule and a qualifying Backup completes after Run 1's watch boundary.
    clock[0] += timedelta(seconds=5)
    backup_time = clock[0].isoformat()
    st.schedules = [
        {
            "metadata": {"name": "operator-schedule", "namespace": "open-cluster-management-backup"},
            "spec": {"paused": schedule_paused, "veleroSchedule": "*/5 * * * *"},
        }
    ]
    new = velero_backup("acm-managed-clusters-after-schedule-created", backup_time)
    st.effects, st.objects = [page([new])], [new]

    caplog.clear()
    with caplog.at_level(logging.INFO), pytest.raises(SystemExit) as run2:
        cli.main()

    assert run2.value.code == 0, caplog.text
    assert "missing_recorded_backup" not in caplog.text
    assert "missing_enable_boundary" not in caplog.text
    after_run2 = json.loads(path.read_bytes())
    assert after_run2["current_phase"] == "completed"
    assert after_run2["config"]["backup_schedule_enabled_at"] == run1_time
    assert after_run2["config"]["post_switchover_backup_name"] == new["metadata"]["name"]
    assert _BACKUP_CONTINUITY_STEPS <= {s["name"] for s in after_run2["completed_steps"]}
    assert after_run2["config"]["migration_backups"] == saved["config"]["migration_backups"]
    if schedule_paused:
        assert ("schedule_patch", "operator-schedule") in st.requests

    # Run 3: subsequent completed rerun passes read-only without mutating the checkpoint.
    raw_completed = path.read_bytes()
    caplog.clear()
    with caplog.at_level(logging.INFO), pytest.raises(SystemExit) as run3:
        cli.main()

    assert run3.value.code == 0, caplog.text
    assert "RESTORE ALREADY COMPLETED" in caplog.text
    assert path.read_bytes() == raw_completed


def test_restore_only_no_schedule_failure_retry_without_schedule_refuses_cleanly_then_recovers(
    attempt, monkeypatch, caplog
):
    """#756: retrying a failed restore-only finalization without a BackupSchedule fails closed
    without marking continuity steps, so a third run after creating one succeeds."""
    args, path, raw, _primary, _secondary, _pt, st, _logger = attempt(restore=True, label="none", good=True)
    _seed_fresh_restore_only_post_activation(path, raw, monkeypatch)
    assert not st.schedules

    clock = _install_clock(monkeypatch, proof_module.datetime.now(timezone.utc))
    run1_time = clock[0].isoformat()
    monkeypatch.setattr(cli, "parse_args", lambda: copy.copy(args))

    # Run 1: fails at MCH health with no BackupSchedule.
    original_mch = finalization_module.Finalization._verify_multiclusterhub_health
    monkeypatch.setattr(
        finalization_module.Finalization,
        "_verify_multiclusterhub_health",
        lambda self, *a, **k: (_ for _ in ()).throw(finalization_module.SwitchoverError("MCH not ready")),
    )
    with pytest.raises(SystemExit) as run1:
        cli.main()
    assert run1.value.code == 1
    monkeypatch.setattr(finalization_module.Finalization, "_verify_multiclusterhub_health", original_mch)

    # Run 2: retry still without a BackupSchedule must refuse immediately (even with no qualifying backup)
    # and must keep the original watch boundary without marking any backup step completed.
    clock[0] += timedelta(seconds=5)
    st.effects, st.objects = [page([])], []
    caplog.clear()
    with caplog.at_level(logging.INFO), pytest.raises(SystemExit) as run2:
        cli.main()

    assert run2.value.code == 1
    assert "No BackupSchedule found while verifying finalization" in caplog.text
    assert "missing_recorded_backup" not in caplog.text
    after_run2 = json.loads(path.read_bytes())
    assert after_run2["current_phase"] == "failed"
    assert after_run2["config"]["backup_schedule_enabled_at"] == run1_time
    assert after_run2["config"]["new_backup_detected"] is False
    assert "post_switchover_backup_name" not in after_run2["config"]
    assert not (_BACKUP_CONTINUITY_STEPS & {s["name"] for s in after_run2["completed_steps"]})

    # Run 3: operator creates BackupSchedule + post-boundary Backup; retry proves continuity and completes.
    clock[0] += timedelta(seconds=5)
    backup_time = clock[0].isoformat()
    st.schedules = [
        {
            "metadata": {"name": "operator-schedule", "namespace": "open-cluster-management-backup"},
            "spec": {"paused": False, "veleroSchedule": "*/5 * * * *"},
        }
    ]
    new = velero_backup("acm-managed-clusters-run3", backup_time)
    st.effects, st.objects = [page([new])], [new]

    caplog.clear()
    with caplog.at_level(logging.INFO), pytest.raises(SystemExit) as run3:
        cli.main()

    assert run3.value.code == 0, caplog.text
    assert "missing_recorded_backup" not in caplog.text
    after_run3 = json.loads(path.read_bytes())
    assert after_run3["current_phase"] == "completed"
    assert after_run3["config"]["backup_schedule_enabled_at"] == run1_time
    assert after_run3["config"]["post_switchover_backup_name"] == new["metadata"]["name"]
    assert _BACKUP_CONTINUITY_STEPS <= {s["name"] for s in after_run3["completed_steps"]}


@pytest.mark.parametrize(
    "rerun_state,expected_code,expected_log",
    [
        ("no_schedule_no_backup", 1, "No BackupSchedule found while verifying finalization"),
        ("no_schedule_foreign_backup", 1, "No BackupSchedule found while verifying finalization"),
        ("paused_schedule_with_backup", 1, "BackupSchedule operator-schedule is still paused"),
        ("enabled_schedule_no_backup", 1, "No qualifying new backup completed within the verification timeout"),
        ("enabled_schedule_with_backup", 0, "RESTORE ALREADY COMPLETED"),
    ],
)
def test_restore_only_completed_without_schedule_rerun_read_only_assessment(
    attempt, rerun_state, expected_code, expected_log, monkeypatch, caplog
):
    """#756: a completed no-schedule restore-only run preserves backup_schedule_enabled_at
    without bogus step markers. Reruns stay strictly read-only, refuse until a live enabled
    BackupSchedule and qualifying post-boundary Backup exist, and return a read-only no-op
    once both exist (parity with the Ansible Collection)."""
    args, path, raw, _primary, _secondary, _pt, st, _logger = attempt(restore=True, label="none", good=True)
    _seed_fresh_restore_only_post_activation(path, raw, monkeypatch)
    assert not st.schedules

    clock = _install_clock(monkeypatch, proof_module.datetime.now(timezone.utc))
    run1_time = clock[0].isoformat()
    monkeypatch.setattr(cli, "parse_args", lambda: copy.copy(args))
    with pytest.raises(SystemExit) as run1:
        cli.main()
    assert run1.value.code == 0

    completed_bytes = path.read_bytes()
    completed_mtime = path.stat().st_mtime_ns
    after_run1 = json.loads(completed_bytes)
    assert after_run1["current_phase"] == "completed"
    assert after_run1["config"]["backup_schedule_enabled_at"] == run1_time
    assert after_run1["config"]["new_backup_detected"] is False
    assert "post_switchover_backup_name" not in after_run1["config"]
    assert not (_BACKUP_CONTINUITY_STEPS & {s["name"] for s in after_run1["completed_steps"]})

    clock[0] += timedelta(seconds=5)
    post_boundary = velero_backup("acm-managed-clusters-post-complete", clock[0].isoformat())
    if rerun_state == "no_schedule_no_backup":
        st.schedules = []
        st.effects, st.objects = [page([])], []
    elif rerun_state == "no_schedule_foreign_backup":
        st.schedules = []
        st.effects, st.objects = [page([post_boundary])], [post_boundary]
    elif rerun_state == "paused_schedule_with_backup":
        st.schedules = [
            {
                "metadata": {"name": "operator-schedule", "namespace": "open-cluster-management-backup"},
                "spec": {"paused": True, "veleroSchedule": "*/5 * * * *"},
            }
        ]
        st.effects, st.objects = [page([post_boundary])], [post_boundary]
    elif rerun_state == "enabled_schedule_no_backup":
        st.schedules = [
            {
                "metadata": {"name": "operator-schedule", "namespace": "open-cluster-management-backup"},
                "spec": {"paused": False, "veleroSchedule": "*/5 * * * *"},
            }
        ]
        st.effects, st.objects = [page([])], []
    else:
        st.schedules = [
            {
                "metadata": {"name": "operator-schedule", "namespace": "open-cluster-management-backup"},
                "spec": {"paused": False, "veleroSchedule": "*/5 * * * *"},
            }
        ]
        st.effects, st.objects = [page([post_boundary])], [post_boundary]

    def forbid(*_a, **_k):
        raise AssertionError("Completed state write or cluster mutation attempted")

    for method in (
        "save_state",
        "flush_state",
        "_write_state",
        "_set_config",
        "mark_step_completed",
        "add_error",
        "set_phase",
        "reset",
        "restore_state_snapshot",
    ):
        monkeypatch.setattr(StateManager, method, forbid)
    for method in (
        "patch_custom_resource",
        "create_custom_resource",
        "delete_custom_resource",
        "delete_restore_guarded",
        "create_restore_guarded",
    ):
        monkeypatch.setattr(KubeClient, method, forbid)

    caplog.clear()
    with caplog.at_level(logging.INFO), pytest.raises(SystemExit) as run2:
        cli.main()

    assert run2.value.code == expected_code, caplog.text
    assert expected_log in caplog.text
    assert "missing_recorded_backup" not in caplog.text
    if expected_code == 0:
        assert "No phases were executed on this run" in caplog.text
    else:
        assert "Operation completed successfully" not in caplog.text
    assert path.read_bytes() == completed_bytes and path.stat().st_mtime_ns == completed_mtime


def _serve_lifecycle_backups_by_name(transport, *backups):
    from kubernetes.client.rest import ApiException

    original_get = transport.get_namespaced_custom_object
    by_name = {b["metadata"]["name"]: b for b in backups}

    def get(**kwargs):
        if kwargs["plural"] != "backups":
            return original_get(**kwargs)
        transport.requests.append(("GET", kwargs["name"]))
        if kwargs["name"] not in by_name:
            raise ApiException(status=404, reason="Not Found")
        return copy.deepcopy(by_name[kwargs["name"]])

    transport.get_namespaced_custom_object = get


@pytest.mark.parametrize("restore", [False, True])
@pytest.mark.parametrize(
    ("schedule_expr", "delay_minutes"),
    [("*/15 * * * *", 30), ("0 * * * *", 75)],
)
def test_delayed_finalization_resume_with_stale_recorded_backup_rolls_forward_and_persists_after_validation(
    attempt, restore, schedule_expr, delay_minutes, monkeypatch
):
    """#238 durable lifecycle: entry guard stays read-only; integrity rolls forward and persists replacement."""
    args, path, raw, primary, secondary, pt, st, logger = attempt(restore=restore, label="continuity", good=True)
    observed = proof_module.datetime.now(timezone.utc)
    enabled_ts = (observed - timedelta(minutes=delay_minutes + 5)).isoformat()
    stale_ts = (observed - timedelta(minutes=delay_minutes)).isoformat()
    fresh_ts = (observed - timedelta(minutes=1)).isoformat()

    stale_recorded = velero_backup("acm-managed-clusters-stale-recorded", stale_ts)
    fresh_replacement = velero_backup("acm-managed-clusters-fresh-replacement", fresh_ts)
    saved = json.loads(raw)
    saved["current_phase"] = Phase.FINALIZATION.value
    saved["config"]["backup_schedule_enabled_at"] = enabled_ts
    saved["config"]["post_switchover_backup_name"] = stale_recorded["metadata"]["name"]
    saved["completed_steps"] = [step for step in saved["completed_steps"] if step["name"] != "verify_backup_integrity"]
    path.write_text(json.dumps(saved))

    st.schedules = [
        {
            "metadata": {"name": "fixture-schedule", "namespace": "open-cluster-management-backup"},
            "spec": {"paused": False, "veleroSchedule": schedule_expr},
        }
    ]
    st.effects = [page([stale_recorded, fresh_replacement])]
    _serve_lifecycle_backups_by_name(st, stale_recorded, fresh_replacement)

    entry_events = []
    original_entry = cli._verify_backup_continuity_entry

    def check_entry_read_only(*a, **k):
        before_entry = path.read_bytes()
        result = original_entry(*a, **k)
        # Entry proof must stay strictly read-only even when it rolls forward.
        assert path.read_bytes() == before_entry
        assert json.loads(before_entry)["config"]["post_switchover_backup_name"] == stale_recorded["metadata"]["name"]
        entry_events.append(result)
        return result

    monkeypatch.setattr(cli, "_verify_backup_continuity_entry", check_entry_read_only)
    monkeypatch.setattr(cli, "parse_args", lambda: args)

    with pytest.raises(SystemExit) as stopped:
        cli.main()

    assert stopped.value.code == 0
    assert entry_events == [True]
    after = json.loads(path.read_bytes())
    assert after["current_phase"] == Phase.COMPLETED.value
    assert after["config"]["post_switchover_backup_name"] == fresh_replacement["metadata"]["name"]
    assert after["config"]["backup_schedule_enabled_at"] == enabled_ts
    assert "verify_backup_integrity" in {step["name"] for step in after["completed_steps"]}
    reloaded = StateManager(str(path))
    assert RunRecord(reloaded).new_backup() == fresh_replacement["metadata"]["name"]


@pytest.mark.parametrize("restore", [False, True])
@pytest.mark.parametrize(
    ("schedule_expr", "delay_minutes"),
    [("*/15 * * * *", 30), ("0 */2 * * *", 135), ("0 * * * *", 75)],
)
def test_delayed_finalization_retry_without_recorded_name_recovers_with_newer_healthy_backup(
    attempt, restore, schedule_expr, delay_minutes, monkeypatch
):
    """#238 durable lifecycle: retry with no recorded_name passes entry guard and records fresh Backup."""
    args, path, raw, primary, secondary, pt, st, logger = attempt(restore=restore, label="none", good=True)
    observed = proof_module.datetime.now(timezone.utc)
    enabled_ts = (observed - timedelta(minutes=delay_minutes + 5)).isoformat()
    stale_ts = (observed - timedelta(minutes=delay_minutes)).isoformat()
    fresh_ts = (observed - timedelta(minutes=1)).isoformat()

    stale_earliest = velero_backup("acm-managed-clusters-earliest-stale", stale_ts)
    fresh_latest = velero_backup("acm-managed-clusters-latest-fresh", fresh_ts)
    saved = json.loads(raw)
    saved["current_phase"] = Phase.FAILED.value
    saved["errors"] = [{"phase": "finalization", "error": "transient interruption after enable"}]
    saved["config"]["backup_schedule_enabled_at"] = enabled_ts
    saved["config"].pop("post_switchover_backup_name", None)
    path.write_text(json.dumps(saved))

    st.schedules = [
        {
            "metadata": {"name": "fixture-schedule", "namespace": "open-cluster-management-backup"},
            "spec": {"paused": False, "veleroSchedule": schedule_expr},
        }
    ]
    st.effects = [page([stale_earliest, fresh_latest])]
    _serve_lifecycle_backups_by_name(st, stale_earliest, fresh_latest)
    monkeypatch.setattr(cli, "parse_args", lambda: args)

    with pytest.raises(SystemExit) as stopped:
        cli.main()

    assert stopped.value.code == 0
    after = json.loads(path.read_bytes())
    assert after["current_phase"] == Phase.COMPLETED.value
    assert after["config"]["post_switchover_backup_name"] == fresh_latest["metadata"]["name"]
    assert after["config"]["backup_schedule_enabled_at"] == enabled_ts


@pytest.mark.parametrize("restore", [False, True])
def test_completed_checkpoint_with_stale_recorded_backup_and_newer_healthy_backup_stays_read_only(
    attempt, restore, monkeypatch, caplog
):
    """#238: Completed assessment rolls forward in memory without mutating the completed state file."""
    args, path, raw, primary, secondary, pt, st, logger = attempt(restore=restore, label="completed", good=True)
    observed = proof_module.datetime.now(timezone.utc)
    enabled_ts = (observed - timedelta(minutes=45)).isoformat()
    stale_ts = (observed - timedelta(minutes=40)).isoformat()
    fresh_ts = (observed - timedelta(minutes=1)).isoformat()

    stale_recorded = velero_backup("acm-managed-clusters-completed-stale", stale_ts)
    fresh_latest = velero_backup("acm-managed-clusters-completed-fresh", fresh_ts)
    saved = json.loads(raw)
    saved["config"]["backup_schedule_enabled_at"] = enabled_ts
    saved["config"]["post_switchover_backup_name"] = stale_recorded["metadata"]["name"]
    path.write_text(json.dumps(saved))
    before = path.read_bytes()
    mtime = path.stat().st_mtime_ns

    st.schedules = [
        {
            "metadata": {"name": "fixture-schedule", "namespace": "open-cluster-management-backup"},
            "spec": {"paused": False, "veleroSchedule": "*/15 * * * *"},
        }
    ]
    st.effects = [page([stale_recorded, fresh_latest])]
    _serve_lifecycle_backups_by_name(st, stale_recorded, fresh_latest)

    def forbid(*a, **k):
        raise AssertionError("Completed checkpoint write attempted")

    for method in (
        "save_state",
        "flush_state",
        "_write_state",
        "_set_config",
        "mark_step_completed",
        "add_error",
        "set_phase",
        "reset",
        "restore_state_snapshot",
    ):
        monkeypatch.setattr(StateManager, method, forbid)
    monkeypatch.setattr(cli, "parse_args", lambda: args)

    with caplog.at_level(logging.INFO), pytest.raises(SystemExit) as stopped:
        cli.main()

    assert stopped.value.code == 0
    assert path.read_bytes() == before and path.stat().st_mtime_ns == mtime
    assert "No phases were executed on this run" in caplog.text


@pytest.mark.parametrize(
    "fault", ["recorded_failed", "recorded_errors", "recorded_malformed", "recorded_pruned", "only_stale_replacement"]
)
def test_delayed_finalization_resume_fails_closed_on_durable_state_when_roll_forward_ineligible(
    attempt, fault, monkeypatch
):
    """#238 durable lifecycle fail-closed: invalid recorded or replacement backup leaves state uncompleted."""
    args, path, raw, primary, secondary, pt, st, logger = attempt(restore=False, label="continuity", good=True)
    observed = proof_module.datetime.now(timezone.utc)
    enabled_ts = (observed - timedelta(minutes=50)).isoformat()
    stale_ts = (observed - timedelta(minutes=40)).isoformat()
    fresh_ts = (observed - timedelta(minutes=1)).isoformat()

    recorded = velero_backup("acm-managed-clusters-recorded", stale_ts)
    replacement = velero_backup("acm-managed-clusters-replacement", fresh_ts)
    if fault == "recorded_failed":
        recorded["status"]["phase"] = "Failed"
    elif fault == "recorded_errors":
        recorded["status"]["errors"] = 1
    elif fault == "recorded_malformed":
        recorded["status"]["completionTimestamp"] = "broken-timestamp"
    elif fault == "only_stale_replacement":
        also_stale = (observed - timedelta(minutes=30)).isoformat()
        replacement = velero_backup("acm-managed-clusters-replacement", also_stale)

    saved = json.loads(raw)
    saved["current_phase"] = Phase.FINALIZATION.value
    saved["config"]["backup_schedule_enabled_at"] = enabled_ts
    saved["config"]["post_switchover_backup_name"] = recorded["metadata"]["name"]
    saved["completed_steps"] = [step for step in saved["completed_steps"] if step["name"] != "verify_backup_integrity"]
    path.write_text(json.dumps(saved))

    st.schedules = [
        {
            "metadata": {"name": "fixture-schedule", "namespace": "open-cluster-management-backup"},
            "spec": {"paused": False, "veleroSchedule": "*/15 * * * *"},
        }
    ]
    if fault == "recorded_pruned":
        st.effects = [page([replacement])]
        _serve_lifecycle_backups_by_name(st, replacement)
    else:
        st.effects = [page([recorded, replacement])]
        _serve_lifecycle_backups_by_name(st, recorded, replacement)
    monkeypatch.setattr(cli, "parse_args", lambda: args)

    with pytest.raises(SystemExit) as stopped:
        cli.main()

    assert stopped.value.code == 1
    after = json.loads(path.read_bytes())
    assert after["current_phase"] != Phase.COMPLETED.value
    assert after["config"]["post_switchover_backup_name"] == recorded["metadata"]["name"]
    assert "verify_backup_integrity" not in {step["name"] for step in after["completed_steps"]}
