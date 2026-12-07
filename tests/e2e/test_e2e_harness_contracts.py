"""Unit and contract tests for E2E harness alignment (#475, #476).

The root CI lane runs these cluster-free tests in parallel to cover E2E phase
handlers, analyzer readers, and failure-injection routing.
"""

import json
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from lib.constants import (
    ACM_BACKUP_SCHEDULE_TYPE_LABEL,
    AUTO_IMPORT_STRATEGY_KEY,
    AUTO_IMPORT_STRATEGY_SYNC,
    BACKUP_NAMESPACE,
    BACKUP_SCHEDULE_PLURAL,
    CLUSTER_BACKUP_API_GROUP,
    CLUSTER_BACKUP_API_VERSION,
    IMPORT_CONTROLLER_CONFIG_CM,
    MANAGED_CLUSTER_EXPECTATION_DERIVED_FROM_PREFLIGHT,
    MCE_NAMESPACE,
)
from lib.run_record import RunRecord
from lib.strict_read import StrictReadOutcome
from lib.utils import StateManager
from modules.activation import SecondaryActivation
from modules.preflight_coordinator import PreflightConfig
from tests.e2e.e2e_analyzer import E2ETestAnalyzer
from tests.e2e.failure_injection import FailureInjector, FailureScenario
from tests.e2e.orchestrator import E2EOrchestrator, RunConfig
from tests.e2e.phase_handlers import PhaseHandlers, PhaseResult


class TestPhaseHandlersContracts:
    """Contract tests for tests/e2e/phase_handlers.py (#475 item 1)."""

    def test_run_preflight_forwards_flags_and_captures_config(self):
        handlers = PhaseHandlers()
        primary_client = MagicMock()
        secondary_client = MagicMock()
        expected_config: PreflightConfig = {
            "primary_version": "2.13.4",
            "secondary_version": "2.14.2",
            "primary_observability_detected": True,
            "secondary_observability_detected": True,
            "has_observability": True,
            "expected_managed_cluster_names": ["spoke-a", "spoke-b"],
            "expected_managed_cluster_count": 2,
        }

        with patch("tests.e2e.phase_handlers.PreflightValidator") as mock_validator_cls:
            mock_validator_cls.return_value.validate_all.return_value = (True, expected_config)

            result = handlers.run_preflight(
                primary_client,
                secondary_client,
                method="full",
                skip_rbac_validation=True,
                old_hub_action="decommission",
                skip_observability_checks=False,
                argocd_manage=True,
            )

        assert result.success is True
        assert result.config == expected_config
        mock_validator_cls.assert_called_once_with(
            primary_client,
            secondary_client,
            "full",
            skip_rbac_validation=True,
            include_decommission=True,
            include_old_hub_finalization=False,
            argocd_manage=True,
        )

    def test_run_all_phases_propagates_preflight_config_facts_and_expectations(self, tmp_path):
        handlers = PhaseHandlers()
        primary_client = MagicMock()
        secondary_client = MagicMock()
        state = StateManager(str(tmp_path / "state.json"))

        preflight_config: PreflightConfig = {
            "primary_version": "2.13.5",
            "secondary_version": "2.14.1",
            "primary_observability_detected": True,
            "secondary_observability_detected": True,
            "has_observability": True,
            "expected_managed_cluster_names": ["spoke-1", "spoke-2"],
            "expected_managed_cluster_count": 2,
        }

        with (
            patch("tests.e2e.phase_handlers.PreflightValidator") as mock_validator_cls,
            patch("tests.e2e.phase_handlers.PrimaryPreparation") as mock_prep_cls,
            patch("tests.e2e.phase_handlers.SecondaryActivation") as mock_activation_cls,
            patch("tests.e2e.phase_handlers.PostActivationVerification") as mock_post_cls,
            patch("tests.e2e.phase_handlers.Finalization") as mock_final_cls,
        ):
            mock_validator_cls.return_value.validate_all.return_value = (True, preflight_config)
            mock_prep_cls.return_value.prepare.return_value = True
            mock_activation_cls.return_value.activate.return_value = True
            mock_post_cls.return_value.verify.return_value = True
            mock_final_cls.return_value.finalize.return_value = True

            results = handlers.run_all_phases(
                primary_client=primary_client,
                secondary_client=secondary_client,
                state_manager=state,
                method="passive",
                old_hub_action="none",
                dry_run=True,
                skip_observability_checks=False,
                skip_rbac_validation=False,
                manage_auto_import_strategy=True,
                disable_observability_on_secondary=True,
                argocd_manage=True,
            )

        assert len(results) == 5
        assert all(r.success for r in results)

        # Preflight must NOT fall back to direct client namespace/MCH probes
        primary_client.namespace_exists.assert_not_called()
        secondary_client.namespace_exists.assert_not_called()
        primary_client.get_custom_resource.assert_not_called()

        # RunRecord must hold full HubFacts (including secondary_version) and ManagedClusterExpectation
        record = RunRecord(state)
        facts = record.hub_facts()
        assert facts.primary_version == "2.13.5"
        assert facts.secondary_version == "2.14.1"
        assert facts.primary_observability_detected is True
        assert facts.primary_has_observability is True
        assert facts.secondary_observability_detected is True
        assert facts.secondary_has_observability is True
        assert facts.has_observability is True

        expectation = record.managed_cluster_expectation()
        assert expectation.names == ("spoke-1", "spoke-2")
        assert expectation.count == 2
        assert expectation.mode == MANAGED_CLUSTER_EXPECTATION_DERIVED_FROM_PREFLIGHT

        # Verify each downstream phase received exact production contract arguments
        mock_prep_cls.assert_called_once_with(
            primary_client,
            state,
            "2.13.5",
            True,
            dry_run=True,
            argocd_manage=True,
            secondary_client=secondary_client,
        )
        mock_activation_cls.assert_called_once_with(
            secondary_client=secondary_client,
            state_manager=state,
            method="passive",
            manage_auto_import_strategy=True,
            old_hub_action="none",
            min_managed_clusters=2,
            expected_managed_cluster_names=["spoke-1", "spoke-2"],
            enforce_expected_managed_cluster_names=True,
        )
        mock_post_cls.assert_called_once_with(
            secondary_client,
            state,
            True,
            dry_run=True,
            min_managed_clusters=2,
            expected_managed_cluster_names=["spoke-1", "spoke-2"],
            enforce_expected_managed_cluster_names=True,
        )
        mock_final_cls.assert_called_once_with(
            secondary_client,
            state,
            "2.14.1",
            primary_client=primary_client,
            primary_has_observability=True,
            dry_run=True,
            old_hub_action="none",
            manage_auto_import_strategy=True,
            disable_observability_on_secondary=True,
        )

    def test_run_all_phases_respects_skip_observability_and_empty_cluster_names(self, tmp_path):
        handlers = PhaseHandlers()
        primary_client = MagicMock()
        secondary_client = MagicMock()
        state = StateManager(str(tmp_path / "state.json"))

        preflight_config: PreflightConfig = {
            "primary_version": "2.14.0",
            "secondary_version": "2.14.2",
            "primary_observability_detected": True,
            "secondary_observability_detected": True,
            "has_observability": True,
            "expected_managed_cluster_names": [],
            "expected_managed_cluster_count": 0,
        }

        with (
            patch("tests.e2e.phase_handlers.PreflightValidator") as mock_validator_cls,
            patch("tests.e2e.phase_handlers.PrimaryPreparation") as mock_prep_cls,
            patch("tests.e2e.phase_handlers.SecondaryActivation") as mock_activation_cls,
            patch("tests.e2e.phase_handlers.PostActivationVerification") as mock_post_cls,
            patch("tests.e2e.phase_handlers.Finalization") as mock_final_cls,
        ):
            mock_validator_cls.return_value.validate_all.return_value = (True, preflight_config)
            mock_prep_cls.return_value.prepare.return_value = True
            mock_activation_cls.return_value.activate.return_value = True
            mock_post_cls.return_value.verify.return_value = True
            mock_final_cls.return_value.finalize.return_value = True

            handlers.run_all_phases(
                primary_client=primary_client,
                secondary_client=secondary_client,
                state_manager=state,
                skip_observability_checks=True,
            )

        facts = RunRecord(state).hub_facts()
        assert facts.primary_observability_detected is True
        assert facts.primary_has_observability is False
        assert facts.secondary_observability_detected is True
        assert facts.secondary_has_observability is False
        assert facts.has_observability is False

        assert mock_activation_cls.call_args.kwargs["min_managed_clusters"] == 0
        assert mock_activation_cls.call_args.kwargs["expected_managed_cluster_names"] == []
        assert mock_activation_cls.call_args.kwargs["enforce_expected_managed_cluster_names"] is False
        assert mock_post_cls.call_args.kwargs["enforce_expected_managed_cluster_names"] is False

    def test_run_all_phases_raises_if_preflight_succeeds_without_config(self, tmp_path):
        handlers = PhaseHandlers()
        state = StateManager(str(tmp_path / "state.json"))
        now = datetime.now(timezone.utc)

        with patch.object(
            handlers,
            "run_preflight",
            return_value=PhaseResult("preflight", True, now, now, config=None),
        ):
            with pytest.raises(ValueError, match="without returning configuration"):
                handlers.run_all_phases(MagicMock(), MagicMock(), state)

    def test_run_all_phases_aborts_on_preflight_failure(self, tmp_path):
        handlers = PhaseHandlers()
        state = StateManager(str(tmp_path / "state.json"))

        with (
            patch("tests.e2e.phase_handlers.PreflightValidator") as mock_validator_cls,
            patch("tests.e2e.phase_handlers.PrimaryPreparation") as mock_prep_cls,
        ):
            mock_validator_cls.return_value.validate_all.return_value = (False, {})
            results = handlers.run_all_phases(MagicMock(), MagicMock(), state)

        assert len(results) == 1
        assert results[0].phase_name == "preflight"
        assert results[0].success is False
        mock_prep_cls.assert_not_called()

    def test_secondary_version_reaches_acm_214_auto_import_strategy(self, tmp_path):
        """run_all_phases records secondary_version so SecondaryActivation runs ACM 2.14+ import strategy."""
        handlers = PhaseHandlers()
        primary_client = MagicMock()
        secondary_client = MagicMock()
        secondary_client.list_custom_resources.return_value = [{"metadata": {"name": "spoke-1"}}]
        secondary_client.get_configmap.return_value = None
        state = StateManager(str(tmp_path / "state.json"))

        preflight_config: PreflightConfig = {
            "primary_version": "2.13.5",
            "secondary_version": "2.14.1",
            "primary_observability_detected": False,
            "secondary_observability_detected": False,
            "has_observability": False,
            "expected_managed_cluster_names": ["spoke-1"],
            "expected_managed_cluster_count": 1,
        }

        with (
            patch("tests.e2e.phase_handlers.PreflightValidator") as mock_validator_cls,
            patch("tests.e2e.phase_handlers.PrimaryPreparation") as mock_prep_cls,
            patch("tests.e2e.phase_handlers.SecondaryActivation") as mock_activation_cls,
            patch("tests.e2e.phase_handlers.PostActivationVerification") as mock_post_cls,
            patch("tests.e2e.phase_handlers.Finalization") as mock_final_cls,
        ):
            mock_validator_cls.return_value.validate_all.return_value = (True, preflight_config)
            mock_prep_cls.return_value.prepare.return_value = True
            mock_activation_cls.return_value.activate.return_value = True
            mock_post_cls.return_value.verify.return_value = True
            mock_final_cls.return_value.finalize.return_value = True

            handlers.run_all_phases(
                primary_client=primary_client,
                secondary_client=secondary_client,
                state_manager=state,
                old_hub_action="secondary",
                manage_auto_import_strategy=True,
            )

        activation = SecondaryActivation(
            secondary_client=secondary_client,
            state_manager=state,
            manage_auto_import_strategy=True,
            old_hub_action="secondary",
        )
        activation._maybe_set_auto_import_strategy()

        secondary_client.create_or_patch_configmap.assert_called_once_with(
            namespace=MCE_NAMESPACE,
            name=IMPORT_CONTROLLER_CONFIG_CM,
            data={AUTO_IMPORT_STRATEGY_KEY: AUTO_IMPORT_STRATEGY_SYNC},
        )
        assert RunRecord(state).auto_import_override_pending() is True


class TestE2ETestAnalyzerContracts:
    """Contract tests for tests/e2e/e2e_analyzer.py (#475 item 3)."""

    def test_loads_current_orchestrator_and_monitoring_artifacts(self, tmp_path):
        results_dir = tmp_path / "run_001"
        metrics_dir = results_dir / "metrics"
        alerts_dir = results_dir / "alerts"
        metrics_dir.mkdir(parents=True)
        alerts_dir.mkdir(parents=True)

        summary_payload = {
            "run_id": "run_001",
            "total_cycles": 1,
            "success_count": 1,
            "failure_count": 0,
            "success_rate_percent": 100.0,
        }
        (results_dir / "summary.json").write_text(json.dumps(summary_payload), encoding="utf-8")

        (results_dir / "cycle_results.csv").write_text(
            "cycle,phase,status,start_time,end_time,duration_seconds,exit_code\n"
            "cycle_001,preflight,0,2026-01-01T00:00:00+00:00,2026-01-01T00:00:05+00:00,5.0,0\n",
            encoding="utf-8",
        )

        # Orchestrator per-cycle metrics file without a top-level timestamp field
        cycle_metric = {
            "cycle_id": "cycle_001",
            "run_id": "run_001",
            "success": True,
            "start_time": "2026-01-01T00:00:00+00:00",
            "end_time": "2026-01-01T00:00:05+00:00",
            "total_duration_seconds": 5.0,
            "phases": [{"name": "preflight", "success": True, "duration_seconds": 5.0, "error": None}],
        }
        (metrics_dir / "metrics_cycle_001.json").write_text(json.dumps(cycle_metric), encoding="utf-8")

        alert_record = {
            "alert_type": "CLUSTER_UNAVAILABLE",
            "hub_type": "secondary",
            "resource": "spoke-a",
            "message": "Cluster unavailable for 310s",
            "timestamp": "2026-01-01T00:01:00+00:00",
            "phase": "post_activation",
        }
        (alerts_dir / "CLUSTER_UNAVAILABLE_secondary_spoke-a.json").write_text(
            json.dumps(alert_record), encoding="utf-8"
        )

        snapshot_row_1 = {
            "timestamp": "2026-01-01T00:00:30+00:00",
            "metric_type": "resource_snapshot",
            "primary": {
                "timestamp": "2026-01-01T00:00:30+00:00",
                "hub_type": "primary",
                "managed_clusters": [
                    {"name": "spoke-a", "available": "True"},
                    {"name": "spoke-b", "available": "False"},
                ],
                "backup_schedules": [{"name": "acm-hub-backup", "phase": "Enabled"}],
                "restores": [],
                "observability_status": {"deployments": 4, "statefulsets": 2, "ready": True},
            },
            "secondary": {
                "timestamp": "2026-01-01T00:00:30+00:00",
                "hub_type": "secondary",
                "managed_clusters": [{"name": "spoke-a", "available": "True"}],
                "backup_schedules": [],
                "restores": [
                    {"name": "restore-1", "phase": "Enabled"},
                    {"name": "restore-2", "phase": "Finished"},
                ],
                "observability_status": None,
            },
        }
        jsonl_alert_duplicate = {
            "timestamp": "2026-01-01T00:01:00+00:00",
            "metric_type": "alert",
            "alert": alert_record,
        }
        jsonl_alert_extra = {
            "timestamp": "2026-01-01T00:02:00+00:00",
            "metric_type": "alert",
            "alert": {
                "alert_type": "BACKUP_FAILED",
                "hub_type": "primary",
                "resource": "acm-hub-backup",
                "message": "Backup paused",
                "timestamp": "2026-01-01T00:02:00+00:00",
                "phase": "activation",
            },
        }
        (metrics_dir / "metrics.jsonl").write_text(
            "\n".join(
                [
                    json.dumps(snapshot_row_1),
                    "",
                    "{corrupt json line",
                    json.dumps(jsonl_alert_duplicate),
                    json.dumps(jsonl_alert_extra),
                ]
            )
            + "\n",
            encoding="utf-8",
        )

        analyzer = E2ETestAnalyzer(str(results_dir))
        assert analyzer.load_test_data() is True

        assert analyzer.summary_data == summary_payload
        assert len(analyzer.cycle_metrics_data) == 1
        assert len(analyzer.metrics_data) == 1
        # Alert in both alerts/*.json and metrics.jsonl must be deduplicated; unique JSONL alert kept
        assert len(analyzer.alerts_data) == 2

        trends = analyzer.analyze_resource_trends()
        assert len(trends["timeline"]) == 1
        assert trends["managed_clusters"]["primary"] == [
            {"timestamp": trends["timeline"][0]["timestamp"], "total": 2, "available": 1}
        ]
        assert trends["managed_clusters"]["secondary"] == [
            {"timestamp": trends["timeline"][0]["timestamp"], "total": 1, "available": 1}
        ]
        assert trends["observability_deployments"]["primary"] == [
            {"timestamp": trends["timeline"][0]["timestamp"], "deployments": 4, "statefulsets": 2}
        ]
        assert trends["observability_deployments"]["secondary"] == [
            {"timestamp": trends["timeline"][0]["timestamp"], "deployments": 0, "statefulsets": 0}
        ]
        assert trends["backup_restore_status"] == [
            {
                "timestamp": trends["timeline"][0]["timestamp"],
                "backup_phase": "Enabled",
                "restore_phase": "Finished",
                "restore_count": 2,
            }
        ]

        report_path = results_dir / "report.html"
        assert analyzer.generate_html_report(str(report_path)) is True
        assert report_path.exists()

    def test_synthesizes_cycles_when_csv_absent_and_falls_back_to_summary_txt(self, tmp_path):
        results_dir = tmp_path / "run_fallback"
        metrics_dir = results_dir / "metrics"
        metrics_dir.mkdir(parents=True)

        (results_dir / "summary_report.txt").write_text("Total Cycles: 1\nStatus: PASSED\n", encoding="utf-8")
        cycle_metric = {
            "cycle_id": "cycle_002",
            "start_time": "2026-01-01T00:00:00+00:00",
            "end_time": "2026-01-01T00:01:00+00:00",
            "phases": [
                {"name": "preflight", "success": True, "duration_seconds": 10.0},
                {"name": "activation", "success": False, "duration_seconds": 20.0},
            ],
        }
        (metrics_dir / "metrics_cycle_002.json").write_text(json.dumps(cycle_metric), encoding="utf-8")

        analyzer = E2ETestAnalyzer(str(results_dir))
        assert analyzer.load_test_data() is True
        assert analyzer.summary_data == {"Total Cycles": "1", "Status": "PASSED"}
        assert 2 in analyzer.cycles_data
        assert analyzer.cycles_data[2]["preflight"]["status"] == "SUCCESS"
        assert analyzer.cycles_data[2]["activation"]["status"] == "FAILED"

    def test_supports_legacy_flat_snapshot_and_mixed_timestamps(self, tmp_path):
        results_dir = tmp_path / "run_legacy"
        metrics_dir = results_dir / "metrics"
        metrics_dir.mkdir(parents=True)

        legacy_snapshot = {
            "timestamp": 1700000000,
            "iso_timestamp": "2023-11-14T22:13:20+00:00",
            "primary": {
                "total_managed_clusters": 3,
                "available_managed_clusters": 3,
                "observability_deployments": 5,
                "observability_statefulsets": 2,
                "backup_phase": "Enabled",
            },
            "secondary": {
                "total_managed_clusters": 3,
                "available_managed_clusters": 2,
                "observability_deployments": 0,
                "observability_statefulsets": 0,
                "latest_restore_phase": "Enabled",
                "restore_count": 1,
            },
        }
        modern_snapshot = {
            "timestamp": "2026-01-01T00:00:00+00:00",
            "metric_type": "resource_snapshot",
            "primary": {"managed_clusters": [], "backup_schedules": [], "observability_status": None},
            "secondary": {"managed_clusters": [], "restores": [], "observability_status": None},
        }
        (metrics_dir / "metrics_legacy_1.json").write_text(json.dumps(legacy_snapshot), encoding="utf-8")
        (metrics_dir / "metrics.jsonl").write_text(json.dumps(modern_snapshot) + "\n", encoding="utf-8")

        analyzer = E2ETestAnalyzer(str(results_dir))
        assert analyzer.load_test_data() is True
        assert len(analyzer.metrics_data) == 2

        trends = analyzer.analyze_resource_trends()
        assert trends["timeline"][0]["timestamp"] == 1700000000.0
        assert trends["managed_clusters"]["primary"][0] == {"timestamp": 1700000000.0, "total": 3, "available": 3}
        assert trends["backup_restore_status"][0]["backup_phase"] == "Enabled"
        assert trends["backup_restore_status"][1]["backup_phase"] == "none"


class TestFailureInjectionContracts:
    """Cluster-free failure-injection contracts for the E2E harness."""

    def test_hub_routing_and_missing_client_validation(self):
        primary = MagicMock()
        secondary = MagicMock()

        pause_inj = FailureInjector(
            scenario=FailureScenario.PAUSE_BACKUP.value,
            primary_client=primary,
            secondary_client=secondary,
        )
        assert pause_inj.target_hub == "primary"
        assert pause_inj.client is primary

        delay_inj = FailureInjector(
            scenario=FailureScenario.DELAY_RESTORE.value,
            primary_client=primary,
            secondary_client=secondary,
        )
        assert delay_inj.target_hub == "secondary"
        assert delay_inj.client is secondary

        kill_inj = FailureInjector(
            scenario=FailureScenario.KILL_OBSERVABILITY_POD.value,
            primary_client=primary,
            secondary_client=secondary,
        )
        assert kill_inj.target_hub == "secondary"
        assert kill_inj.client is secondary

        with pytest.raises(ValueError, match="target hub: primary"):
            FailureInjector(scenario=FailureScenario.PAUSE_BACKUP.value, secondary_client=secondary)

    def test_random_scenario_routes_to_selected_hub(self):
        primary = MagicMock()
        secondary = MagicMock()

        with patch("tests.e2e.failure_injection.random.choice", return_value=FailureScenario.PAUSE_BACKUP):
            inj_primary = FailureInjector(
                scenario=FailureScenario.RANDOM.value,
                primary_client=primary,
                secondary_client=secondary,
            )
        assert inj_primary.scenario == FailureScenario.PAUSE_BACKUP
        assert inj_primary.target_hub == "primary"
        assert inj_primary.client is primary

        with patch("tests.e2e.failure_injection.random.choice", return_value=FailureScenario.DELAY_RESTORE):
            inj_secondary = FailureInjector(
                scenario=FailureScenario.RANDOM.value,
                primary_client=primary,
                secondary_client=secondary,
            )
        assert inj_secondary.scenario == FailureScenario.DELAY_RESTORE
        assert inj_secondary.target_hub == "secondary"
        assert inj_secondary.client is secondary

    def test_pause_backup_preserves_identity_and_original_paused_state(self):
        primary = MagicMock()
        primary.list_custom_resources.return_value = [
            {"metadata": {"name": "intentionally-paused"}, "spec": {"paused": True}},
            {"metadata": {"name": "active-schedule"}, "spec": {"paused": False}},
        ]

        injector = FailureInjector(
            scenario=FailureScenario.PAUSE_BACKUP.value,
            primary_client=primary,
            secondary_client=MagicMock(),
            dry_run=False,
        )
        inj_result = injector.inject()
        assert inj_result.success is True
        assert inj_result.details["schedule_name"] == "active-schedule"
        assert inj_result.details["original_paused"] is False

        # Subsequent cleanup must NOT re-list and must target 'active-schedule' directly
        primary.list_custom_resources.reset_mock()
        cleanup_result = injector.cleanup()
        assert cleanup_result.success is True
        primary.list_custom_resources.assert_not_called()
        primary.patch_custom_resource.assert_called_with(
            group=CLUSTER_BACKUP_API_GROUP,
            version=CLUSTER_BACKUP_API_VERSION,
            plural=BACKUP_SCHEDULE_PLURAL,
            name="active-schedule",
            patch={"spec": {"paused": False}},
            namespace=BACKUP_NAMESPACE,
        )

    def test_pause_backup_fails_closed_when_all_schedules_already_paused(self):
        primary = MagicMock()
        primary.list_custom_resources.return_value = [
            {"metadata": {"name": "pre-paused"}, "spec": {"paused": True}},
        ]

        injector = FailureInjector(
            scenario=FailureScenario.PAUSE_BACKUP.value,
            primary_client=primary,
            secondary_client=MagicMock(),
            dry_run=False,
        )
        inj_result = injector.inject()
        assert inj_result.success is False
        assert "No active (unpaused) BackupSchedule found to pause" in inj_result.message
        primary.patch_custom_resource.assert_not_called()
        cleanup_result = injector.cleanup()
        assert cleanup_result.success is True
        assert "No injection" in cleanup_result.message

    def test_pause_backup_cleanup_fails_closed_if_identity_missing(self):
        injector = FailureInjector(
            scenario=FailureScenario.PAUSE_BACKUP.value,
            primary_client=MagicMock(),
            secondary_client=MagicMock(),
            dry_run=False,
        )
        injector._injected = True
        cleanup_result = injector.cleanup()
        assert cleanup_result.success is False
        assert "missing recorded BackupSchedule identity" in cleanup_result.message

    def test_delay_restore_uses_backup_namespace_and_rejects_already_zero_replicas(self):
        active_secondary = MagicMock()
        active_secondary.get_deployment.return_value = {"spec": {"replicas": 2}}

        active_injector = FailureInjector(
            scenario=FailureScenario.DELAY_RESTORE.value,
            primary_client=MagicMock(),
            secondary_client=active_secondary,
            dry_run=False,
        )
        assert active_injector.VELERO_NAMESPACE == BACKUP_NAMESPACE
        assert active_injector.inject().success is True
        assert active_injector.cleanup().success is True
        assert active_secondary.scale_deployment.call_args_list[-1].kwargs == {
            "name": "velero",
            "namespace": BACKUP_NAMESPACE,
            "replicas": 2,
        }

        for invalid_deployment in (
            {"spec": {"replicas": 0}},
            {"spec": {"replicas": None}},
            {"spec": {}},
            {"spec": {"replicas": False}},
            {"spec": {"replicas": -1}},
            {"spec": {"replicas": "2"}},
            {"spec": {"replicas": 2.5}},
        ):
            invalid_secondary = MagicMock()
            invalid_secondary.get_deployment.return_value = invalid_deployment
            invalid_injector = FailureInjector(
                scenario=FailureScenario.DELAY_RESTORE.value,
                primary_client=MagicMock(),
                secondary_client=invalid_secondary,
                dry_run=False,
            )
            inj_result = invalid_injector.inject()
            assert inj_result.success is False
            assert "invalid or non-positive replica count" in inj_result.message
            cleanup_result = invalid_injector.cleanup()
            assert cleanup_result.success is True
            assert "No injection" in cleanup_result.message
            invalid_secondary.scale_deployment.assert_not_called()

    @pytest.mark.resilience
    def test_orchestrator_fails_cycle_when_injection_never_triggers_or_cleanup_fails(self, tmp_path):
        primary = MagicMock()
        secondary = MagicMock()
        primary.list_custom_resources.return_value = [
            {"metadata": {"name": "acm-hub-backup"}, "spec": {"paused": False}}
        ]

        config = RunConfig(
            primary_context="hub1",
            secondary_context="hub2",
            inject_failure="pause-backup",
            inject_at_phase="primary_prep",
            dry_run=False,
            cycles=1,
            output_dir=Path(tmp_path),
        )
        orchestrator = E2EOrchestrator(config)

        # Case 1: injection never triggers (phases succeed without invoking callback at primary_prep)
        with (
            patch.object(orchestrator, "_create_clients", return_value=(primary, secondary)),
            patch.object(orchestrator, "_create_state_manager", return_value=MagicMock()),
            patch.object(orchestrator, "_write_cycle_metrics"),
            patch.object(orchestrator.phase_handlers, "run_all_phases", return_value=[]),
        ):
            res_never = orchestrator._run_cycle(1, "hub1", "hub2")
        assert res_never.success is False
        assert res_never.error == "Configured failure injection 'pause-backup' at phase 'primary_prep' never executed"
        assert any(
            pr.phase_name == "failure_injection" and not pr.success and pr.error == res_never.error
            for pr in res_never.phase_results
        )

        # Case 2: injection succeeds on primary hub, then cleanup patch raises an error
        primary.patch_custom_resource.side_effect = [None, RuntimeError("API timeout during unpause")]

        def run_phases_with_callback(*args, **kwargs):
            cb = kwargs.get("phase_callback")
            if cb:
                cb("primary_prep", "before")
                cb("primary_prep", "after")
            return []

        with (
            patch.object(orchestrator, "_create_clients", return_value=(primary, secondary)),
            patch.object(orchestrator, "_create_state_manager", return_value=MagicMock()),
            patch.object(orchestrator, "_write_cycle_metrics"),
            patch.object(orchestrator.phase_handlers, "run_all_phases", side_effect=run_phases_with_callback),
        ):
            res_cleanup_fail = orchestrator._run_cycle(2, "hub1", "hub2")
        assert res_cleanup_fail.success is False
        assert "API timeout during unpause" in res_cleanup_fail.error
        assert any(
            pr.phase_name == "failure_injection_cleanup" and not pr.success for pr in res_cleanup_fail.phase_results
        )

    def test_early_pause_backup_cleanup_preserves_paused_schedule_after_primary_prep(self, tmp_path):
        primary = MagicMock()
        primary.list_custom_resources.return_value = [
            {"metadata": {"name": "acm-hub-backup"}, "spec": {"paused": False}}
        ]
        secondary = MagicMock()
        config = RunConfig(
            primary_context="hub1",
            secondary_context="hub2",
            inject_failure="pause-backup",
            inject_at_phase="primary_prep",
            dry_run=False,
            cycles=1,
            output_dir=Path(tmp_path),
        )
        orchestrator = E2EOrchestrator(config)

        def run_with_primary_prep_success(*args, **kwargs):
            cb = kwargs.get("phase_callback")
            results = kwargs["results"]
            if cb:
                cb("primary_prep", "before")
            results.append(
                PhaseResult(
                    phase_name="primary_prep",
                    success=True,
                    start_time=datetime.now(timezone.utc),
                    end_time=datetime.now(timezone.utc),
                )
            )
            return results

        with (
            patch.object(orchestrator, "_create_clients", return_value=(primary, secondary)),
            patch.object(orchestrator, "_create_state_manager", return_value=MagicMock()),
            patch.object(orchestrator, "_write_cycle_metrics"),
            patch.object(orchestrator.phase_handlers, "run_all_phases", side_effect=run_with_primary_prep_success),
        ):
            res_preserved = orchestrator._run_cycle(1, "hub1", "hub2")

        assert res_preserved.success is True
        # Exactly one patch call (inject); cleanup must NOT unpause once primary_prep succeeded
        assert primary.patch_custom_resource.call_count == 1
        assert primary.patch_custom_resource.call_args.kwargs["patch"] == {"spec": {"paused": True}}

        # If primary_prep failed before pausing, cleanup must unpause back to paused=False
        primary.patch_custom_resource.reset_mock()

        def run_with_primary_prep_failure(*args, **kwargs):
            cb = kwargs.get("phase_callback")
            results = kwargs["results"]
            if cb:
                cb("primary_prep", "before")
            results.append(
                PhaseResult(
                    phase_name="primary_prep",
                    success=False,
                    start_time=datetime.now(timezone.utc),
                    end_time=datetime.now(timezone.utc),
                    error="prep failed",
                )
            )
            return results

        with (
            patch.object(orchestrator, "_create_clients", return_value=(primary, secondary)),
            patch.object(orchestrator, "_create_state_manager", return_value=MagicMock()),
            patch.object(orchestrator, "_write_cycle_metrics"),
            patch.object(orchestrator.phase_handlers, "run_all_phases", side_effect=run_with_primary_prep_failure),
        ):
            res_restored = orchestrator._run_cycle(2, "hub1", "hub2")

        assert res_restored.success is False
        assert primary.patch_custom_resource.call_count == 2
        assert primary.patch_custom_resource.call_args.kwargs["patch"] == {"spec": {"paused": False}}

    def test_pause_backup_at_activation_fails_before_primary_prep_runs(self, tmp_path):
        primary = MagicMock()
        secondary = MagicMock()
        orchestrator = E2EOrchestrator(
            RunConfig(
                primary_context="hub1",
                secondary_context="hub2",
                inject_failure="pause-backup",
                inject_at_phase="activation",
                dry_run=False,
                cycles=1,
                output_dir=Path(tmp_path),
            )
        )

        with (
            patch.object(orchestrator, "_create_clients", return_value=(primary, secondary)),
            patch.object(orchestrator, "_create_state_manager", return_value=MagicMock()),
            patch.object(orchestrator, "_write_cycle_metrics"),
            patch.object(orchestrator.phase_handlers, "run_all_phases") as mock_run_all_phases,
        ):
            res = orchestrator._run_cycle(1, "hub1", "hub2")

        assert res.success is False
        mock_run_all_phases.assert_not_called()
        primary.patch_custom_resource.assert_not_called()
        assert any(
            pr.phase_name == "failure_injection" and not pr.success and "primary_prep" in (pr.error or "")
            for pr in res.phase_results
        )

    def test_pause_backup_at_primary_prep_fails_when_all_schedules_already_paused(self, tmp_path):
        primary = MagicMock()
        primary.list_custom_resources.return_value = [
            {"metadata": {"name": "acm-hub-backup"}, "spec": {"paused": True}}
        ]
        secondary = MagicMock()
        orchestrator = E2EOrchestrator(
            RunConfig(
                primary_context="hub1",
                secondary_context="hub2",
                inject_failure="pause-backup",
                inject_at_phase="primary_prep",
                dry_run=False,
                cycles=1,
                output_dir=Path(tmp_path),
            )
        )

        def run_until_primary_prep_injection(*args, **kwargs):
            cb = kwargs.get("phase_callback")
            results = kwargs["results"]
            results.append(
                PhaseResult(
                    phase_name="preflight",
                    success=True,
                    start_time=datetime.now(timezone.utc),
                    end_time=datetime.now(timezone.utc),
                )
            )
            if cb:
                cb("primary_prep", "before")
            return results

        with (
            patch.object(orchestrator, "_create_clients", return_value=(primary, secondary)),
            patch.object(orchestrator, "_create_state_manager", return_value=MagicMock()),
            patch.object(orchestrator, "_write_cycle_metrics"),
            patch.object(orchestrator.phase_handlers, "run_all_phases", side_effect=run_until_primary_prep_injection),
        ):
            res = orchestrator._run_cycle(1, "hub1", "hub2")

        assert res.success is False
        assert primary.patch_custom_resource.call_count == 0
        assert any(
            pr.phase_name == "failure_injection"
            and not pr.success
            and "No active (unpaused) BackupSchedule found to pause" in (pr.error or "")
            for pr in res.phase_results
        )

    def test_random_scenario_phase_defaults_and_compatibility_filtering(self):
        primary = MagicMock()
        secondary = MagicMock()

        with patch("tests.e2e.failure_injection.random.choice", return_value=FailureScenario.PAUSE_BACKUP):
            inj_pause = FailureInjector(
                scenario=FailureScenario.RANDOM.value,
                primary_client=primary,
                secondary_client=secondary,
            )
        assert inj_pause.scenario == FailureScenario.PAUSE_BACKUP
        assert inj_pause.inject_at_phase.value == "primary_prep"
        assert inj_pause.validate_phase_compatibility() is None

        with patch("tests.e2e.failure_injection.random.choice", return_value=FailureScenario.DELAY_RESTORE):
            inj_delay = FailureInjector(
                scenario=FailureScenario.RANDOM.value,
                primary_client=primary,
                secondary_client=secondary,
            )
        assert inj_delay.scenario == FailureScenario.DELAY_RESTORE
        assert inj_delay.inject_at_phase.value == "activation"
        assert inj_delay.validate_phase_compatibility() is None

        captured_candidates: list[list[FailureScenario]] = []

        def fake_choice(seq):
            captured_candidates.append(list(seq))
            return seq[0]

        with patch("tests.e2e.failure_injection.random.choice", side_effect=fake_choice):
            inj_activation = FailureInjector(
                scenario=FailureScenario.RANDOM.value,
                inject_at_phase="activation",
                primary_client=primary,
                secondary_client=secondary,
            )
        assert captured_candidates == [[FailureScenario.DELAY_RESTORE, FailureScenario.KILL_OBSERVABILITY_POD]]
        assert inj_activation.scenario != FailureScenario.PAUSE_BACKUP
        assert inj_activation.validate_phase_compatibility() is None

    def test_early_pause_backup_cleanup_preserves_checkpointed_pause_when_primary_prep_fails_later(self, tmp_path):
        """If pause_backup_schedule succeeds inside PrimaryPreparation before a later step fails, cleanup preserves pause."""
        now = datetime.now(timezone.utc)
        schedule_state = {"paused": False}
        primary = MagicMock()
        secondary = MagicMock()

        def fake_list_custom_resources(*args, **kwargs):
            plural = kwargs.get("plural")
            if plural == "multiclusterhubs":
                return [{"metadata": {"name": "multiclusterhub"}, "status": {"currentVersion": "2.14.2"}}]
            if plural == "backupschedules":
                return [{"metadata": {"name": "acm-hub-backup"}, "spec": {"paused": schedule_state["paused"]}}]
            return []

        def fake_patch_custom_resource(*args, **kwargs):
            patch_body = kwargs.get("patch") or {}
            paused_val = (patch_body.get("spec") or {}).get("paused")
            if isinstance(paused_val, bool):
                schedule_state["paused"] = paused_val
            return {}

        def fake_list_custom_resources_strict(*args, **kwargs):
            return StrictReadOutcome.from_items(fake_list_custom_resources(*args, **kwargs))

        primary.list_custom_resources.side_effect = fake_list_custom_resources
        primary.list_custom_resources_strict.side_effect = fake_list_custom_resources_strict
        primary.patch_custom_resource.side_effect = fake_patch_custom_resource
        mch_item = [{"metadata": {"name": "multiclusterhub"}, "status": {"currentVersion": "2.14.2"}}]
        secondary.list_custom_resources.return_value = mch_item
        secondary.list_custom_resources_strict.return_value = StrictReadOutcome.from_items(mch_item)
        # Second PrimaryPreparation step fails after pause_backup_schedule already checkpointed
        primary.list_managed_clusters.side_effect = RuntimeError("ManagedCluster list failed")

        state = StateManager(str(tmp_path / "prep_partial_state.json"))
        config = RunConfig(
            primary_context="hub1",
            secondary_context="hub2",
            inject_failure="pause-backup",
            inject_at_phase="primary_prep",
            dry_run=False,
            cycles=1,
            output_dir=Path(tmp_path / "out"),
            state_dir=Path(tmp_path / "state"),
        )
        orchestrator = E2EOrchestrator(config)
        preflight_config: PreflightConfig = {
            "primary_version": "2.14.2",
            "secondary_version": "2.14.2",
            "primary_observability_detected": False,
            "secondary_observability_detected": False,
            "has_observability": False,
            "expected_managed_cluster_names": [],
            "expected_managed_cluster_count": 0,
        }

        with (
            patch.object(orchestrator, "_create_clients", return_value=(primary, secondary)),
            patch.object(orchestrator, "_create_state_manager", return_value=state),
            patch.object(orchestrator, "_write_cycle_metrics"),
            patch.object(
                orchestrator.phase_handlers,
                "run_preflight",
                return_value=PhaseResult("preflight", True, now, now, config=preflight_config),
            ),
        ):
            res = orchestrator._run_cycle(1, "hub1", "hub2")

        assert res.success is False
        assert state.is_step_completed("pause_backup_schedule") is True
        assert schedule_state["paused"] is True
        assert primary.patch_custom_resource.call_count == 1
        assert primary.patch_custom_resource.call_args.kwargs["patch"] == {"spec": {"paused": True}}

    def test_late_injection_failure_preserves_activation_and_swaps_next_cycle_contexts(self, tmp_path):
        now = datetime.now(timezone.utc)
        preflight_config: PreflightConfig = {
            "primary_version": "2.14.2",
            "secondary_version": "2.14.2",
            "primary_observability_detected": False,
            "secondary_observability_detected": False,
            "has_observability": False,
            "expected_managed_cluster_names": ["spoke-1"],
            "expected_managed_cluster_count": 1,
        }

        def fake_create_clients(primary_ctx: str, secondary_ctx: str):
            p = MagicMock()
            s = MagicMock()
            # Secondary Velero lookup fails in cycle 1 injection at finalization
            s.get_deployment.return_value = None
            return p, s

        config = RunConfig(
            primary_context="hub1",
            secondary_context="hub2",
            inject_failure="delay-restore",
            inject_at_phase="finalization",
            dry_run=False,
            cycles=2,
            cooldown_seconds=0,
            stop_on_failure=False,
            output_dir=Path(tmp_path / "out"),
            state_dir=Path(tmp_path / "state"),
        )
        orchestrator = E2EOrchestrator(config)
        handlers = orchestrator.phase_handlers

        recorded_contexts: list[tuple[int, str, str]] = []
        orig_run_cycle = orchestrator._run_cycle

        def spy_run_cycle(cycle_num: int, primary_context: str, secondary_context: str):
            recorded_contexts.append((cycle_num, primary_context, secondary_context))
            return orig_run_cycle(cycle_num, primary_context, secondary_context)

        with (
            patch.object(orchestrator, "_init_metrics_logger", return_value=None),
            patch.object(orchestrator, "_create_clients", side_effect=fake_create_clients),
            patch.object(
                orchestrator,
                "_create_state_manager",
                side_effect=lambda cid, p, s: StateManager(str(tmp_path / f"{cid}_state.json")),
            ),
            patch.object(orchestrator, "_run_cycle", side_effect=spy_run_cycle),
            patch.object(
                handlers,
                "run_preflight",
                return_value=PhaseResult("preflight", True, now, now, config=preflight_config),
            ),
            patch.object(
                handlers,
                "run_primary_prep",
                return_value=PhaseResult("primary_prep", True, now, now),
            ),
            patch.object(
                handlers,
                "run_activation",
                return_value=PhaseResult("activation", True, now, now),
            ),
            patch.object(
                handlers,
                "run_post_activation",
                return_value=PhaseResult("post_activation", True, now, now),
            ),
            patch.object(
                handlers,
                "run_finalization",
                return_value=PhaseResult("finalization", True, now, now),
            ),
        ):
            run_result = orchestrator.run_all_cycles()

        assert recorded_contexts == [(1, "hub1", "hub2"), (2, "hub2", "hub1")]
        assert len(run_result.cycles) == 2
        assert run_result.cycles[0].success is False
        assert orchestrator._cycle_changed_hubs(run_result.cycles[0]) is True
        assert any(pr.phase_name == "activation" and pr.success for pr in run_result.cycles[0].phase_results)
        assert any(pr.phase_name == "failure_injection" and not pr.success for pr in run_result.cycles[0].phase_results)

    def test_analyzer_includes_zero_phase_failed_cycles_in_overall_metrics_and_html(self, tmp_path):
        results_dir = Path(tmp_path / "run_002")
        config = RunConfig(
            primary_context="hub1",
            secondary_context="hub2",
            cycles=2,
            cooldown_seconds=0,
            stop_on_failure=False,
            output_dir=results_dir.parent,
            state_dir=Path(tmp_path / "state"),
        )
        orchestrator = E2EOrchestrator(config)
        orchestrator.run_output_dir = results_dir
        results_dir.mkdir(parents=True, exist_ok=True)
        (results_dir / "metrics").mkdir(exist_ok=True)
        (results_dir / "states").mkdir(exist_ok=True)

        now = datetime.now(timezone.utc)
        from tests.e2e.orchestrator import RunResult
        from tests.e2e.phase_handlers import CycleResult

        run_result = RunResult(
            run_id="run_002",
            config=config,
            cycles=[
                CycleResult(
                    cycle_id="cycle_001",
                    cycle_num=1,
                    success=True,
                    start_time=now,
                    end_time=now,
                    primary_context="hub1",
                    secondary_context="hub2",
                    phase_results=[
                        PhaseResult(phase_name=p, success=True, start_time=now, end_time=now)
                        for p in ("preflight", "primary_prep", "activation", "post_activation", "finalization")
                    ],
                ),
                CycleResult(
                    cycle_id="cycle_002",
                    cycle_num=2,
                    success=False,
                    start_time=now,
                    end_time=now,
                    primary_context="hub2",
                    secondary_context="hub1",
                    phase_results=[],
                    error="client init failed",
                ),
            ],
            start_time=now,
            end_time=now,
            success_count=1,
            failure_count=1,
        )
        orchestrator._write_cycle_metrics(run_result.cycles[0])
        orchestrator._write_final_summary(run_result)

        analyzer = E2ETestAnalyzer(str(results_dir))
        assert analyzer.load_test_data() is True
        perf = analyzer.analyze_performance()
        assert perf["overall_metrics"]["total_cycles"] == 2
        assert perf["overall_metrics"]["successful_cycles"] == 1
        assert perf["overall_metrics"]["failed_cycles"] == 1
        assert perf["overall_metrics"]["overall_success_rate"] == 50.0
        assert perf["cycle_performance"][2]["success"] is False

        report_path = results_dir / "report.html"
        assert analyzer.generate_html_report(str(report_path)) is True
        html = report_path.read_text(encoding="utf-8")
        assert "1/2" in html
        assert "50.0%" in html
        assert "<td>2</td>" in html
        assert "<td>FAILED</td>" in html

    def test_analyzer_averages_only_measured_cycles_for_aggregate_summary(self, tmp_path):
        results_dir = tmp_path / "run_agg_avg"
        metrics_dir = results_dir / "metrics"
        results_dir.mkdir(parents=True)
        metrics_dir.mkdir(parents=True)

        summary_payload = {
            "run_id": "run_agg_avg",
            "total_cycles": 2,
            "success_count": 2,
            "failure_count": 0,
        }
        (results_dir / "summary.json").write_text(json.dumps(summary_payload), encoding="utf-8")

        (results_dir / "cycle_results.csv").write_text(
            "cycle,phase,status,start_time,end_time,duration_seconds,exit_code\n"
            "cycle_001,preflight,SUCCESS,2026-01-01T00:00:00+00:00,2026-01-01T00:01:00+00:00,60.0,0\n",
            encoding="utf-8",
        )

        analyzer = E2ETestAnalyzer(str(results_dir))
        assert analyzer.load_test_data() is True
        perf = analyzer.analyze_performance()
        assert perf["overall_metrics"]["total_cycles"] == 2
        assert perf["overall_metrics"]["avg_cycle_duration"] == pytest.approx(60.0)

    def test_analyzer_selects_latest_restore_by_started_timestamp(self, tmp_path):
        results_dir = tmp_path / "run_restore_order"
        metrics_dir = results_dir / "metrics"
        results_dir.mkdir(parents=True)
        metrics_dir.mkdir(parents=True)

        out_of_order_snapshot = {
            "timestamp": "2026-01-01T00:03:00+00:00",
            "metric_type": "resource_snapshot",
            "primary": {"managed_clusters": [], "backup_schedules": []},
            "secondary": {
                "managed_clusters": [],
                "restores": [
                    {"name": "restore-new", "phase": "Started", "started": "2026-01-01T00:02:00+00:00"},
                    {"name": "restore-old", "phase": "Finished", "started": "2026-01-01T00:01:00+00:00"},
                ],
            },
        }
        empty_snapshot = {
            "timestamp": "2026-01-01T00:04:00+00:00",
            "metric_type": "resource_snapshot",
            "primary": {"managed_clusters": [], "backup_schedules": []},
            "secondary": {"managed_clusters": [], "restores": ["not-a-dict"]},
        }
        (metrics_dir / "metrics.jsonl").write_text(
            json.dumps(out_of_order_snapshot) + "\n" + json.dumps(empty_snapshot) + "\n",
            encoding="utf-8",
        )

        analyzer = E2ETestAnalyzer(str(results_dir))
        assert analyzer.load_test_data() is True
        trends = analyzer.analyze_resource_trends()
        assert trends["backup_restore_status"][0]["restore_phase"] == "Started"
        assert trends["backup_restore_status"][1]["restore_phase"] == "none"

    def test_full_mode_waits_for_backup_stability_when_only_injection_cleanup_fails(self, tmp_path):
        now = datetime.now(timezone.utc)
        preflight_config: PreflightConfig = {
            "primary_version": "2.14.2",
            "secondary_version": "2.14.2",
            "primary_observability_detected": False,
            "secondary_observability_detected": False,
            "has_observability": False,
            "expected_managed_cluster_names": ["spoke-1"],
            "expected_managed_cluster_count": 1,
        }

        cycle1_secondary = MagicMock()
        cycle1_secondary.get_deployment.return_value = {"spec": {"replicas": 1}}
        # First scale_deployment call scales Velero to 0 on injection; cleanup scale-up raises RuntimeError.
        cycle1_secondary.scale_deployment.side_effect = [None, RuntimeError("Cleanup API failure")]

        cycle2_secondary = MagicMock()
        cycle2_secondary.get_deployment.return_value = {"spec": {"replicas": 1}}
        cycle2_secondary.scale_deployment.return_value = {}

        client_pairs = [
            (MagicMock(), cycle1_secondary),
            (MagicMock(), cycle2_secondary),
        ]

        config = RunConfig(
            primary_context="hub1",
            secondary_context="hub2",
            method="full",
            inject_failure="delay-restore",
            inject_at_phase="activation",
            dry_run=False,
            cycles=2,
            cooldown_seconds=0,
            stop_on_failure=False,
            output_dir=Path(tmp_path / "out"),
            state_dir=Path(tmp_path / "state"),
        )
        orchestrator = E2EOrchestrator(config)
        handlers = orchestrator.phase_handlers
        recorded_contexts: list[tuple[int, str, str]] = []
        orig_run_cycle = orchestrator._run_cycle

        def spy_run_cycle(cycle_num: int, primary_context: str, secondary_context: str):
            recorded_contexts.append((cycle_num, primary_context, secondary_context))
            return orig_run_cycle(cycle_num, primary_context, secondary_context)

        def fake_run_all_phases(*args, **kwargs):
            cb = kwargs.get("phase_callback")
            results = kwargs["results"]
            if cb:
                cb("preflight", "before")
            results.append(PhaseResult("preflight", True, now, now, config=preflight_config))
            if cb:
                cb("primary_prep", "before")
            results.append(PhaseResult("primary_prep", True, now, now))
            if cb:
                cb("activation", "before")
            for phase_name in ("activation", "post_activation", "finalization"):
                results.append(PhaseResult(phase_name, True, now, now))
            return results

        wait_calls: list[str] = []

        with (
            patch.object(orchestrator, "_init_metrics_logger", return_value=None),
            patch.object(orchestrator, "_create_clients", side_effect=lambda p, s: client_pairs.pop(0)),
            patch.object(
                orchestrator,
                "_create_state_manager",
                side_effect=lambda cid, p, s: StateManager(str(tmp_path / f"{cid}_state.json")),
            ),
            patch.object(orchestrator, "_run_cycle", side_effect=spy_run_cycle),
            patch.object(handlers, "run_all_phases", side_effect=fake_run_all_phases),
            patch.object(
                orchestrator,
                "_wait_for_full_backup_stability",
                side_effect=lambda ctx: wait_calls.append(ctx),
            ),
        ):
            run_result = orchestrator.run_all_cycles()

        assert recorded_contexts == [(1, "hub1", "hub2"), (2, "hub2", "hub1")]
        assert run_result.cycles[0].success is False
        assert any(
            pr.phase_name == "failure_injection_cleanup" and not pr.success for pr in run_result.cycles[0].phase_results
        )
        assert wait_calls == ["hub2"]


@pytest.mark.parametrize("outcome", ["Completed", "FailedValidation"])
def test_stability_wait_treats_queued_backup_as_in_progress(tmp_path, outcome):
    """A Velero 1.18 queued Backup keeps the soak stability wait polling until it leaves the
    in-flight set; a FailedValidation outcome is not waited on (#429)."""

    def backup(schedule_type, name, phase, completed=None):
        status = {"phase": phase}
        if completed:
            status["completionTimestamp"] = completed
        return {
            "metadata": {
                "name": name,
                "creationTimestamp": completed or "2026-12-06T10:10:00Z",
                "labels": {ACM_BACKUP_SCHEDULE_TYPE_LABEL: schedule_type},
            },
            "status": status,
        }

    settled = [
        backup(schedule_type, f"acm-{prefix}-schedule-1", "Completed", "2026-12-06T10:00:00Z")
        for schedule_type, prefix in (
            ("managedClusters", "managed-clusters"),
            ("credentials", "credentials"),
            ("resources", "resources"),
        )
    ]
    queued = backup("resources", "acm-resources-schedule-2", "Queued")
    after = backup("resources", "acm-resources-schedule-2", outcome, "2026-12-06T10:20:00Z")
    client = MagicMock()
    # A fifth LIST would raise StopIteration: the wait must settle on the fourth.
    client.list_custom_resources.side_effect = [
        settled + [queued],
        settled + [queued],
        settled + [after],
        settled + [after],
    ]
    orchestrator = E2EOrchestrator(
        RunConfig(primary_context="hub1", secondary_context="hub2", dry_run=False, cycles=1, output_dir=Path(tmp_path))
    )
    clock = iter(range(100_000))

    with (
        patch("tests.e2e.orchestrator.KubeClient", return_value=client),
        patch("tests.e2e.orchestrator.time.sleep"),
        patch("tests.e2e.orchestrator.time.time", side_effect=lambda: next(clock)),
    ):
        orchestrator._wait_for_full_backup_stability("hub1", timeout=600)

    # Two polls see the queued Backup, two more prove the set stable; the base stops after two.
    # A FailedValidation Backup is neither in flight nor completed, so the set settles without it.
    assert client.list_custom_resources.call_count == 4
