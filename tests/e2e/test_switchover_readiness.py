"""Offline checks for the evidence collected after a live secondary-action cycle."""

from unittest.mock import Mock

import pytest

from lib.constants import BACKUP_SCHEDULE_PLURAL, RESTORE_PLURAL
from lib.kube_client import KubeClient
from lib.strict_read import StrictReadOutcome
from tests.e2e import test_e2e_switchover as live
from tests.e2e.orchestrator import RunConfig


@pytest.mark.parametrize(
    "phase,spec_overrides,schedules,error",
    [
        ("Enabled", {}, StrictReadOutcome.from_items([]), None),
        ("Running", {}, StrictReadOutcome.from_items([{"spec": {"paused": True}}]), None),
        ("Failed", {}, StrictReadOutcome.from_items([]), "passive Restore"),
        ("Enabled", {"veleroManagedClustersBackupName": "latest"}, StrictReadOutcome.from_items([]), "passive Restore"),
        ("Enabled", {"veleroCredentialsBackupName": "skip"}, StrictReadOutcome.from_items([]), "passive Restore"),
        ("Enabled", {"veleroResourcesBackupName": None}, StrictReadOutcome.from_items([]), "passive Restore"),
        ("Enabled", {"syncRestoreWithNewBackups": False}, StrictReadOutcome.from_items([]), "passive Restore"),
        ("Enabled", {}, StrictReadOutcome.from_items([{"spec": {}}]), "active BackupSchedule"),
        ("Enabled", {}, StrictReadOutcome.error("denied"), "read old-hub BackupSchedules"),
    ],
)
def test_old_hub_readiness_uses_observed_restore_and_schedules(monkeypatch, phase, spec_overrides, schedules, error):
    old_hub = Mock(spec=KubeClient)
    old_hub.context = "original-primary"
    restore = {
        "metadata": {"name": "passive-sync", "creationTimestamp": "2026-01-01T00:00:00Z"},
        "spec": {
            "syncRestoreWithNewBackups": True,
            "veleroManagedClustersBackupName": "skip",
            "veleroCredentialsBackupName": "latest",
            "veleroResourcesBackupName": "latest",
            "cleanupBeforeRestore": "CleanupRestored",
            **spec_overrides,
        },
        "status": {"phase": phase},
    }
    outcomes = {RESTORE_PLURAL: StrictReadOutcome.from_items([restore]), BACKUP_SCHEDULE_PLURAL: schedules}
    old_hub.list_custom_resources_strict.side_effect = lambda **kwargs: outcomes[kwargs["plural"]]
    monkeypatch.setattr(live, "wait_for_condition", lambda description, check, **kwargs: check().done)

    if error:
        with pytest.raises(AssertionError, match=error):
            live._assert_old_hub_ready_for_switchback(old_hub)
    else:
        live._assert_old_hub_ready_for_switchback(old_hub)
        assert [call.kwargs["plural"] for call in old_hub.list_custom_resources_strict.call_args_list] == [
            RESTORE_PLURAL,
            BACKUP_SCHEDULE_PLURAL,
        ]


@pytest.mark.parametrize(
    "method,action", [("passive", "decommission"), ("full", "decommission"), ("full", "secondary")]
)
def test_selected_case_passes_one_cycle_to_orchestrator(monkeypatch, tmp_path, method, action):
    config = RunConfig(primary_context="old", secondary_context="new", method=method, old_hub_action=action)
    old_hub = Mock(context=config.primary_context)
    constructor = Mock()
    orchestrator = constructor.return_value
    orchestrator.run_all_cycles.return_value.success_rate = 100.0
    orchestrator.cycle_results = [Mock(success=True, primary_context=config.primary_context)]
    orchestrator.manifest_path = tmp_path / "manifest.json"
    orchestrator.manifest_path.touch()
    inspect_old_hub = Mock()
    monkeypatch.setattr(live, "E2EOrchestrator", constructor)
    monkeypatch.setattr(live, "_assert_old_hub_ready_for_switchback", inspect_old_hub)
    live.TestE2ESwitchover().test_switchover_method_and_action_combinations(
        config, None, None, old_hub, tmp_path, method, action
    )
    (observed,) = constructor.call_args.args
    assert (observed.method, observed.old_hub_action, observed.cycles) == (method, action, 1)
    if action == "secondary":
        inspect_old_hub.assert_called_once_with(old_hub)
    else:
        inspect_old_hub.assert_not_called()
