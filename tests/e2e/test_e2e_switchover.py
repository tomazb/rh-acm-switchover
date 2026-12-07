"""
E2E Switchover Tests.

This module contains end-to-end tests that run actual switchover cycles
against real Kubernetes clusters. These tests require cluster contexts
to be provided via command line options.

Usage:
    # Single cycle test
    pytest -m e2e --primary-context=hub1 --secondary-context=hub2 \
        tests/e2e/test_e2e_switchover.py::TestE2ESwitchover::test_single_switchover_cycle

    # Multi-cycle soak test
    pytest -m e2e --primary-context=hub1 --secondary-context=hub2 --e2e-cycles=10 \
        tests/e2e/test_e2e_switchover.py::TestE2ESwitchover::test_multi_cycle_switchover
"""

import logging
from pathlib import Path

import pytest

from lib.constants import (
    BACKUP_NAMESPACE,
    BACKUP_SCHEDULE_PLURAL,
    CLEANUP_BEFORE_RESTORE_VALUE,
    CLUSTER_BACKUP_API_GROUP,
    CLUSTER_BACKUP_API_VERSION,
    RESTORE_FAST_POLL_INTERVAL,
    RESTORE_FAST_POLL_TIMEOUT,
    SPEC_VELERO_MANAGED_CLUSTERS_BACKUP_NAME,
    VELERO_BACKUP_LATEST,
    VELERO_BACKUP_SKIP,
)
from lib.migration_evidence import go_normalize
from lib.waiter import WaitConditionResult, wait_for_condition
from modules.restore_discovery import find_passive_sync_restore_strict, restore_messages_are_benign_already_available
from tests.e2e.orchestrator import E2EOrchestrator, RunConfig


def _assert_old_hub_ready_for_switchback(old_hub):
    """Check the old hub as a prospective passive destination once controllers reconcile."""

    def restore_ready():
        restore = find_passive_sync_restore_strict(old_hub)
        if restore is None:
            return WaitConditionResult.pending("No sync-enabled Restore")
        spec = restore["spec"]
        expected = {
            SPEC_VELERO_MANAGED_CLUSTERS_BACKUP_NAME: VELERO_BACKUP_SKIP,
            "veleroCredentialsBackupName": VELERO_BACKUP_LATEST,
            "veleroResourcesBackupName": VELERO_BACKUP_LATEST,
        }
        if any(
            not isinstance(spec.get(key), str) or go_normalize(spec[key]) != value for key, value in expected.items()
        ):
            return WaitConditionResult.pending("Passive Restore requires skip/latest/latest backup selectors")
        status = restore.get("status")
        if not isinstance(status, dict):
            return WaitConditionResult.pending("Passive Restore status unavailable")
        if (
            spec.get("cleanupBeforeRestore") != CLEANUP_BEFORE_RESTORE_VALUE
            or status.get("veleroManagedClustersRestoreName", "") != ""
        ):
            return WaitConditionResult.pending(
                "Passive Restore has an incompatible cleanup policy or a managed-cluster Restore"
            )
        phase = status.get("phase")
        ready = phase in ("Enabled", "Finished", "Completed", "Running") or (
            phase == "FinishedWithErrors" and restore_messages_are_benign_already_available(status.get("messages"))
        )
        return WaitConditionResult(done=ready, public_detail=f"Restore phase {phase}")

    assert wait_for_condition(
        "old-hub passive Restore",
        restore_ready,
        timeout=RESTORE_FAST_POLL_TIMEOUT,
        interval=RESTORE_FAST_POLL_INTERVAL,
        logger=logging.getLogger(__name__),
    ), f"Old hub {old_hub.context} has no ready passive Restore"

    schedules = old_hub.list_custom_resources_strict(
        group=CLUSTER_BACKUP_API_GROUP,
        version=CLUSTER_BACKUP_API_VERSION,
        namespace=BACKUP_NAMESPACE,
        plural=BACKUP_SCHEDULE_PLURAL,
    )
    assert schedules.is_success, f"Could not read old-hub BackupSchedules on {old_hub.context}"
    assert all(
        schedule.get("spec", {}).get("paused") is True for schedule in schedules.items
    ), f"Old hub {old_hub.context} still has an active BackupSchedule"


@pytest.mark.e2e
class TestE2ESwitchover:
    """End-to-end switchover tests requiring real clusters."""

    def test_single_switchover_cycle(
        self,
        e2e_config: RunConfig,
        require_cluster_contexts,
        validate_cluster_access,
        cycle_output_dir: Path,
    ):
        """
        Test a single complete switchover cycle.

        This test runs one full switchover from primary to secondary hub,
        verifying that all phases complete successfully.
        """
        from dataclasses import replace

        # Override to single cycle and use test output directory
        config = replace(
            e2e_config,
            cycles=1,
            output_dir=cycle_output_dir,
            stop_on_failure=True,
        )

        orchestrator = E2EOrchestrator(config)
        success = orchestrator.run_all_cycles()

        assert success.success_rate == 100.0, "Single switchover cycle should complete successfully"

        # Verify artifacts were created
        assert orchestrator.manifest_path.exists(), "Manifest file should be created"
        metrics_files = list(orchestrator.run_output_dir.glob("metrics/metrics_*.json"))
        assert len(metrics_files) == 1, "One cycle metrics file should exist"

    @pytest.mark.slow
    def test_multi_cycle_switchover(
        self,
        e2e_config: RunConfig,
        require_cluster_contexts,
        validate_cluster_access,
        cycle_output_dir: Path,
    ):
        """
        Test multiple consecutive switchover cycles.

        This test runs the configured number of cycles (from --e2e-cycles),
        alternating between hubs. It validates that the system can reliably
        perform repeated switchovers.
        """
        from dataclasses import replace

        # Use configured cycle count (minimum 2 for multi-cycle test)
        cycles = max(e2e_config.cycles, 2)

        config = replace(
            e2e_config,
            cycles=cycles,
            output_dir=cycle_output_dir,
            stop_on_failure=False,  # Continue on failure to gather all data
        )

        orchestrator = E2EOrchestrator(config)
        result = orchestrator.run_all_cycles()

        # Check success rate
        assert (
            result.success_rate >= 95.0
        ), f"Success rate {result.success_rate:.1f}% below 95% threshold ({result.success_count}/{len(result.cycles)} cycles)"

        # Verify all cycle artifacts exist
        metrics_files = list(orchestrator.run_output_dir.glob("metrics/metrics_*.json"))
        assert len(metrics_files) == cycles, f"Expected {cycles} cycle metrics files, found {len(metrics_files)}"

    @pytest.mark.switchover_case
    @pytest.mark.parametrize(
        "method,old_hub_action",
        [
            ("passive", "secondary"),
            ("passive", "decommission"),
            ("passive", "none"),
            ("full", "secondary"),
            ("full", "decommission"),
            ("full", "none"),
        ],
    )
    def test_switchover_method_and_action_combinations(
        self,
        e2e_config: RunConfig,
        require_cluster_contexts,
        validate_cluster_access,
        primary_client,
        cycle_output_dir: Path,
        method: str,
        old_hub_action: str,
    ):
        """
        Run the selected combination on one hub pair.

        This parametrized test verifies that all CLI-supported combinations
        of --method (passive/full) and --old-hub-action (secondary/decommission/none)
        complete successfully.

        Args:
            method: Switchover method - 'passive' (continuous sync) or 'full' (one-time restore)
            old_hub_action: Action for old hub - 'secondary', 'decommission', or 'none'
        """
        from dataclasses import replace

        assert (method, old_hub_action) == (e2e_config.method, e2e_config.old_hub_action)
        config = replace(e2e_config, cycles=1, output_dir=cycle_output_dir, stop_on_failure=True)

        orchestrator = E2EOrchestrator(config)
        result = orchestrator.run_all_cycles()

        assert (
            result.success_rate == 100.0
        ), f"Switchover with method={method}, old_hub_action={old_hub_action} should succeed"

        # Verify the cycle result
        assert len(orchestrator.cycle_results) == 1
        cycle_result = orchestrator.cycle_results[0]
        assert cycle_result.success, f"Cycle failed: {cycle_result.error}"
        if old_hub_action == "secondary":
            assert cycle_result.primary_context == primary_client.context
            _assert_old_hub_ready_for_switchback(primary_client)

        # Verify manifest was written with correct config
        assert orchestrator.manifest_path.exists(), "Manifest should be created"

    def test_phase_timing_collection(
        self,
        e2e_config: RunConfig,
        require_cluster_contexts,
        validate_cluster_access,
        cycle_output_dir: Path,
    ):
        """
        Test that phase timing metrics are correctly collected.

        This test verifies that the orchestrator correctly captures
        timing information for each phase of the switchover.
        """
        import json
        from dataclasses import replace

        config = replace(
            e2e_config,
            cycles=1,
            output_dir=cycle_output_dir,
            stop_on_failure=True,
        )

        orchestrator = E2EOrchestrator(config)
        orchestrator.run_all_cycles()

        # Find metrics file
        metrics_files = list(orchestrator.run_output_dir.glob("metrics/metrics_*.json"))
        assert len(metrics_files) == 1, "Expected one metrics file"

        with open(metrics_files[0]) as f:
            metrics = json.load(f)

        # Verify phases list exists
        assert "phases" in metrics, "Metrics should contain phases"

        expected_phases = ["preflight", "primary_prep", "activation", "post_activation", "finalization"]

        # Get phase names from the metrics
        recorded_phases = {p["name"] for p in metrics["phases"]}

        for phase in expected_phases:
            assert phase in recorded_phases, f"Phase timing for '{phase}' should be recorded"

        # Verify each phase has duration_seconds
        for phase_data in metrics["phases"]:
            assert "duration_seconds" in phase_data, f"Phase '{phase_data['name']}' should have duration_seconds"
            assert phase_data["duration_seconds"] >= 0, f"Phase '{phase_data['name']}' duration should be non-negative"


@pytest.mark.e2e
class TestE2EValidation:
    """Validation tests for E2E infrastructure."""

    def test_cluster_connectivity(
        self,
        primary_client,
        secondary_client,
        validate_cluster_access,
    ):
        """
        Test basic connectivity to both clusters.

        This is a simple smoke test to verify that the test infrastructure
        can connect to both hub clusters.
        """
        # If we get here, validate_cluster_access already verified connectivity
        assert primary_client is not None, "Primary client should be created"
        assert secondary_client is not None, "Secondary client should be created"

    def test_acm_operator_present(
        self,
        primary_client,
        secondary_client,
        require_cluster_contexts,
    ):
        """
        Test that ACM operator is installed on both hubs.

        This test verifies that the Advanced Cluster Management operator
        is present on both clusters, which is required for switchover.
        """
        from lib.constants import ACM_NAMESPACE

        # Check primary
        primary_ns = primary_client.get_namespace(ACM_NAMESPACE)
        assert primary_ns is not None, f"ACM namespace '{ACM_NAMESPACE}' should exist on primary"

        # Check secondary
        secondary_ns = secondary_client.get_namespace(ACM_NAMESPACE)
        assert secondary_ns is not None, f"ACM namespace '{ACM_NAMESPACE}' should exist on secondary"

    def test_backup_namespace_present(
        self,
        primary_client,
        secondary_client,
        require_cluster_contexts,
    ):
        """
        Test that backup namespace exists on both hubs.

        This test verifies that the OADP/backup namespace is present,
        which is required for backup/restore operations.
        """
        from lib.constants import BACKUP_NAMESPACE

        # Check primary
        primary_ns = primary_client.get_namespace(BACKUP_NAMESPACE)
        assert primary_ns is not None, f"Backup namespace '{BACKUP_NAMESPACE}' should exist on primary"

        # Check secondary
        secondary_ns = secondary_client.get_namespace(BACKUP_NAMESPACE)
        assert secondary_ns is not None, f"Backup namespace '{BACKUP_NAMESPACE}' should exist on secondary"
