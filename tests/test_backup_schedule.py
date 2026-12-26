"""Unit tests for modules/backup_schedule.py.

Tests cover BackupScheduleManager for enabling/restoring backup schedules.
"""

import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

# Add parent to path to import modules directly
sys.path.insert(0, str(Path(__file__).parent.parent))

import modules.backup_schedule as backup_module
from lib.constants import BACKUP_NAMESPACE
from lib.exceptions import SwitchoverError
from lib.strict_read import StrictReadOutcome

BackupScheduleManager = backup_module.BackupScheduleManager


def _strict(items):
    """A strictly complete BackupSchedule inventory."""
    return StrictReadOutcome.from_items(items)


@pytest.fixture
def mock_kube_client():
    """Create a mock KubeClient."""
    return Mock()


@pytest.fixture
def mock_state_manager():
    """Create a mock StateManager."""
    mock = Mock()
    mock._get_config.return_value = None
    return mock


@pytest.fixture
def schedule_manager(mock_kube_client, mock_state_manager):
    """Create BackupScheduleManager instance."""
    return BackupScheduleManager(
        kube_client=mock_kube_client,
        state_manager=mock_state_manager,
        hub_label="primary",
    )


@pytest.mark.unit
class TestBackupScheduleManager:
    """Tests for BackupScheduleManager class."""

    def test_schedule_already_enabled(self, schedule_manager, mock_kube_client):
        """Test when backup schedule is already enabled."""
        mock_kube_client.list_custom_resources_strict.return_value = _strict(
            [{"metadata": {"name": "schedule-rhacm"}, "spec": {"paused": False}}]
        )

        assert schedule_manager.ensure_enabled("2.12.0") is True

        # Should not try to patch if already enabled
        mock_kube_client.patch_custom_resource.assert_not_called()

    def test_schedule_not_paused_field_missing(self, schedule_manager, mock_kube_client):
        """Test when paused field is missing (implicitly enabled)."""
        mock_kube_client.list_custom_resources_strict.return_value = _strict(
            [{"metadata": {"name": "schedule-rhacm"}, "spec": {}}]  # No paused field
        )

        schedule_manager.ensure_enabled("2.12.0")

        # Should not patch if paused field doesn't exist (default enabled)
        mock_kube_client.patch_custom_resource.assert_not_called()

    def test_explicit_null_paused_field_is_treated_as_enabled(self, schedule_manager, mock_kube_client):
        """Treat spec.paused=null the same as the collection: enabled unless literally true."""
        mock_kube_client.list_custom_resources_strict.return_value = _strict(
            [{"metadata": {"name": "schedule-rhacm"}, "spec": {"paused": None}}]
        )

        schedule_manager.ensure_enabled("2.12.0")

        mock_kube_client.patch_custom_resource.assert_not_called()

    def test_unpause_schedule_acm_212_and_above(self, schedule_manager, mock_kube_client):
        """Test unpausing schedule for ACM 2.12.0+."""
        mock_kube_client.list_custom_resources_strict.return_value = _strict(
            [{"metadata": {"name": "schedule-rhacm"}, "spec": {"paused": True}}]
        )

        assert schedule_manager.ensure_enabled("2.12.0") is True

        # Should patch with paused: false for ACM 2.12+
        mock_kube_client.patch_custom_resource.assert_called_once_with(
            group="cluster.open-cluster-management.io",
            version="v1beta1",
            plural="backupschedules",
            name="schedule-rhacm",
            patch={"spec": {"paused": False}},
            namespace=BACKUP_NAMESPACE,
        )

    def test_multiple_schedules_fail_fast(self, schedule_manager, mock_kube_client):
        """Finalization must not choose an arbitrary BackupSchedule when multiple exist."""
        mock_kube_client.list_custom_resources_strict.return_value = _strict(
            [
                {"metadata": {"name": "schedule-a"}, "spec": {"paused": False}},
                {"metadata": {"name": "schedule-b"}, "spec": {"paused": True}},
            ]
        )

        with pytest.raises(SwitchoverError, match="Multiple BackupSchedules"):
            schedule_manager.ensure_enabled("2.12.0")

        mock_kube_client.patch_custom_resource.assert_not_called()
        mock_kube_client.create_custom_resource.assert_not_called()

    @pytest.mark.parametrize("acm_version", ["2.11.0", "2.11.5", "2.10.0"])
    @pytest.mark.parametrize(
        "schedules", [[], [{"metadata": {"name": "s"}, "spec": {"paused": True}}]], ids=["none", "paused"]
    )
    def test_a_version_without_spec_paused_refuses_before_any_backup_schedule_write(
        self, schedule_manager, mock_kube_client, mock_state_manager, acm_version, schedules
    ):
        """#422: below 2.12 there is no pause or "handled via restore" path; refuse before any read or write."""
        mock_kube_client.list_custom_resources_strict.return_value = _strict(schedules)
        mock_state_manager._get_config.return_value = {"metadata": {"name": "saved"}, "spec": {}}

        with pytest.raises(SwitchoverError, match="no BackupSchedule spec.paused support"):
            schedule_manager.ensure_enabled(acm_version)

        # The refusal comes first: no BackupSchedule inventory is read (operator decision 4).
        mock_kube_client.list_custom_resources_strict.assert_not_called()
        mock_kube_client.list_custom_resources.assert_not_called()
        mock_kube_client.get_custom_resource.assert_not_called()
        mock_kube_client.patch_custom_resource.assert_not_called()
        mock_kube_client.create_custom_resource.assert_not_called()

    def test_restore_saved_schedule_when_missing(self, schedule_manager, mock_kube_client, mock_state_manager):
        """Test restoring saved schedule when none exists."""
        mock_kube_client.list_custom_resources_strict.return_value = _strict([])  # No schedules

        saved_schedule = {
            "metadata": {"name": "saved-schedule"},
            "spec": {"schedule": "0 */6 * * *"},
        }
        mock_state_manager._get_config.return_value = saved_schedule

        assert schedule_manager.ensure_enabled("2.12.0") is True

        # Should create the saved schedule
        mock_kube_client.create_custom_resource.assert_called_once()

    def test_no_schedule_and_none_saved(self, schedule_manager, mock_kube_client, mock_state_manager):
        """Test warning and False return when no schedule exists and none saved."""
        mock_kube_client.list_custom_resources_strict.return_value = _strict([])
        mock_state_manager._get_config.return_value = None

        # Should handle gracefully (log warning) and report that no schedule was enabled
        assert schedule_manager.ensure_enabled("2.12.0") is False

        mock_kube_client.create_custom_resource.assert_not_called()

    def test_unnamed_schedule_raises_switchover_error(self, schedule_manager, mock_kube_client):
        """A malformed BackupSchedule missing metadata.name must fail closed, not report absent."""
        mock_kube_client.list_custom_resources_strict.return_value = _strict([{"metadata": {}, "spec": {}}])

        with pytest.raises(SwitchoverError, match="no name in metadata"):
            schedule_manager.ensure_enabled("2.12.0")

        mock_kube_client.patch_custom_resource.assert_not_called()
        mock_kube_client.create_custom_resource.assert_not_called()

    @pytest.mark.parametrize("acm_version", ["2.12.0", "2.12.5", "2.13.0", "2.14.3-rc1", "2.14.3+build", "5.0.1"])
    def test_version_based_pause_handling(self, schedule_manager, mock_kube_client, acm_version):
        """Every version with spec.paused support, 5.0.1 included, unpauses by patch."""
        mock_kube_client.list_custom_resources_strict.return_value = _strict(
            [{"metadata": {"name": "schedule-rhacm"}, "spec": {"paused": True}}]
        )

        schedule_manager.ensure_enabled(acm_version)

        mock_kube_client.patch_custom_resource.assert_called_once()

    @pytest.mark.parametrize("acm_version", ["not-a-version", "2"])
    def test_version_based_pause_handling_fails_closed_for_unparseable_version(
        self, schedule_manager, mock_kube_client, acm_version
    ):
        """Unparseable ACM versions fail closed before any BackupSchedule read or write."""
        mock_kube_client.list_custom_resources_strict.return_value = _strict(
            [{"metadata": {"name": "schedule-rhacm"}, "spec": {"paused": True}}]
        )

        with pytest.raises(SwitchoverError, match="Invalid ACM version"):
            schedule_manager.ensure_enabled(acm_version)

        # The refusal comes first: no BackupSchedule inventory is read (operator decision 4).
        mock_kube_client.list_custom_resources_strict.assert_not_called()
        mock_kube_client.list_custom_resources.assert_not_called()
        mock_kube_client.get_custom_resource.assert_not_called()
        mock_kube_client.patch_custom_resource.assert_not_called()

    def test_multiple_schedules_fail_without_patching(self, schedule_manager, mock_kube_client):
        """Multiple schedules are ambiguous and must fail without patching either one."""
        mock_kube_client.list_custom_resources_strict.return_value = _strict(
            [
                {"metadata": {"name": "schedule-1"}, "spec": {"paused": True}},
                {"metadata": {"name": "schedule-2"}, "spec": {"paused": False}},
            ]
        )

        with pytest.raises(SwitchoverError, match="Multiple BackupSchedules"):
            schedule_manager.ensure_enabled("2.12.0")

        mock_kube_client.patch_custom_resource.assert_not_called()


@pytest.mark.integration
class TestBackupScheduleManagerIntegration:
    """Integration tests for BackupScheduleManager."""

    def test_full_workflow_with_state(self, mock_kube_client, tmp_path):
        """Test complete workflow with real StateManager."""
        from lib.run_record import RunRecord
        from lib.utils import StateManager

        state = StateManager(str(tmp_path / "state.json"))
        RunRecord(state).record_saved_backup_schedule(
            {"metadata": {"name": "saved"}, "spec": {"schedule": "0 */6 * * *"}},
        )

        manager = BackupScheduleManager(kube_client=mock_kube_client, state_manager=state, hub_label="secondary")

        # Test restore from saved config
        mock_kube_client.list_custom_resources_strict.return_value = _strict([])
        manager.ensure_enabled("2.12.0")

        mock_kube_client.create_custom_resource.assert_called_once()


@pytest.mark.unit
@pytest.mark.parametrize(
    "outcome",
    [
        "inventory_incomplete",
        "read_failed",
        "kind_not_served",
    ],
)
def test_an_unproven_schedule_inventory_fails_closed_before_any_write(schedule_manager, mock_kube_client, outcome):
    """R4-04 Task 10: enablement acts only on a strictly complete BackupSchedule inventory."""
    from lib.strict_read import StrictReadOutcome

    mock_kube_client.list_custom_resources_strict.return_value = (
        StrictReadOutcome.crd_absent(outcome) if outcome == "kind_not_served" else StrictReadOutcome.error(outcome)
    )
    mock_kube_client.list_custom_resources.return_value = []

    with pytest.raises(SwitchoverError, match="BackupSchedule inventory"):
        schedule_manager.ensure_enabled("2.12.0")

    mock_kube_client.patch_custom_resource.assert_not_called()
    mock_kube_client.create_custom_resource.assert_not_called()
