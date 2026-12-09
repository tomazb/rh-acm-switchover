"""Unit tests for individual validator classes.

Tests cover core validator logic with success and failure cases for each validator.
"""

import logging
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock, patch

import pytest
from kubernetes.client.rest import ApiException
from urllib3.exceptions import MaxRetryError

from lib.constants import ACM_BACKUP_SCHEDULE_TYPE_LABEL
from lib.strict_read import StrictReadOutcome
from modules.preflight.backup_validators import (
    BackupScheduleValidator,
    BackupStorageLocationValidator,
    BackupValidator,
    ManagedClusterBackupValidator,
    PassiveSyncValidator,
)
from modules.preflight.cluster_validators import ClusterDeploymentValidator
from modules.preflight.namespace_validators import (
    NamespaceValidator,
    ObservabilityDetector,
    ObservabilityPrereqValidator,
    ToolingValidator,
)
from modules.preflight.reporter import ValidationReporter
from modules.preflight.version_validators import (
    AutoImportStrategyValidator,
    HubComponentValidator,
    KubeconfigValidator,
    VersionValidator,
)


@pytest.fixture
def reporter():
    """Create a validation reporter for tests."""
    return ValidationReporter()


@pytest.fixture
def mock_kube_client():
    """Create a mock Kubernetes client."""
    client = Mock()
    return client


class TestBackupValidator:
    """Tests for BackupValidator."""

    @pytest.mark.parametrize(
        ("outcome", "status"),
        [
            pytest.param(StrictReadOutcome.error("list_denied"), "error", id="read-error"),
            pytest.param(StrictReadOutcome.crd_absent("kind_not_served"), "crd_absent", id="crd-absent"),
            pytest.param({"items": []}, "error", id="unexpected-return-type"),
        ],
    )
    def test_activation_backup_eligibility_fails_closed_for_unreadable_inventory(
        self, reporter, mock_kube_client, outcome, status
    ):
        mock_kube_client.list_custom_resources_strict.return_value = outcome

        BackupValidator(reporter).check_activation_eligibility(mock_kube_client, "2.14.0", "passive_patch")

        (result,) = reporter.results
        assert result["check"] == "Activation backup eligibility"
        assert result["passed"] is False
        assert result["critical"] is True
        assert result["message"] == f"Secondary hub Velero Backup inventory read failed ({status})"

    def test_no_backups_found(self, reporter, mock_kube_client):
        """Test critical failure when no backups exist."""
        validator = BackupValidator(reporter)
        # Mock empty backup list
        mock_kube_client.list_custom_resources.return_value = []

        validator.run(mock_kube_client)

        # Should have critical failure result
        results = reporter.results
        assert len(results) == 1
        assert results[0]["check"] == "Backup status"
        assert results[0]["passed"] is False
        assert results[0]["critical"] is True
        assert "no backups found" in results[0]["message"]

    def test_backup_in_progress(self, reporter, mock_kube_client, mocker):
        """Test critical failure when backup is in progress."""
        # Mock time functions to simulate timeout immediately
        # First call returns 0, second call returns timeout+1 to exit loop immediately
        mocker.patch("modules.preflight.backup_validators.logger")
        mocker.patch("modules.preflight.reporter.logger")
        mocker.patch("modules.preflight.backup_validators.time.sleep")
        mocker.patch("modules.preflight.backup_validators.time.time", side_effect=[0, 601])

        validator = BackupValidator(reporter)
        # Mock backups with one in progress - stays in progress through all polls
        mock_kube_client.list_custom_resources.return_value = [
            {
                "metadata": {"name": "backup-in-progress", "creationTimestamp": "2025-12-31T10:00:00Z"},
                "status": {"phase": "InProgress"},
            },
            {
                "metadata": {"name": "backup-completed", "creationTimestamp": "2025-12-30T10:00:00Z"},
                "status": {"phase": "Completed", "completionTimestamp": "2025-12-30T10:05:00Z"},
            },
        ]

        validator.run(mock_kube_client)

        # Should have critical failure about in-progress backup
        results = reporter.results
        assert len(results) == 1
        assert results[0]["passed"] is False
        assert results[0]["critical"] is True
        assert "backup(s) in progress" in results[0]["message"]
        assert "backup-in-progress" in results[0]["message"]

    @pytest.mark.parametrize("phase", ["Queued", "ReadyToStart", "Finalizing"])
    def test_backup_in_flight_phase_is_waited_for(self, reporter, mock_kube_client, mocker, phase):
        """A Velero 1.18 queued or finishing Backup is waited for, then fails after the bound (#429)."""
        mocker.patch("modules.preflight.backup_validators.logger")
        mocker.patch("modules.preflight.reporter.logger")
        sleep = mocker.patch("modules.preflight.backup_validators.time.sleep")
        # One poll inside the wait (t=1), then the bound (t=601): the poll's predicate decides.
        mocker.patch("modules.preflight.backup_validators.time.time", side_effect=[0, 1, 601])

        validator = BackupValidator(reporter)
        mock_kube_client.list_custom_resources.return_value = [
            {
                "metadata": {"name": "backup-in-progress", "creationTimestamp": "2025-12-31T10:00:00Z"},
                "status": {"phase": phase},
            },
            {
                "metadata": {"name": "backup-completed", "creationTimestamp": "2025-12-30T10:00:00Z"},
                "status": {"phase": "Completed", "completionTimestamp": "2025-12-30T10:05:00Z"},
            },
        ]

        validator.run(mock_kube_client)

        results = reporter.results
        assert len(results) == 1
        assert results[0]["passed"] is False
        assert results[0]["critical"] is True
        assert "backup(s) in progress after waiting" in results[0]["message"]
        assert "backup-in-progress" in results[0]["message"]
        # The initial LIST and one poll; no post-wait refresh, because the Backup is still in flight.
        assert mock_kube_client.list_custom_resources.call_count == 2
        assert sleep.call_count == 1

    def test_queued_backup_that_completes_during_wait_passes(self, reporter, mock_kube_client, mocker):
        """A queued Backup that completes within the wait passes on the refreshed inventory (#429)."""
        mocker.patch("modules.preflight.backup_validators.logger")
        mocker.patch("modules.preflight.reporter.logger")
        sleep = mocker.patch("modules.preflight.backup_validators.time.sleep")
        mocker.patch("modules.preflight.backup_validators.time.time", side_effect=[0, 1, 2])

        def observed(phase):
            status = {"phase": phase}
            if phase == "Completed":
                status["completionTimestamp"] = "2025-12-31T10:05:00Z"
            return [
                {"metadata": {"name": "backup-queued", "creationTimestamp": "2025-12-31T10:00:00Z"}, "status": status}
            ]

        validator = BackupValidator(reporter)
        # Initial LIST, two polls (ReadyToStart is still in flight), then the post-wait refresh.
        mock_kube_client.list_custom_resources.side_effect = [
            observed("Queued"),
            observed("ReadyToStart"),
            observed("Completed"),
            observed("Completed"),
        ]

        validator.run(mock_kube_client)

        results = reporter.results
        assert len(results) == 1
        assert results[0]["check"] == "Backup status"
        assert results[0]["passed"] is True
        assert "completed successfully" in results[0]["message"]
        assert mock_kube_client.list_custom_resources.call_count == 4
        assert sleep.call_count == 2

    @pytest.mark.parametrize("failed_phase", ["FailedValidation", "PartiallyFailed"])
    def test_queued_backup_that_fails_during_wait_ends_the_wait(self, reporter, mock_kube_client, mocker, failed_phase):
        """A queued Backup that fails leaves the wait at once and fails as the latest Backup (#429)."""
        mocker.patch("modules.preflight.backup_validators.logger")
        mocker.patch("modules.preflight.reporter.logger")
        sleep = mocker.patch("modules.preflight.backup_validators.time.sleep")
        mocker.patch("modules.preflight.backup_validators.time.time", side_effect=[0, 1, 2])

        def observed(phase):
            return [
                {
                    "metadata": {"name": "backup-queued", "creationTimestamp": "2025-12-31T10:00:00Z"},
                    "status": {"phase": phase},
                }
            ]

        # Initial LIST, one poll that sees the failure, then the post-wait refresh.
        mock_kube_client.list_custom_resources.side_effect = [
            observed("Queued"),
            observed(failed_phase),
            observed(failed_phase),
        ]

        BackupValidator(reporter).run(mock_kube_client)

        results = reporter.results
        assert len(results) == 1
        assert results[0]["passed"] is False
        assert results[0]["critical"] is True
        assert results[0]["message"] == f"latest backup backup-queued in unexpected state: {failed_phase}"
        assert mock_kube_client.list_custom_resources.call_count == 3
        assert sleep.call_count == 1

    @pytest.mark.parametrize("failed_phase", ["FailedValidation", "PartiallyFailed"])
    def test_older_backup_that_fails_during_wait_leaves_a_completed_latest_to_pass(
        self, reporter, mock_kube_client, mocker, failed_phase
    ):
        """An older Backup that fails during the wait does not hold it; the Completed latest passes (#429)."""
        mocker.patch("modules.preflight.backup_validators.logger")
        mocker.patch("modules.preflight.reporter.logger")
        sleep = mocker.patch("modules.preflight.backup_validators.time.sleep")
        mocker.patch("modules.preflight.backup_validators.time.time", side_effect=[0, 1, 2])
        older_queued = {
            "metadata": {"name": "backup-older", "creationTimestamp": "2025-12-31T10:00:00Z"},
            "status": {"phase": "Queued"},
        }
        older_failed = {**older_queued, "status": {"phase": failed_phase}}
        latest_completed = {
            "metadata": {"name": "backup-latest", "creationTimestamp": "2025-12-31T11:00:00Z"},
            "status": {"phase": "Completed", "completionTimestamp": "2025-12-31T11:05:00Z"},
        }
        mock_kube_client.list_custom_resources.side_effect = [
            [older_queued],
            [older_failed, latest_completed],
            [older_failed, latest_completed],
        ]

        BackupValidator(reporter).run(mock_kube_client)

        results = reporter.results
        assert len(results) == 1
        assert results[0]["passed"] is True
        assert results[0]["message"].startswith("latest backup backup-latest completed successfully")
        assert mock_kube_client.list_custom_resources.call_count == 3
        assert sleep.call_count == 1

    @pytest.mark.parametrize(
        "status",
        [{"phase": "FailedValidation"}, {"phase": "Deleting"}, {"phase": "Paused"}, {"phase": ""}, {}, None],
        ids=["FailedValidation", "Deleting", "unknown-phase", "empty-phase", "no-phase", "no-status"],
    )
    def test_terminal_or_unknown_latest_phase_fails_without_waiting(self, reporter, mock_kube_client, mocker, status):
        """Only in-flight phases are waited for; any other latest phase fails at once (#429)."""
        mocker.patch("modules.preflight.backup_validators.logger")
        mocker.patch("modules.preflight.reporter.logger")
        sleep = mocker.patch("modules.preflight.backup_validators.time.sleep")
        backup = {"metadata": {"name": "backup-latest", "creationTimestamp": "2025-12-31T10:00:00Z"}}
        if status is not None:
            backup["status"] = status
        mock_kube_client.list_custom_resources.return_value = [backup]

        BackupValidator(reporter).run(mock_kube_client)

        results = reporter.results
        assert len(results) == 1
        assert results[0]["passed"] is False
        assert results[0]["critical"] is True
        assert "latest backup backup-latest in unexpected state" in results[0]["message"]
        assert mock_kube_client.list_custom_resources.call_count == 1
        sleep.assert_not_called()

    def test_backup_status_fails_when_backups_still_in_progress_after_wait(self, reporter, mock_kube_client):
        """Test critical failure when backups are still in progress after waiting."""
        validator = BackupValidator(reporter)
        validator._wait_for_backups_complete = Mock(return_value=["backup-a"])

        mock_kube_client.list_custom_resources.return_value = [
            {
                "metadata": {"name": "backup-a", "creationTimestamp": "2025-12-31T10:00:00Z"},
                "status": {"phase": "InProgress"},
            },
            {
                "metadata": {"name": "backup-b", "creationTimestamp": "2025-12-30T10:00:00Z"},
                "status": {"phase": "Completed", "completionTimestamp": "2025-12-30T10:05:00Z"},
            },
        ]

        validator.run(mock_kube_client)

        critical_failures = reporter.critical_failures()
        assert len(critical_failures) == 1
        assert critical_failures[0]["check"] == "Backup status"
        assert "backup(s) in progress after waiting" in critical_failures[0]["message"]
        assert "backup-a" in critical_failures[0]["message"]
        validator._wait_for_backups_complete.assert_called_once_with(mock_kube_client, ["backup-a"])

    def test_backup_status_fails_when_backups_disappear_after_wait(self, reporter, mock_kube_client):
        """Test critical failure when refresh finds no backups after waiting for completion."""
        validator = BackupValidator(reporter)
        validator._wait_for_backups_complete = Mock(return_value=[])

        mock_kube_client.list_custom_resources.side_effect = [
            [
                {
                    "metadata": {"name": "backup-a", "creationTimestamp": "2025-12-31T10:00:00Z"},
                    "status": {"phase": "InProgress"},
                }
            ],
            [],
        ]

        validator.run(mock_kube_client)

        critical_failures = reporter.critical_failures()
        assert len(critical_failures) == 1
        assert critical_failures[0]["check"] == "Backup status"
        assert "no backups found after waiting" in reporter.results[-1]["message"]
        validator._wait_for_backups_complete.assert_called_once_with(mock_kube_client, ["backup-a"])

    def test_latest_backup_failed(self, reporter, mock_kube_client):
        """Test critical failure when latest backup failed."""
        validator = BackupValidator(reporter)
        # Mock backups with failed latest backup
        mock_kube_client.list_custom_resources.return_value = [
            {
                "metadata": {"name": "backup-failed", "creationTimestamp": "2025-12-31T10:00:00Z"},
                "status": {"phase": "Failed"},
            },
            {
                "metadata": {"name": "backup-completed", "creationTimestamp": "2025-12-30T10:00:00Z"},
                "status": {"phase": "Completed", "completionTimestamp": "2025-12-30T10:05:00Z"},
            },
        ]

        validator.run(mock_kube_client)

        # Should have critical failure about failed backup
        results = reporter.results
        assert len(results) == 1
        assert results[0]["passed"] is False
        assert results[0]["critical"] is True
        assert "unexpected state: Failed" in results[0]["message"]
        assert "backup-failed" in results[0]["message"]

    def test_latest_backup_completed_fresh(self, reporter, mock_kube_client):
        """Test success with fresh completed backup."""
        validator = BackupValidator(reporter)
        # Mock fresh completed backup (very recent, less than 1 hour old)
        # Use current time to ensure it's detected as fresh
        now = datetime.now(timezone.utc)
        recent_time = (now - timedelta(minutes=5)).replace(second=0, microsecond=0).isoformat().replace("+00:00", "Z")

        mock_kube_client.list_custom_resources.return_value = [
            {
                "metadata": {"name": "backup-fresh", "creationTimestamp": recent_time},
                "status": {"phase": "Completed", "completionTimestamp": recent_time},
            }
        ]

        validator.run(mock_kube_client)

        # Should have success result with fresh indicator
        results = reporter.results
        assert len(results) == 1
        assert results[0]["check"] == "Backup status"
        assert results[0]["passed"] is True
        assert results[0]["critical"] is True
        assert "backup-fresh completed successfully" in results[0]["message"]
        assert "FRESH" in results[0]["message"]

    def test_latest_backup_completed_old(self, reporter, mock_kube_client):
        """Test success with old completed backup (shows age warning)."""
        validator = BackupValidator(reporter)
        # Mock old completed backup (more than 24 hours)
        mock_kube_client.list_custom_resources.return_value = [
            {
                "metadata": {"name": "backup-old", "creationTimestamp": "2025-12-28T10:00:00Z"},
                "status": {"phase": "Completed", "completionTimestamp": "2025-12-28T10:05:00Z"},
            }
        ]

        validator.run(mock_kube_client)

        # Should have success result but with age warning
        results = reporter.results
        assert len(results) == 1
        assert results[0]["check"] == "Backup status"
        assert results[0]["passed"] is True
        assert results[0]["critical"] is True
        assert "backup-old completed successfully" in results[0]["message"]
        assert "consider running a fresh backup" in results[0]["message"]

    def test_api_error_handling(self, reporter, mock_kube_client):
        """Test error handling when API call fails."""
        validator = BackupValidator(reporter)
        # Mock API exception
        mock_kube_client.list_custom_resources.side_effect = RuntimeError("API error")

        validator.run(mock_kube_client)

        # Should have critical failure result
        results = reporter.results
        assert len(results) == 1
        assert results[0]["check"] == "Backup status"
        assert results[0]["passed"] is False
        assert results[0]["critical"] is True
        assert "error checking backups: API error" in results[0]["message"]


class TestBackupScheduleValidator:
    """Tests for BackupScheduleValidator."""

    def test_no_backup_schedule_found(self, reporter, mock_kube_client):
        """Test critical failure when no BackupSchedule exists."""
        validator = BackupScheduleValidator(reporter)
        # Mock empty backup schedule list
        mock_kube_client.list_custom_resources.return_value = []

        validator.run(mock_kube_client)

        # Should have critical failure result
        results = reporter.results
        assert len(results) == 1
        assert results[0]["check"] == "BackupSchedule configuration"
        assert results[0]["passed"] is False
        assert results[0]["critical"] is True
        assert "no BackupSchedule found" in results[0]["message"]

    def test_use_managed_service_account_enabled(self, reporter, mock_kube_client):
        """Test success when useManagedServiceAccount is enabled."""
        validator = BackupScheduleValidator(reporter)
        # Mock BackupSchedule with useManagedServiceAccount=true
        mock_kube_client.list_custom_resources.return_value = [
            {"metadata": {"name": "acm-backup-schedule"}, "spec": {"useManagedServiceAccount": True}}
        ]

        validator.run(mock_kube_client)

        # Should have success result
        results = reporter.results
        assert len(results) == 1
        assert results[0]["check"] == "BackupSchedule configuration"
        assert results[0]["passed"] is True
        assert results[0]["critical"] is True
        assert "useManagedServiceAccount=true" in results[0]["message"]
        assert "managed clusters will auto-reconnect" in results[0]["message"]

    def test_use_managed_service_account_disabled(self, reporter, mock_kube_client):
        """Test critical failure when useManagedServiceAccount is disabled."""
        validator = BackupScheduleValidator(reporter)
        # Mock BackupSchedule with useManagedServiceAccount=false
        mock_kube_client.list_custom_resources.return_value = [
            {"metadata": {"name": "acm-backup-schedule"}, "spec": {"useManagedServiceAccount": False}}
        ]

        validator.run(mock_kube_client)

        # Should have critical failure result
        results = reporter.results
        assert len(results) == 1
        assert results[0]["check"] == "BackupSchedule configuration"
        assert results[0]["passed"] is False
        assert results[0]["critical"] is True
        assert "useManagedServiceAccount is not enabled" in results[0]["message"]
        assert "Managed clusters will NOT auto-reconnect" in results[0]["message"]

    def test_use_managed_service_account_missing(self, reporter, mock_kube_client):
        """Test critical failure when useManagedServiceAccount field is missing."""
        validator = BackupScheduleValidator(reporter)
        # Mock BackupSchedule without useManagedServiceAccount field
        mock_kube_client.list_custom_resources.return_value = [
            {"metadata": {"name": "acm-backup-schedule"}, "spec": {}}
        ]

        validator.run(mock_kube_client)

        # Should have critical failure result (defaults to False)
        results = reporter.results
        assert len(results) == 1
        assert results[0]["check"] == "BackupSchedule configuration"
        assert results[0]["passed"] is False
        assert results[0]["critical"] is True
        assert "useManagedServiceAccount is not enabled" in results[0]["message"]

    def test_multiple_backup_schedules_rejected(self, reporter, mock_kube_client):
        """Test critical failure when multiple BackupSchedule resources exist (#478)."""
        validator = BackupScheduleValidator(reporter)
        mock_kube_client.list_custom_resources.return_value = [
            {"metadata": {"name": "schedule-b"}, "spec": {"useManagedServiceAccount": True}},
            {"metadata": {"name": "schedule-a"}, "spec": {"useManagedServiceAccount": True}},
        ]

        validator.run(mock_kube_client)

        results = reporter.results
        assert len(results) == 1
        assert results[0]["check"] == "BackupSchedule configuration"
        assert results[0]["passed"] is False
        assert results[0]["critical"] is True
        assert "multiple BackupSchedule resources found (schedule-a, schedule-b)" in results[0]["message"]
        assert "Refusing to choose one automatically" in results[0]["message"]

    def test_api_error_handling(self, reporter, mock_kube_client):
        """Test error handling when API call fails."""
        validator = BackupScheduleValidator(reporter)
        # Mock API exception
        mock_kube_client.list_custom_resources.side_effect = RuntimeError("API error")

        validator.run(mock_kube_client)

        # Should have critical failure result
        results = reporter.results
        assert len(results) == 1
        assert results[0]["check"] == "BackupSchedule configuration"
        assert results[0]["passed"] is False
        assert results[0]["critical"] is True
        assert "error checking BackupSchedule: API error" in results[0]["message"]


class TestBackupStorageLocationValidator:
    """Tests for BackupStorageLocationValidator."""

    def test_no_bsl_found(self, reporter, mock_kube_client):
        """Test critical failure when no BSL exists."""
        validator = BackupStorageLocationValidator(reporter)
        mock_kube_client.list_custom_resources.return_value = []

        validator.run(mock_kube_client, "primary")

        results = reporter.results
        assert len(results) == 1
        assert results[0]["check"] == "BackupStorageLocation (primary)"
        assert results[0]["passed"] is False
        assert "no BackupStorageLocation found" in results[0]["message"]

    def test_bsl_available(self, reporter, mock_kube_client):
        """Test success when BSL is Available."""
        validator = BackupStorageLocationValidator(reporter)
        mock_kube_client.list_custom_resources.return_value = [
            {"metadata": {"name": "default"}, "status": {"phase": "Available"}}
        ]

        validator.run(mock_kube_client, "secondary")

        results = reporter.results
        assert len(results) == 1
        assert results[0]["check"] == "BackupStorageLocation (secondary)"
        assert results[0]["passed"] is True
        assert "Available" in results[0]["message"]

    def test_bsl_unavailable_with_conditions(self, reporter, mock_kube_client):
        """Test failure with condition details when BSL is not Available."""
        validator = BackupStorageLocationValidator(reporter)
        mock_kube_client.list_custom_resources.return_value = [
            {
                "metadata": {"name": "bsl-1"},
                "status": {
                    "phase": "Unavailable",
                    "conditions": [
                        {
                            "type": "Available",
                            "status": "False",
                            "reason": "Unavailable",
                            "message": "credentials invalid",
                        }
                    ],
                },
            }
        ]

        validator.run(mock_kube_client, "primary")

        results = reporter.results
        assert len(results) == 1
        assert results[0]["passed"] is False
        assert "bsl-1" in results[0]["message"]
        assert "Unavailable" in results[0]["message"]
        assert "credentials invalid" in results[0]["message"]


class TestClusterDeploymentValidator:
    """Tests for ClusterDeploymentValidator."""

    def test_no_cluster_deployments(self, reporter, mock_kube_client):
        """Test that no ClusterDeployments is reported as success."""
        validator = ClusterDeploymentValidator(reporter)
        mock_kube_client.list_custom_resources.return_value = []

        validator.run(mock_kube_client)

        results = reporter.results
        assert len(results) == 1
        assert results[0]["check"] == "ClusterDeployment preserveOnDelete"
        assert results[0]["passed"] is True
        assert "no ClusterDeployments found" in results[0]["message"]

    def test_all_cluster_deployments_have_preserve(self, reporter, mock_kube_client):
        """Test success when all ClusterDeployments have preserveOnDelete=true."""
        validator = ClusterDeploymentValidator(reporter)
        mock_kube_client.list_custom_resources.return_value = [
            {"metadata": {"name": "cluster1", "namespace": "ns1"}, "spec": {"preserveOnDelete": True}},
            {"metadata": {"name": "cluster2", "namespace": "ns2"}, "spec": {"preserveOnDelete": True}},
        ]

        validator.run(mock_kube_client)

        results = reporter.results
        assert len(results) == 1
        assert results[0]["passed"] is True
        assert "2 ClusterDeployments have preserveOnDelete=true" in results[0]["message"]

    def test_cluster_deployment_missing_preserve(self, reporter, mock_kube_client):
        """Test critical failure when ClusterDeployment lacks preserveOnDelete."""
        validator = ClusterDeploymentValidator(reporter)
        mock_kube_client.list_custom_resources.return_value = [
            {"metadata": {"name": "good-cluster", "namespace": "ns1"}, "spec": {"preserveOnDelete": True}},
            {"metadata": {"name": "bad-cluster", "namespace": "ns2"}, "spec": {"preserveOnDelete": False}},
        ]

        validator.run(mock_kube_client)

        results = reporter.results
        assert len(results) == 1
        assert results[0]["passed"] is False
        assert results[0]["critical"] is True
        assert "ns2/bad-cluster" in results[0]["message"]
        assert "DESTROY" in results[0]["message"]

    @patch("modules.preflight.cluster_validators.logger")
    def test_gitops_marker_record_failure_is_non_fatal(self, mock_logger, reporter, mock_kube_client):
        """Test marker recording exceptions are logged but do not fail validation."""
        validator = ClusterDeploymentValidator(reporter)
        mock_kube_client.list_custom_resources.return_value = [
            {"metadata": {"name": "cluster1", "namespace": "ns1"}, "spec": {"preserveOnDelete": True}},
        ]

        with patch(
            "lib.gitops_detector.record_gitops_markers",
            side_effect=RuntimeError("marker error"),
        ):
            validator.run(mock_kube_client)

        results = reporter.results
        assert len(results) == 1
        assert results[0]["passed"] is True
        mock_logger.warning.assert_called_once()
        assert mock_logger.warning.call_args[0][0] == "GitOps marker recording failed for %s %s: %s"
        assert mock_logger.warning.call_args[0][1] == "ClusterDeployment"


class TestKubeconfigValidator:
    """Tests for KubeconfigValidator."""

    def test_connectivity_success(self, reporter, mock_kube_client):
        """Test that API connectivity check reports success."""
        validator = KubeconfigValidator(reporter)
        mock_kube_client.list_namespaces.return_value = {"items": []}
        mock_kube_client.context = "test-context"

        # Call the internal method directly to test it
        validator._check_connectivity(mock_kube_client, "primary")

        results = reporter.results
        assert len(results) == 1
        assert results[0]["passed"] is True
        assert "Successfully connected" in results[0]["message"]

    def test_connectivity_failure(self, reporter, mock_kube_client):
        """Test that API connectivity failure is reported."""
        validator = KubeconfigValidator(reporter)
        mock_kube_client.list_namespaces.side_effect = RuntimeError("Connection refused")

        validator._check_connectivity(mock_kube_client, "primary")

        results = reporter.results
        assert len(results) == 1
        assert results[0]["passed"] is False
        assert results[0]["critical"] is True
        assert "Cannot connect" in results[0]["message"]

    def test_connectivity_failure_full_restore_adds_extra_message(self, reporter, mock_kube_client):
        """Test that full-restore method adds extra context on primary connectivity failure."""
        validator = KubeconfigValidator(reporter)
        validator.method = "full"
        mock_kube_client.list_namespaces.side_effect = RuntimeError("timeout")

        validator._check_connectivity(mock_kube_client, "primary")

        results = reporter.results
        assert results[0]["passed"] is False
        assert "Full-restore" in results[0]["message"]

    def test_connectivity_failure_secondary_no_extra_message(self, reporter, mock_kube_client):
        """Test that secondary hub connectivity failure has no full-restore extra message."""
        validator = KubeconfigValidator(reporter)
        validator.method = "full"
        mock_kube_client.list_namespaces.side_effect = RuntimeError("timeout")

        validator._check_connectivity(mock_kube_client, "secondary")

        results = reporter.results
        assert results[0]["passed"] is False
        assert "Full-restore" not in results[0]["message"]

    def test_run_calls_all_checks(self, reporter, mock_kube_client):
        """Test that run() invokes connectivity, duplicate users, and token checks."""
        validator = KubeconfigValidator(reporter)
        mock_kube_client.list_namespaces.return_value = {"items": []}
        mock_kube_client.context = "test-ctx"

        with patch.object(validator, "_check_duplicate_users"), patch.object(validator, "_check_token_expiration"):
            validator.run(mock_kube_client, mock_kube_client, method="passive")

        assert validator.method == "passive"
        conn_results = [r for r in reporter.results if "Connectivity" in r["check"]]
        assert len(conn_results) == 2

    @patch("modules.preflight.version_validators.k8s_config", create=True)
    def test_check_duplicate_users_no_duplicates(self, mock_k8s_config, reporter, mock_kube_client):
        """Test duplicate user check when no duplicates exist."""
        validator = KubeconfigValidator(reporter)
        mock_kube_client.context = "hub1"

        with patch("kubernetes.config.list_kube_config_contexts") as mock_list:
            mock_list.return_value = (
                [
                    {"name": "hub1", "context": {"user": "user-a"}},
                    {"name": "hub2", "context": {"user": "user-b"}},
                ],
                {"name": "hub1"},
            )
            other_client = Mock()
            other_client.context = "hub2"
            validator._check_duplicate_users(mock_kube_client, other_client)

        dup_results = [r for r in reporter.results if "User Names" in r["check"]]
        assert dup_results[0]["passed"] is True

    @patch("modules.preflight.version_validators.k8s_config", create=True)
    def test_check_duplicate_users_with_collision(self, mock_k8s_config, reporter, mock_kube_client):
        """Test duplicate user check detects collision affecting our contexts."""
        validator = KubeconfigValidator(reporter)
        mock_kube_client.context = "hub1"

        with patch("kubernetes.config.list_kube_config_contexts") as mock_list:
            mock_list.return_value = (
                [
                    {"name": "hub1", "context": {"user": "same-user"}},
                    {"name": "hub2", "context": {"user": "same-user"}},
                ],
                {"name": "hub1"},
            )
            other_client = Mock()
            other_client.context = "hub2"
            validator._check_duplicate_users(mock_kube_client, other_client)

        dup_results = [r for r in reporter.results if "User Names" in r["check"]]
        assert dup_results[0]["passed"] is False
        assert "credential collision" in dup_results[0]["message"]

    @patch("modules.preflight.version_validators.k8s_config", create=True)
    def test_check_duplicate_users_exception(self, mock_k8s_config, reporter, mock_kube_client):
        """Test duplicate user check handles exceptions gracefully."""
        validator = KubeconfigValidator(reporter)
        mock_kube_client.context = "hub1"

        with patch("kubernetes.config.list_kube_config_contexts") as mock_list:
            mock_list.side_effect = Exception("kubeconfig error")
            other_client = Mock()
            other_client.context = "hub2"
            validator._check_duplicate_users(mock_kube_client, other_client)

        dup_results = [r for r in reporter.results if "User Names" in r["check"]]
        assert dup_results[0]["passed"] is False
        assert "error" in dup_results[0]["message"]

    def test_check_token_expiration_no_bearer(self, reporter, mock_kube_client):
        """Test token check when no Bearer token is present."""
        validator = KubeconfigValidator(reporter)
        mock_kube_client.context = "test-ctx"

        with patch("kubernetes.config.load_kube_config"), patch(
            "kubernetes.client.Configuration.get_default_copy"
        ) as mock_config:
            cfg = Mock()
            cfg.api_key = {"authorization": "Basic abc123"}
            mock_config.return_value = cfg

            validator._check_token_expiration(mock_kube_client, "primary")

        token_results = [r for r in reporter.results if "Token" in r["check"]]
        assert token_results[0]["passed"] is True
        assert "No Bearer token" in token_results[0]["message"]

    def test_check_token_expiration_valid_jwt(self, reporter, mock_kube_client):
        """Test token check with a valid JWT that has future expiry."""
        import base64
        import json
        import time

        validator = KubeconfigValidator(reporter)
        mock_kube_client.context = "test-ctx"

        # Create a JWT with exp claim 24 hours from now
        payload = {"exp": int(time.time()) + 86400}
        payload_b64 = base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip("=")
        fake_jwt = f"header.{payload_b64}.signature"

        with patch("kubernetes.config.load_kube_config"), patch(
            "kubernetes.client.Configuration.get_default_copy"
        ) as mock_config:
            cfg = Mock()
            cfg.api_key = {"authorization": f"Bearer {fake_jwt}"}
            mock_config.return_value = cfg

            validator._check_token_expiration(mock_kube_client, "primary")

        token_results = [r for r in reporter.results if "Token" in r["check"]]
        assert token_results[0]["passed"] is True
        assert "valid for" in token_results[0]["message"]

    def test_check_token_expiration_expired_jwt(self, reporter, mock_kube_client):
        """Test token check with an expired JWT."""
        import base64
        import json
        import time

        validator = KubeconfigValidator(reporter)
        mock_kube_client.context = "test-ctx"

        payload = {"exp": int(time.time()) - 3600}  # Expired 1h ago
        payload_b64 = base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip("=")
        fake_jwt = f"header.{payload_b64}.signature"

        with patch("kubernetes.config.load_kube_config"), patch(
            "kubernetes.client.Configuration.get_default_copy"
        ) as mock_config:
            cfg = Mock()
            cfg.api_key = {"authorization": f"Bearer {fake_jwt}"}
            mock_config.return_value = cfg

            validator._check_token_expiration(mock_kube_client, "primary")

        token_results = [r for r in reporter.results if "Token" in r["check"]]
        assert token_results[0]["passed"] is False
        assert "expired" in token_results[0]["message"].lower()

    def test_check_token_expiration_soon_expiry(self, reporter, mock_kube_client):
        """Test token check with a JWT expiring within warning threshold."""
        import base64
        import json
        import time

        validator = KubeconfigValidator(reporter)
        mock_kube_client.context = "test-ctx"

        # Expires in 2 hours (< TOKEN_EXPIRY_WARNING_HOURS=4)
        payload = {"exp": int(time.time()) + 7200}
        payload_b64 = base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip("=")
        fake_jwt = f"header.{payload_b64}.signature"

        with patch("kubernetes.config.load_kube_config"), patch(
            "kubernetes.client.Configuration.get_default_copy"
        ) as mock_config:
            cfg = Mock()
            cfg.api_key = {"authorization": f"Bearer {fake_jwt}"}
            mock_config.return_value = cfg

            validator._check_token_expiration(mock_kube_client, "primary")

        token_results = [r for r in reporter.results if "Token" in r["check"]]
        assert token_results[0]["passed"] is True
        assert "soon" in token_results[0]["message"]

    def test_check_token_expiration_no_exp_claim(self, reporter, mock_kube_client):
        """Test token check with JWT that has no exp claim."""
        import base64
        import json

        validator = KubeconfigValidator(reporter)
        mock_kube_client.context = "test-ctx"

        payload = {"sub": "system:serviceaccount:test"}
        payload_b64 = base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip("=")
        fake_jwt = f"header.{payload_b64}.signature"

        with patch("kubernetes.config.load_kube_config"), patch(
            "kubernetes.client.Configuration.get_default_copy"
        ) as mock_config:
            cfg = Mock()
            cfg.api_key = {"authorization": f"Bearer {fake_jwt}"}
            mock_config.return_value = cfg

            validator._check_token_expiration(mock_kube_client, "primary")

        token_results = [r for r in reporter.results if "Token" in r["check"]]
        assert token_results[0]["passed"] is True
        assert "no expiration" in token_results[0]["message"].lower()

    def test_check_token_expiration_invalid_jwt_format(self, reporter, mock_kube_client):
        """Test token check with malformed JWT."""
        validator = KubeconfigValidator(reporter)
        mock_kube_client.context = "test-ctx"

        with patch("kubernetes.config.load_kube_config"), patch(
            "kubernetes.client.Configuration.get_default_copy"
        ) as mock_config:
            cfg = Mock()
            cfg.api_key = {"authorization": "Bearer not.a-valid-jwt"}
            mock_config.return_value = cfg

            validator._check_token_expiration(mock_kube_client, "primary")

        token_results = [r for r in reporter.results if "Token" in r["check"]]
        assert token_results[0]["passed"] is True
        assert "Cannot decode" in token_results[0]["message"]

    def test_check_token_expiration_exception(self, reporter, mock_kube_client):
        """Test token check handles outer exceptions gracefully."""
        validator = KubeconfigValidator(reporter)
        mock_kube_client.context = "test-ctx"

        with patch("kubernetes.config.load_kube_config", side_effect=Exception("no config")):
            validator._check_token_expiration(mock_kube_client, "primary")

        token_results = [r for r in reporter.results if "Token" in r["check"]]
        assert token_results[0]["passed"] is False
        assert "error checking token" in token_results[0]["message"]

    @pytest.mark.parametrize(
        ("delta_seconds", "expected_passed", "expected_substr"),
        [
            (86400, True, "valid for"),
            (7200, True, "soon"),
            (-3600, False, "expired"),
        ],
        ids=["valid", "soon", "expired"],
    )
    def test_check_token_expiration_supports_bearer_token_key_ge_36(
        self, reporter, mock_kube_client, delta_seconds, expected_passed, expected_substr
    ):
        """kubernetes >= 36.x stores kubeconfig tokens under api_key['BearerToken']."""
        import base64
        import json
        import time

        validator = KubeconfigValidator(reporter)
        mock_kube_client.context = "test-ctx"

        payload = {"exp": int(time.time()) + delta_seconds}
        payload_b64 = base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip("=")
        fake_jwt = f"header.{payload_b64}.signature"

        with patch("kubernetes.config.load_kube_config"), patch(
            "kubernetes.client.Configuration.get_default_copy"
        ) as mock_config:
            cfg = Mock()
            cfg.api_key = {"BearerToken": f"Bearer {fake_jwt}"}
            mock_config.return_value = cfg

            validator._check_token_expiration(mock_kube_client, "primary")

        token_results = [r for r in reporter.results if "Token" in r["check"]]
        assert len(token_results) == 1
        assert token_results[0]["passed"] is expected_passed
        assert expected_substr in token_results[0]["message"].lower()

    def test_check_token_expiration_uses_auth_settings_bearer_token(self, reporter, mock_kube_client):
        """Extract BearerToken from Configuration.auth_settings() when populated."""
        import base64
        import json
        import time

        validator = KubeconfigValidator(reporter)
        mock_kube_client.context = "test-ctx"

        payload = {"exp": int(time.time()) + 86400}
        payload_b64 = base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip("=")
        fake_jwt = f"header.{payload_b64}.signature"

        with patch("kubernetes.config.load_kube_config"), patch(
            "kubernetes.client.Configuration.get_default_copy"
        ) as mock_config:
            cfg = Mock()
            cfg.auth_settings.return_value = {"BearerToken": {"value": f"Bearer {fake_jwt}"}}
            cfg.api_key = {}
            mock_config.return_value = cfg

            validator._check_token_expiration(mock_kube_client, "primary")

        token_results = [r for r in reporter.results if "Token" in r["check"]]
        assert token_results[0]["passed"] is True
        assert "valid for" in token_results[0]["message"]

    def test_check_token_expiration_supports_api_key_prefix_for_bearer_token(self, reporter, mock_kube_client):
        """Compose api_key_prefix + api_key when prefix is separated from raw token."""
        import base64
        import json
        import time

        validator = KubeconfigValidator(reporter)
        mock_kube_client.context = "test-ctx"

        payload = {"exp": int(time.time()) - 300}
        payload_b64 = base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip("=")
        fake_jwt = f"header.{payload_b64}.signature"

        with patch("kubernetes.config.load_kube_config"), patch(
            "kubernetes.client.Configuration.get_default_copy"
        ) as mock_config:
            cfg = Mock()
            cfg.api_key = {"BearerToken": fake_jwt}
            cfg.api_key_prefix = {"BearerToken": "Bearer"}
            mock_config.return_value = cfg

            validator._check_token_expiration(mock_kube_client, "primary")

        token_results = [r for r in reporter.results if "Token" in r["check"]]
        assert token_results[0]["passed"] is False
        assert "expired" in token_results[0]["message"].lower()

    @pytest.mark.parametrize(
        ("delta_seconds", "expected_passed", "expected_substr"),
        [(86400, True, "valid for"), (-3600, False, "expired")],
        ids=["real-valid", "real-expired"],
    )
    def test_check_token_expiration_real_kubeconfig_loader_without_mocked_config(
        self, tmp_path, monkeypatch, reporter, mock_kube_client, delta_seconds, expected_passed, expected_substr
    ):
        """Exercise real kubernetes.config.load_kube_config against a temp kubeconfig."""
        import base64
        import json
        import time

        import yaml
        from kubernetes import client as k8s_client

        payload = {"exp": int(time.time()) + delta_seconds}
        payload_b64 = base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip("=")
        jwt_token = f"header.{payload_b64}.signature"

        kubeconfig_path = tmp_path / "kubeconfig"
        kubeconfig_path.write_text(
            yaml.safe_dump(
                {
                    "apiVersion": "v1",
                    "kind": "Config",
                    "clusters": [{"name": "c1", "cluster": {"server": "https://127.0.0.1:6443"}}],
                    "contexts": [{"name": "ctx-real", "context": {"cluster": "c1", "user": "u1"}}],
                    "users": [{"name": "u1", "user": {"token": jwt_token}}],
                },
                sort_keys=False,
            ),
            encoding="utf-8",
        )
        monkeypatch.setenv("KUBECONFIG", str(kubeconfig_path))
        monkeypatch.setattr("kubernetes.config.kube_config.KUBE_CONFIG_DEFAULT_LOCATION", str(kubeconfig_path))
        previous_default = getattr(k8s_client.Configuration, "_default", None)
        k8s_client.Configuration.set_default(None)
        try:
            validator = KubeconfigValidator(reporter)
            mock_kube_client.context = "ctx-real"
            validator._check_token_expiration(mock_kube_client, "primary")
        finally:
            k8s_client.Configuration.set_default(previous_default)

        token_results = [r for r in reporter.results if "Token" in r["check"]]
        assert len(token_results) == 1
        assert token_results[0]["passed"] is expected_passed
        assert expected_substr in token_results[0]["message"].lower()

    def test_check_token_expiration_out_of_range_exp_preserves_legacy_warning(self, reporter, mock_kube_client):
        """Out-of-range exp timestamps (e.g. year 10000) preserve the legacy decode warning."""
        import base64
        import json

        validator = KubeconfigValidator(reporter)
        mock_kube_client.context = "test-ctx"

        payload = {"exp": 253402300800}
        payload_b64 = base64.urlsafe_b64encode(json.dumps(payload).encode()).decode().rstrip("=")
        fake_jwt = f"header.{payload_b64}.signature"

        with patch("kubernetes.config.load_kube_config"), patch(
            "kubernetes.client.Configuration.get_default_copy"
        ) as mock_config:
            cfg = Mock()
            cfg.api_key = {"BearerToken": f"Bearer {fake_jwt}"}
            cfg.api_key_prefix = {}
            mock_config.return_value = cfg

            validator._check_token_expiration(mock_kube_client, "primary")

        token_results = [r for r in reporter.results if "Token" in r["check"]]
        assert len(token_results) == 1
        assert token_results[0]["passed"] is True
        assert token_results[0]["critical"] is False
        assert "Cannot decode token expiration" in token_results[0]["message"]


class TestHubComponentValidator:
    """Tests for HubComponentValidator."""

    def test_oadp_velero_pods_found(self, reporter, mock_kube_client):
        """Test success when Velero pods are found."""
        validator = HubComponentValidator(reporter)
        mock_kube_client.namespace_exists.return_value = True
        mock_kube_client.get_pods.return_value = [
            {"metadata": {"name": "velero-pod-1"}},
            {"metadata": {"name": "velero-pod-2"}},
        ]
        mock_kube_client.get_custom_resource.return_value = {"status": {"phase": "Ready"}}

        validator.run(mock_kube_client, "primary")

        oadp_results = [r for r in reporter.results if "OADP" in r["check"]]
        assert len(oadp_results) >= 1
        assert oadp_results[0]["passed"] is True
        assert "2 Velero pod(s)" in oadp_results[0]["message"]

    def test_oadp_namespace_missing(self, reporter, mock_kube_client):
        """Test critical failure when backup namespace doesn't exist."""
        validator = HubComponentValidator(reporter)
        mock_kube_client.namespace_exists.return_value = False

        validator.run(mock_kube_client, "primary")

        results = reporter.results
        oadp_results = [r for r in results if "OADP" in r["check"]]
        assert len(oadp_results) >= 1
        assert oadp_results[0]["passed"] is False


class TestAutoImportStrategyValidator:
    """Tests for AutoImportStrategyValidator."""

    def test_sync_strategy_with_old_acm_version(self, reporter, mock_kube_client):
        """Test that sync strategy is flagged on old ACM versions."""
        validator = AutoImportStrategyValidator(reporter)
        mock_kube_client.get_configmap.return_value = {"data": {"AUTO_IMPORT_STRATEGY": "Sync"}}

        # Test with version below 2.12 where sync wasn't supported
        validator.run(mock_kube_client, mock_kube_client, "2.11.0", "2.11.0")

        results = reporter.results
        # Should have some results about auto-import strategy
        strategy_results = [
            r for r in results if "auto-import" in r["check"].lower() or "strategy" in r["check"].lower()
        ]
        # At minimum, ensure we emitted at least one strategy-related result
        assert strategy_results


class TestNamespaceValidator:
    """Tests for NamespaceValidator."""

    def test_namespace_exists_on_both_hubs(self, reporter, mock_kube_client):
        """Test success when required namespaces exist on both hubs."""
        validator = NamespaceValidator(reporter)
        mock_kube_client.namespace_exists.return_value = True

        validator.run(mock_kube_client, mock_kube_client)

        # Should have 4 results (2 namespaces x 2 hubs)
        results = reporter.results
        assert len(results) == 4
        assert all(r["passed"] is True for r in results)

    def test_namespace_missing_on_primary(self, reporter, mock_kube_client):
        """Test critical failure when namespace missing on primary."""
        validator = NamespaceValidator(reporter)
        # First call (primary check) returns False, subsequent return True
        mock_kube_client.namespace_exists.side_effect = [False, True, True, True]

        validator.run(mock_kube_client, mock_kube_client)

        results = reporter.results
        failed = [r for r in results if not r["passed"]]
        assert len(failed) == 1
        assert failed[0]["critical"] is True
        assert "primary" in failed[0]["check"]


class TestObservabilityDetector:
    """Tests for ObservabilityDetector."""

    def test_observability_on_both_hubs(self, reporter, mock_kube_client):
        """Test detection when observability is on both hubs."""
        validator = ObservabilityDetector(reporter)
        mock_kube_client.namespace_exists.return_value = True

        result = validator.detect(mock_kube_client, mock_kube_client)

        assert result == (True, True)
        results = reporter.results
        assert len(results) == 1
        assert results[0]["passed"] is True
        assert "both hubs" in results[0]["message"]

    def test_observability_on_primary_only(self, reporter, mock_kube_client):
        """Test detection when observability is on primary only."""
        validator = ObservabilityDetector(reporter)
        mock_primary = Mock()
        mock_secondary = Mock()
        mock_primary.namespace_exists.return_value = True
        mock_secondary.namespace_exists.return_value = False

        result = validator.detect(mock_primary, mock_secondary)

        assert result == (True, False)
        results = reporter.results
        assert "primary hub only" in results[0]["message"]

    def test_no_observability(self, reporter, mock_kube_client):
        """Test detection when no observability is deployed."""
        validator = ObservabilityDetector(reporter)
        mock_kube_client.namespace_exists.return_value = False

        result = validator.detect(mock_kube_client, mock_kube_client)

        assert result == (False, False)
        results = reporter.results
        assert "not detected" in results[0]["message"]


class TestObservabilityPrereqValidator:
    """Tests for ObservabilityPrereqValidator."""

    def test_secret_present_on_secondary(self, reporter, mock_kube_client):
        """Test success when thanos object storage secret exists."""
        validator = ObservabilityPrereqValidator(reporter)
        mock_kube_client.namespace_exists.return_value = True
        mock_kube_client.secret_exists.return_value = True

        validator.run(mock_kube_client)

        results = reporter.results
        assert len(results) == 1
        assert results[0]["passed"] is True
        assert "present on secondary hub" in results[0]["message"]

    def test_secret_missing_on_secondary(self, reporter, mock_kube_client):
        """Test critical failure when thanos object storage secret missing."""
        validator = ObservabilityPrereqValidator(reporter)
        mock_kube_client.namespace_exists.return_value = True
        mock_kube_client.secret_exists.return_value = False

        validator.run(mock_kube_client)

        results = reporter.results
        assert len(results) == 1
        assert results[0]["passed"] is False
        assert results[0]["critical"] is True
        assert "missing on secondary hub" in results[0]["message"]

    def test_no_observability_namespace_skips_check(self, reporter, mock_kube_client):
        """Test that check is skipped when observability namespace doesn't exist."""
        validator = ObservabilityPrereqValidator(reporter)
        mock_kube_client.namespace_exists.return_value = False

        validator.run(mock_kube_client)

        # Should not add any results when namespace doesn't exist
        results = reporter.results
        assert len(results) == 0

    @pytest.mark.parametrize(
        "error",
        [
            pytest.param(
                ApiException(
                    http_resp=Mock(status=403, reason="Forbidden", data=b"secret-read-sentinel", getheaders=dict)
                ),
                id="forbidden",
            ),
            pytest.param(MaxRetryError(pool=None, url="/api/v1", reason="secret-read-sentinel"), id="transport"),
        ],
    )
    def test_unreadable_secret_is_a_critical_failure(self, reporter, mock_kube_client, error, caplog):
        """A Secret read that proves neither presence nor absence fails critically (#432)."""
        validator = ObservabilityPrereqValidator(reporter)
        mock_kube_client.namespace_exists.return_value = True
        mock_kube_client.secret_exists.side_effect = error

        with caplog.at_level(logging.DEBUG, logger="acm_switchover"):
            validator.run(mock_kube_client)

        assert "Unable to read the Observability object storage secret" in caplog.text
        assert "secret-read-sentinel" not in caplog.text

        assert reporter.results == [
            {
                "check": "Observability object storage secret",
                "passed": False,
                "message": "thanos-object-storage could not be read on secondary hub",
                "critical": True,
            }
        ]
        assert "secret-read-sentinel" not in repr(reporter.results)

    def test_unreadable_namespace_is_not_reported_as_the_secret_check(self, reporter, mock_kube_client):
        """Decision 2A wraps only the Secret read: a failed Namespace read still propagates (#432)."""
        validator = ObservabilityPrereqValidator(reporter)
        mock_kube_client.namespace_exists.side_effect = ApiException(status=403, reason="Forbidden")

        with pytest.raises(ApiException):
            validator.run(mock_kube_client)

        assert reporter.results == []
        mock_kube_client.secret_exists.assert_not_called()


class TestToolingValidator:
    """Tests for ToolingValidator."""

    @patch("modules.preflight.namespace_validators.shutil.which")
    def test_oc_found(self, mock_which, reporter):
        """Test success when oc is found in PATH."""
        mock_which.side_effect = lambda cmd: "/usr/bin/oc" if cmd == "oc" else None

        validator = ToolingValidator(reporter)
        validator.run()

        results = reporter.results
        cli_result = next(r for r in results if r["check"] == "Cluster CLI")
        assert cli_result["passed"] is True
        assert "oc found" in cli_result["message"]

    @patch("modules.preflight.namespace_validators.shutil.which")
    def test_kubectl_found_when_oc_missing(self, mock_which, reporter):
        """Test success when kubectl is found but oc is missing."""
        mock_which.side_effect = lambda cmd: "/usr/bin/kubectl" if cmd == "kubectl" else None

        validator = ToolingValidator(reporter)
        validator.run()

        results = reporter.results
        cli_result = next(r for r in results if r["check"] == "Cluster CLI")
        assert cli_result["passed"] is True
        assert "kubectl found" in cli_result["message"]

    @patch("modules.preflight.namespace_validators.shutil.which")
    def test_no_cli_tools(self, mock_which, reporter):
        """Test critical failure when neither oc nor kubectl is found."""
        mock_which.return_value = None

        validator = ToolingValidator(reporter)
        validator.run()

        results = reporter.results
        cli_result = next(r for r in results if r["check"] == "Cluster CLI")
        assert cli_result["passed"] is False
        assert cli_result["critical"] is True
        assert "Neither oc nor kubectl found" in cli_result["message"]


class TestPassiveSyncValidator:
    """Tests for PassiveSyncValidator."""

    def test_passive_sync_enabled(self, reporter, mock_kube_client):
        """Test success when passive sync is enabled."""
        validator = PassiveSyncValidator(reporter)
        mock_kube_client.list_custom_resources.return_value = [
            {
                "metadata": {"name": "restore-acm-passive-sync"},
                "spec": {"syncRestoreWithNewBackups": True},
                "status": {"phase": "Enabled", "lastMessage": "Sync active"},
            }
        ]

        validator.run(mock_kube_client)

        results = reporter.results
        assert len(results) == 1
        assert results[0]["passed"] is True
        assert "Enabled" in results[0]["message"]

    def test_passive_sync_finished(self, reporter, mock_kube_client):
        """Test success when passive sync finished."""
        validator = PassiveSyncValidator(reporter)
        mock_kube_client.list_custom_resources.return_value = [
            {
                "metadata": {"name": "restore-acm-passive-sync"},
                "spec": {"syncRestoreWithNewBackups": True},
                "status": {"phase": "Finished", "lastMessage": "Sync completed"},
            }
        ]

        validator.run(mock_kube_client)

        results = reporter.results
        assert len(results) == 1
        assert results[0]["passed"] is True

    def test_passive_sync_running(self, reporter, mock_kube_client):
        """Test success when passive sync is actively running (transient state during sync)."""
        validator = PassiveSyncValidator(reporter)
        mock_kube_client.list_custom_resources.return_value = [
            {
                "metadata": {"name": "restore-acm-passive-sync"},
                "spec": {"syncRestoreWithNewBackups": True},
                "status": {"phase": "Running", "lastMessage": "Velero restore executing"},
            }
        ]

        validator.run(mock_kube_client)

        results = reporter.results
        assert len(results) == 1
        assert results[0]["passed"] is True
        assert "Running" in results[0]["message"]

    def test_passive_sync_unknown_is_not_activation_ready(self, reporter, mock_kube_client):
        """Unknown is not activation-ready and must not pass preflight."""
        validator = PassiveSyncValidator(reporter)
        mock_kube_client.list_custom_resources.return_value = [
            {
                "metadata": {"name": "restore-acm-passive-sync"},
                "spec": {"syncRestoreWithNewBackups": True},
                "status": {"phase": "Unknown", "lastMessage": "Unknown status for Velero restore"},
            }
        ]

        validator.run(mock_kube_client)

        results = reporter.results
        assert len(results) == 1
        assert results[0]["passed"] is False
        assert "Unknown" in results[0]["message"]
        assert "Wait for the Restore to reach" in results[0]["message"]

    def test_passive_restore_finished_with_errors_already_available_is_benign(self, reporter, mock_kube_client):
        """Test benign FinishedWithErrors restore messages are treated as ready."""
        validator = PassiveSyncValidator(reporter)
        mock_kube_client.list_custom_resources.return_value = [
            {
                "metadata": {"name": "restore-acm-passive-sync"},
                "spec": {"syncRestoreWithNewBackups": True},
                "status": {
                    "phase": "FinishedWithErrors",
                    "messages": ["ManagedCluster cluster-a already available"],
                },
            }
        ]

        validator.run(mock_kube_client)

        results = reporter.results
        assert len(results) == 1
        assert results[0]["check"] == "Passive sync restore"
        assert results[0]["passed"] is True
        assert "clusters already available" in results[0]["message"]

    def test_passive_restore_finished_with_errors_loose_already_available_is_critical(self, reporter, mock_kube_client):
        """Loose already-available substrings are not benign FinishedWithErrors messages."""
        validator = PassiveSyncValidator(reporter)
        mock_kube_client.list_custom_resources.return_value = [
            {
                "metadata": {"name": "restore-acm-passive-sync"},
                "spec": {"syncRestoreWithNewBackups": True},
                "status": {
                    "phase": "FinishedWithErrors",
                    "lastMessage": "Velero restore failed",
                    "messages": ["cluster already available"],
                },
            }
        ]

        validator.run(mock_kube_client)

        results = reporter.results
        assert len(results) == 1
        assert results[0]["check"] == "Passive sync restore"
        assert results[0]["passed"] is False
        assert results[0]["critical"] is True
        assert "FinishedWithErrors" in results[0]["message"]

    def test_passive_restore_finished_with_errors_real_failure_is_critical(self, reporter, mock_kube_client):
        """Test real FinishedWithErrors restore messages remain critical failures."""
        validator = PassiveSyncValidator(reporter)
        mock_kube_client.list_custom_resources.return_value = [
            {
                "metadata": {"name": "restore-acm-passive-sync"},
                "spec": {"syncRestoreWithNewBackups": True},
                "status": {
                    "phase": "FinishedWithErrors",
                    "lastMessage": "PVC restore failed",
                    "messages": ["PVC restore failed"],
                },
            }
        ]

        validator.run(mock_kube_client)

        results = reporter.results
        assert len(results) == 1
        assert results[0]["check"] == "Passive sync restore"
        assert results[0]["passed"] is False
        assert results[0]["critical"] is True
        assert "PVC restore failed" in results[0]["message"]
        assert "FinishedWithErrors" in results[0]["message"]
        critical_failures = reporter.critical_failures()
        assert len(critical_failures) == 1
        assert critical_failures[0]["check"] == "Passive sync restore"
        assert critical_failures[0]["message"] == results[0]["message"]

    def test_passive_sync_conventional_name_without_sync_flag_not_found(self, reporter, mock_kube_client):
        """Conventional restore name is rejected unless syncRestoreWithNewBackups is true."""
        validator = PassiveSyncValidator(reporter)
        mock_kube_client.context = "secondary"
        mock_kube_client.list_custom_resources.return_value = [
            {
                "metadata": {"name": "restore-acm-passive-sync"},
                "spec": {},
                "status": {"phase": "Enabled", "lastMessage": "Sync active"},
            }
        ]

        validator.run(mock_kube_client)

        results = reporter.results
        assert len(results) == 1
        assert results[0]["check"] == "Passive sync restore"
        assert results[0]["passed"] is False
        assert "No passive sync restore found" in results[0]["message"]
        assert "spec.syncRestoreWithNewBackups=true" in results[0]["message"]

    def test_passive_sync_not_found(self, reporter, mock_kube_client):
        """Test critical failure when passive sync restore not found."""
        validator = PassiveSyncValidator(reporter)
        mock_kube_client.context = "secondary"
        mock_kube_client.list_custom_resources.return_value = []
        mock_kube_client.get_custom_resource.return_value = None

        validator.run(mock_kube_client)

        results = reporter.results
        assert len(results) == 1
        assert results[0]["passed"] is False
        assert results[0]["critical"] is True
        assert "No passive sync restore found" in results[0]["message"]

    def test_passive_sync_unexpected_phase(self, reporter, mock_kube_client):
        """Test critical failure when passive sync in unexpected state."""
        validator = PassiveSyncValidator(reporter)
        mock_kube_client.list_custom_resources.return_value = [
            {
                "metadata": {"name": "restore-acm-passive-sync"},
                "spec": {"syncRestoreWithNewBackups": True},
                "status": {"phase": "Failed", "lastMessage": "Sync failed"},
            }
        ]

        validator.run(mock_kube_client)

        results = reporter.results
        assert len(results) == 1
        assert results[0]["passed"] is False
        assert "unexpected state" in results[0]["message"]

    def test_passive_sync_surfaces_velero_validation_errors(self, reporter, mock_kube_client):
        """Test that Velero validation errors are surfaced when referenced by ACM restore message."""
        validator = PassiveSyncValidator(reporter)
        mock_kube_client.context = "secondary"
        mock_kube_client.list_custom_resources.return_value = [
            {
                "metadata": {"name": "restore-acm-passive-sync"},
                "spec": {"syncRestoreWithNewBackups": True},
                "status": {
                    "phase": "Error",
                    "lastMessage": "Velero restore restore-acm-passive-sync-acm-resources-schedule-123 has failed validation",
                },
            }
        ]
        mock_kube_client.get_custom_resource.return_value = {
            "status": {
                "phase": "FailedValidation",
                "validationErrors": ["the BSL acm-backup-dpa-1 is unavailable"],
            }
        }

        validator.run(mock_kube_client)

        results = reporter.results
        assert len(results) == 1
        assert results[0]["passed"] is False
        assert "validationErrors" in results[0]["message"]
        assert "acm-backup-dpa-1" in results[0]["message"]


class TestManagedClusterBackupValidator:
    """Tests for ManagedClusterBackupValidator."""

    @pytest.mark.parametrize(
        ("condition", "valid"),
        [
            pytest.param({"type": "ManagedClusterJoined", "status": True}, False, id="boolean-status"),
            pytest.param({"status": "True"}, False, id="missing-type"),
            pytest.param({"type": "ManagedClusterJoined", "status": "true"}, False, id="invalid-status"),
            pytest.param({"type": "ManagedClusterJoined", "status": "False"}, True, id="not-joined"),
            pytest.param({"type": "ManagedClusterJoined", "status": "Unknown"}, True, id="unknown"),
        ],
    )
    def test_backup_checks_validate_condition_fields(self, reporter, mock_kube_client, condition, valid):
        validator = ManagedClusterBackupValidator(reporter)
        managed_clusters = [{"metadata": {"name": "cluster-a"}, "status": {"conditions": [condition]}}]

        validator.run(mock_kube_client, managed_clusters)

        mock_kube_client.list_custom_resources.assert_not_called()
        if valid:
            (result,) = reporter.results
            assert result["check"] == "ManagedClusters in backup"
            assert result["passed"] is True
        else:
            assert {result["check"] for result in reporter.results} == {
                "ManagedClusters in backup",
                "Clusters imported after backup",
            }
            for result in reporter.results:
                assert result["passed"] is False and result["critical"] is True
                assert "malformed_inventory" in result["message"]

    def test_no_joined_clusters(self, reporter, mock_kube_client):
        """Test that no joined clusters is handled with info message."""
        validator = ManagedClusterBackupValidator(reporter)
        managed_clusters = [{"metadata": {"name": "local-cluster"}}]

        validator.run(mock_kube_client, managed_clusters)

        results = reporter.results
        assert len(results) == 1
        assert results[0]["passed"] is True
        assert results[0]["critical"] is False
        assert "no joined ManagedClusters" in results[0]["message"]

    def test_warns_when_cluster_created_after_backup(self, reporter, mock_kube_client):
        """Test that validator warns about clusters created after the latest backup.

        This ensures clusters imported after the last backup are flagged, as they
        would be lost during switchover.
        """
        validator = ManagedClusterBackupValidator(reporter)

        # Mock joined managed clusters (one created before backup, one after)
        managed_clusters, backups = (
            [
                {
                    "metadata": {"name": "cluster-before", "creationTimestamp": "2025-12-01T10:00:00Z"},
                    "status": {"conditions": [{"type": "ManagedClusterJoined", "status": "True"}]},
                },
                {
                    "metadata": {"name": "cluster-after", "creationTimestamp": "2025-12-15T10:00:00Z"},
                    "status": {"conditions": [{"type": "ManagedClusterJoined", "status": "True"}]},
                },
            ],
            [
                {
                    "metadata": {
                        "name": "acm-managed-clusters-schedule-20251210100000",
                        "creationTimestamp": "2025-12-10T10:00:00Z",
                        "labels": {"cluster.open-cluster-management.io/backup-schedule-type": "managedClusters"},
                    },
                    "status": {"phase": "Completed", "completionTimestamp": "2025-12-10T10:05:00Z"},
                },
            ],
        )
        mock_kube_client.list_custom_resources.return_value = backups

        # Mock get_custom_resource for individual cluster lookups
        def get_cluster(group, version, plural, name):
            if name == "cluster-before":
                return {"metadata": {"name": "cluster-before", "creationTimestamp": "2025-12-01T10:00:00Z"}}
            elif name == "cluster-after":
                return {"metadata": {"name": "cluster-after", "creationTimestamp": "2025-12-15T10:00:00Z"}}
            return None

        mock_kube_client.get_custom_resource.side_effect = get_cluster

        validator.run(mock_kube_client, managed_clusters)

        # Should have a critical failure result about cluster-after
        results = reporter.results
        warning_results = [r for r in results if "after backup" in r.get("check", "").lower()]
        assert len(warning_results) == 1
        assert warning_results[0]["passed"] is False
        assert warning_results[0]["critical"] is True  # Critical failure - clusters will be lost
        assert "cluster-after" in warning_results[0]["message"]

    def test_a_malformed_cluster_read_is_a_critical_failure_not_a_pass(self, reporter, mock_kube_client):
        """A ManagedCluster GET whose body is not a JSON object is a malformed response. It must
        reach the critical-failure handler: treating it as a timestamp problem would abandon
        the remaining clusters and report coverage as passed while a later cluster is lost."""
        from lib.kube_client import _json_object

        validator = ManagedClusterBackupValidator(reporter)
        joined = {"status": {"conditions": [{"type": "ManagedClusterJoined", "status": "True"}]}}
        managed_clusters, backups = (
            [
                {"metadata": {"name": "cluster-malformed"}, **joined},
                {"metadata": {"name": "cluster-after"}, **joined},
            ],
            [
                {
                    "metadata": {
                        "name": "acm-managed-clusters-schedule-20251210100000",
                        "creationTimestamp": "2025-12-10T10:00:00Z",
                        "labels": {"cluster.open-cluster-management.io/backup-schedule-type": "managedClusters"},
                    },
                    "status": {"phase": "Completed", "completionTimestamp": "2025-12-10T10:05:00Z"},
                },
            ],
        )
        mock_kube_client.list_custom_resources.return_value = backups

        def get_cluster(group, version, plural, name):
            if name == "cluster-malformed":
                # What KubeClient.get_custom_resource raises for a JSON `null` body.
                return _json_object(None)
            return {"metadata": {"name": "cluster-after", "creationTimestamp": "2025-12-15T10:00:00Z"}}

        mock_kube_client.get_custom_resource.side_effect = get_cluster

        validator.run(mock_kube_client, managed_clusters)

        assert not any(result["passed"] for result in reporter.results)
        assert any(result["critical"] and not result["passed"] for result in reporter.results)

    def test_an_unparseable_cluster_timestamp_does_not_skip_later_clusters(self, reporter, mock_kube_client):
        """A timestamp that cannot be parsed is skipped for that cluster only; the remaining
        clusters are still compared against the backup."""
        validator = ManagedClusterBackupValidator(reporter)
        joined = {"status": {"conditions": [{"type": "ManagedClusterJoined", "status": "True"}]}}
        managed_clusters, backups = (
            [
                {"metadata": {"name": "cluster-bad-time"}, **joined},
                {"metadata": {"name": "cluster-after"}, **joined},
            ],
            [
                {
                    "metadata": {
                        "name": "acm-managed-clusters-schedule-20251210100000",
                        "creationTimestamp": "2025-12-10T10:00:00Z",
                        "labels": {"cluster.open-cluster-management.io/backup-schedule-type": "managedClusters"},
                    },
                    "status": {"phase": "Completed", "completionTimestamp": "2025-12-10T10:05:00Z"},
                },
            ],
        )
        mock_kube_client.list_custom_resources.return_value = backups

        def get_cluster(group, version, plural, name):
            if name == "cluster-bad-time":
                return {"metadata": {"name": name, "creationTimestamp": "not-a-timestamp"}}
            return {"metadata": {"name": name, "creationTimestamp": "2025-12-15T10:00:00Z"}}

        mock_kube_client.get_custom_resource.side_effect = get_cluster

        validator.run(mock_kube_client, managed_clusters)

        after = [r for r in reporter.results if r["check"] == "Clusters imported after backup"]
        assert len(after) == 1 and after[0]["passed"] is False and after[0]["critical"] is True
        assert "cluster-after" in after[0]["message"]

    def test_no_warning_when_all_clusters_before_backup(self, reporter, mock_kube_client):
        """Test that no warning is issued when all clusters existed before the backup."""
        validator = ManagedClusterBackupValidator(reporter)

        # Mock joined managed clusters (all created before backup)
        managed_clusters, backups = (
            [
                {
                    "metadata": {"name": "cluster-1", "creationTimestamp": "2025-12-01T10:00:00Z"},
                    "status": {"conditions": [{"type": "ManagedClusterJoined", "status": "True"}]},
                },
                {
                    "metadata": {"name": "cluster-2", "creationTimestamp": "2025-12-05T10:00:00Z"},
                    "status": {"conditions": [{"type": "ManagedClusterJoined", "status": "True"}]},
                },
            ],
            [
                {
                    "metadata": {
                        "name": "acm-managed-clusters-schedule-20251210100000",
                        "creationTimestamp": "2025-12-10T10:00:00Z",
                        "labels": {"cluster.open-cluster-management.io/backup-schedule-type": "managedClusters"},
                    },
                    "status": {"phase": "Completed", "completionTimestamp": "2025-12-10T10:05:00Z"},
                },
            ],
        )
        mock_kube_client.list_custom_resources.return_value = backups

        # Mock get_custom_resource for individual cluster lookups
        def get_cluster(group, version, plural, name):
            if name == "cluster-1":
                return {"metadata": {"name": "cluster-1", "creationTimestamp": "2025-12-01T10:00:00Z"}}
            elif name == "cluster-2":
                return {"metadata": {"name": "cluster-2", "creationTimestamp": "2025-12-05T10:00:00Z"}}
            return None

        mock_kube_client.get_custom_resource.side_effect = get_cluster

        validator.run(mock_kube_client, managed_clusters)

        # Should NOT have any warning about clusters after backup
        results = reporter.results
        warning_results = [r for r in results if "after backup" in r.get("check", "").lower()]
        assert len(warning_results) == 0

    def test_ignores_backups_with_non_mapping_labels(self, reporter, mock_kube_client):
        """Malformed backup labels should not prevent finding valid managed-clusters backups."""
        validator = ManagedClusterBackupValidator(reporter)

        managed_clusters, backups = (
            [
                {
                    "metadata": {"name": "cluster-1", "creationTimestamp": "2025-12-01T10:00:00Z"},
                    "status": {"conditions": [{"type": "ManagedClusterJoined", "status": "True"}]},
                }
            ],
            [
                {
                    "metadata": {
                        "name": "backup-with-invalid-labels",
                        "creationTimestamp": "2025-12-11T10:00:00Z",
                        "labels": ["not", "a", "mapping"],
                    },
                    "status": {"phase": "Completed", "completionTimestamp": "2025-12-11T10:05:00Z"},
                },
                {
                    "metadata": {
                        "name": "acm-managed-clusters-schedule-20251210100000",
                        "creationTimestamp": "2025-12-10T10:00:00Z",
                        "labels": {ACM_BACKUP_SCHEDULE_TYPE_LABEL: "managedClusters"},
                    },
                    "status": {"phase": "Completed", "completionTimestamp": "2025-12-10T10:05:00Z"},
                },
            ],
        )
        mock_kube_client.list_custom_resources.return_value = backups
        mock_kube_client.get_custom_resource.return_value = {
            "metadata": {"name": "cluster-1", "creationTimestamp": "2025-12-01T10:00:00Z"}
        }

        validator.run(mock_kube_client, managed_clusters)

        results = reporter.results
        assert len(results) == 1
        assert results[0]["check"] == "ManagedClusters in backup"
        assert results[0]["passed"] is True
        assert "latest backup completed successfully" in results[0]["message"]


class TestVersionValidator:
    """Tests for VersionValidator."""

    @staticmethod
    def _serve(client, *versions):
        """Serve the strict MultiClusterHub LIST preflight reads (#418 review round 1)."""
        client.list_custom_resources_strict.return_value = StrictReadOutcome.from_items(
            [{"metadata": {"name": f"hub-{i}"}, "status": {"currentVersion": v}} for i, v in enumerate(versions)]
        )
        return client

    def test_version_detection_success(self, reporter, mock_kube_client):
        """Test successful ACM version detection."""
        validator = VersionValidator(reporter)
        self._serve(mock_kube_client, "2.14.2")

        version = validator._detect_version(mock_kube_client, "primary")

        assert version == "2.14.2"
        detected = [r for r in reporter.results if r["check"] == "ACM version (primary)"]
        assert len(detected) == 1
        assert detected[0]["passed"] is True
        assert "2.14.2" in detected[0]["message"]
        mock_kube_client.get_custom_resource.assert_not_called()

    def test_multiclusterhub_not_found(self, reporter, mock_kube_client):
        """Test critical failure when MultiClusterHub not found."""
        validator = VersionValidator(reporter)
        self._serve(mock_kube_client)

        version = validator._detect_version(mock_kube_client, "primary")

        assert version == "unknown"
        detected = [r for r in reporter.results if r["check"] == "ACM version (primary)"]
        assert len(detected) == 1
        assert detected[0]["passed"] is False
        assert "multiclusterhub_not_unique" in detected[0]["message"]
        assert "found 0" in detected[0]["message"]

    def test_version_match_validation(self, reporter, mock_kube_client):
        """Test version matching between hubs."""
        validator = VersionValidator(reporter)

        validator._validate_match("2.12.0", "2.12.0")

        results = reporter.results
        assert len(results) == 1
        assert results[0]["passed"] is True
        assert "both hubs running 2.12.0" in results[0]["message"]

    def test_version_mismatch_validation(self, reporter, mock_kube_client):
        """Test critical failure when versions don't match."""
        validator = VersionValidator(reporter)

        validator._validate_match("2.12.0", "2.11.0")

        results = reporter.results
        assert len(results) == 1
        assert results[0]["passed"] is False
        assert "version mismatch" in results[0]["message"]

    def test_validate_match_unknown_primary(self, reporter):
        """Test that unknown primary version reports verification failure."""
        validator = VersionValidator(reporter)
        validator._validate_match("unknown", "2.12.0")

        results = reporter.results
        assert len(results) == 1
        assert results[0]["passed"] is False
        assert "cannot verify" in results[0]["message"]

    def test_validate_match_unknown_secondary(self, reporter):
        """Test that unknown secondary version reports verification failure."""
        validator = VersionValidator(reporter)
        validator._validate_match("2.12.0", "unknown")

        results = reporter.results
        assert len(results) == 1
        assert results[0]["passed"] is False
        assert "cannot verify" in results[0]["message"]

    def test_full_run_both_versions_detected_and_matched(self, reporter, mock_kube_client):
        """Test full run() with matching versions on both hubs."""
        validator = VersionValidator(reporter)
        self._serve(mock_kube_client, "2.14.2")

        primary_ver, secondary_ver = validator.run(mock_kube_client, mock_kube_client)

        assert primary_ver == "2.14.2"
        assert secondary_ver == "2.14.2"
        match_results = [r for r in reporter.results if "matching" in r["check"]]
        assert match_results[0]["passed"] is True

    def test_full_run_with_version_mismatch(self, reporter):
        """Test full run() with mismatched versions."""
        validator = VersionValidator(reporter)
        primary_client = self._serve(Mock(), "2.14.2")
        secondary_client = self._serve(Mock(), "2.15.0")

        primary_ver, secondary_ver = validator.run(primary_client, secondary_client)

        assert primary_ver == "2.14.2"
        assert secondary_ver == "2.15.0"
        match_results = [r for r in reporter.results if "matching" in r["check"]]
        assert match_results[0]["passed"] is False

    def test_several_multiclusterhubs_are_never_reduced_to_one(self, reporter, mock_kube_client):
        """Replaces the old named-GET/first-of-LIST fallback: several MultiClusterHubs fail closed."""
        validator = VersionValidator(reporter)
        self._serve(mock_kube_client, "2.14.2", "2.14.2")

        version = validator._detect_version(mock_kube_client, "secondary")

        assert version == "unknown"
        detected = [r for r in reporter.results if r["check"] == "ACM version (secondary)"]
        assert detected[0]["passed"] is False and "found 2" in detected[0]["message"]


class TestHubComponentValidatorExtended:
    """Extended tests for HubComponentValidator."""

    def test_oadp_velero_no_pods(self, reporter, mock_kube_client):
        """Test failure when OADP namespace exists but no Velero pods."""
        validator = HubComponentValidator(reporter)
        mock_kube_client.namespace_exists.return_value = True
        mock_kube_client.get_pods.return_value = []

        validator._check_oadp_operator(mock_kube_client, "primary")

        oadp_results = [r for r in reporter.results if "OADP" in r["check"]]
        assert len(oadp_results) == 1
        assert oadp_results[0]["passed"] is False
        assert "no Velero pods" in oadp_results[0]["message"]

    def test_oadp_exception_handling(self, reporter, mock_kube_client):
        """Test error handling when OADP check raises an exception."""
        validator = HubComponentValidator(reporter)
        mock_kube_client.namespace_exists.side_effect = Exception("API timeout")

        validator._check_oadp_operator(mock_kube_client, "primary")

        oadp_results = [r for r in reporter.results if "OADP" in r["check"]]
        assert oadp_results[0]["passed"] is False
        assert "error checking OADP" in oadp_results[0]["message"]

    def test_dpa_reconciled(self, reporter, mock_kube_client):
        """Test successful DPA check when reconciled."""
        validator = HubComponentValidator(reporter)
        mock_kube_client.list_custom_resources.return_value = [
            {
                "metadata": {"name": "test-dpa"},
                "status": {
                    "conditions": [
                        {"type": "Reconciled", "status": "True"},
                    ]
                },
            }
        ]

        validator._check_dpa(mock_kube_client, "primary")

        dpa_results = [r for r in reporter.results if "DataProtection" in r["check"]]
        assert dpa_results[0]["passed"] is True
        assert "reconciled" in dpa_results[0]["message"]

    def test_dpa_not_reconciled(self, reporter, mock_kube_client):
        """Test failure when DPA exists but is not reconciled."""
        validator = HubComponentValidator(reporter)
        mock_kube_client.list_custom_resources.return_value = [
            {
                "metadata": {"name": "test-dpa"},
                "status": {
                    "conditions": [
                        {"type": "Reconciled", "status": "False"},
                    ]
                },
            }
        ]

        validator._check_dpa(mock_kube_client, "primary")

        dpa_results = [r for r in reporter.results if "DataProtection" in r["check"]]
        assert dpa_results[0]["passed"] is False
        assert "not reconciled" in dpa_results[0]["message"]

    def test_dpa_not_found(self, reporter, mock_kube_client):
        """Test failure when no DPA found."""
        validator = HubComponentValidator(reporter)
        mock_kube_client.list_custom_resources.return_value = []

        validator._check_dpa(mock_kube_client, "primary")

        dpa_results = [r for r in reporter.results if "DataProtection" in r["check"]]
        assert dpa_results[0]["passed"] is False
        assert "no DataProtectionApplication found" in dpa_results[0]["message"]

    def test_full_run(self, reporter, mock_kube_client):
        """Test full run() checking both OADP and DPA."""
        validator = HubComponentValidator(reporter)
        mock_kube_client.namespace_exists.return_value = True
        mock_kube_client.get_pods.return_value = [{"metadata": {"name": "velero-pod-1"}}]
        mock_kube_client.list_custom_resources.return_value = [
            {
                "metadata": {"name": "test-dpa"},
                "status": {"conditions": [{"type": "Reconciled", "status": "True"}]},
            }
        ]

        validator.run(mock_kube_client, "primary")

        assert len(reporter.results) == 2
        assert all(r["passed"] for r in reporter.results)


class TestAutoImportStrategyValidatorExtended:
    """Extended tests for AutoImportStrategyValidator."""

    def test_primary_acm_214_default_strategy(self, reporter, mock_kube_client):
        """Test primary hub on ACM 2.14+ with default strategy."""
        validator = AutoImportStrategyValidator(reporter)
        mock_kube_client.get_configmap.return_value = None

        validator.run(mock_kube_client, mock_kube_client, "2.14.0", "2.11.0")

        primary_results = [r for r in reporter.results if "primary" in r["check"]]
        assert primary_results[0]["passed"] is True
        assert "default" in primary_results[0]["message"]

    def test_primary_acm_214_non_default_strategy(self, reporter, mock_kube_client):
        """Test primary hub on ACM 2.14+ with non-default strategy."""
        validator = AutoImportStrategyValidator(reporter)
        mock_kube_client.get_configmap.return_value = {"data": {"autoImportStrategy": "CustomStrategy"}}

        validator.run(mock_kube_client, mock_kube_client, "2.14.0", "2.11.0")

        primary_results = [r for r in reporter.results if "primary" in r["check"]]
        assert primary_results[0]["passed"] is False
        assert "non-default" in primary_results[0]["message"]

    def test_primary_acm_214_error_strategy(self, reporter, mock_kube_client):
        """Test primary hub on ACM 2.14+ when configmap read fails."""
        validator = AutoImportStrategyValidator(reporter)
        mock_kube_client.get_configmap.side_effect = Exception("API error")

        validator.run(mock_kube_client, mock_kube_client, "2.14.0", "2.11.0")

        primary_results = [r for r in reporter.results if "primary" in r["check"]]
        assert primary_results[0]["passed"] is False
        assert "error" in primary_results[0]["message"].lower()

    def test_secondary_acm_214_sync_strategy(self, reporter):
        """Test secondary hub on ACM 2.14+ with Sync strategy already set."""
        from lib.constants import AUTO_IMPORT_STRATEGY_KEY, AUTO_IMPORT_STRATEGY_SYNC

        validator = AutoImportStrategyValidator(reporter)
        primary_client = Mock()
        secondary_client = Mock()
        primary_client.get_configmap.return_value = None
        secondary_client.get_configmap.return_value = {"data": {AUTO_IMPORT_STRATEGY_KEY: AUTO_IMPORT_STRATEGY_SYNC}}
        secondary_client.list_custom_resources.return_value = [
            {"metadata": {"name": "cluster1"}},
        ]

        validator.run(primary_client, secondary_client, "2.14.0", "2.14.0")

        secondary_results = [r for r in reporter.results if "secondary" in r["check"]]
        assert secondary_results[0]["passed"] is True
        assert "Sync" in secondary_results[0]["message"]

    def test_secondary_acm_214_default_with_existing_clusters(self, reporter):
        """Test secondary hub on 2.14+ default strategy with existing managed clusters warns."""
        validator = AutoImportStrategyValidator(reporter)
        primary_client = Mock()
        secondary_client = Mock()
        primary_client.get_configmap.return_value = None
        secondary_client.get_configmap.return_value = None
        secondary_client.list_custom_resources.return_value = [
            {"metadata": {"name": "cluster1"}},
            {"metadata": {"name": "cluster2"}},
        ]

        validator.run(primary_client, secondary_client, "2.14.0", "2.14.0")

        secondary_results = [r for r in reporter.results if "secondary" in r["check"]]
        assert secondary_results[0]["passed"] is False
        assert "existing managed cluster" in secondary_results[0]["message"]

    def test_secondary_acm_214_default_no_clusters(self, reporter):
        """Test secondary hub on 2.14+ default strategy with no clusters is fine."""
        validator = AutoImportStrategyValidator(reporter)
        primary_client = Mock()
        secondary_client = Mock()
        primary_client.get_configmap.return_value = None
        secondary_client.get_configmap.return_value = None
        secondary_client.list_custom_resources.return_value = []

        validator.run(primary_client, secondary_client, "2.14.0", "2.14.0")

        secondary_results = [r for r in reporter.results if "secondary" in r["check"]]
        assert secondary_results[0]["passed"] is True
        assert "default" in secondary_results[0]["message"]

    def test_secondary_acm_214_error_reading_configmap(self, reporter):
        """Test secondary hub on 2.14+ when configmap read fails."""
        validator = AutoImportStrategyValidator(reporter)
        primary_client = Mock()
        secondary_client = Mock()
        primary_client.get_configmap.return_value = None
        secondary_client.get_configmap.side_effect = Exception("connection error")
        secondary_client.list_custom_resources.return_value = []

        validator.run(primary_client, secondary_client, "2.14.0", "2.14.0")

        secondary_results = [r for r in reporter.results if "secondary" in r["check"]]
        assert secondary_results[0]["passed"] is False
        assert "error" in secondary_results[0]["message"].lower()


class TestValidationReporter:
    """Tests for ValidationReporter."""

    def test_add_result(self):
        """Test that add_result works correctly."""
        reporter = ValidationReporter()
        reporter.add_result("test", True, "success message")

        assert len(reporter.results) == 1
        assert reporter.results[0]["check"] == "test"
        assert reporter.results[0]["passed"] is True
        assert reporter.results[0]["message"] == "success message"

    def test_add_critical_result(self):
        """Test that critical flag is preserved."""
        reporter = ValidationReporter()
        reporter.add_result("test", False, "failure message", critical=True)

        assert len(reporter.results) == 1
        assert reporter.results[0]["critical"] is True

    def test_add_non_critical_result(self):
        """Test that non-critical flag is preserved."""
        reporter = ValidationReporter()
        reporter.add_result("test", False, "warning message", critical=False)

        assert len(reporter.results) == 1
        assert reporter.results[0]["critical"] is False
