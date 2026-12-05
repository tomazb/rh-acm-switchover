import sys
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

# Allow direct imports from repo root
sys.path.insert(0, str(Path(__file__).parent.parent))

from lib.constants import AUTO_IMPORT_STRATEGY_DEFAULT  # noqa: F401
from lib.constants import (
    AUTO_IMPORT_STRATEGY_KEY,
    AUTO_IMPORT_STRATEGY_SYNC,
    IMPORT_CONTROLLER_CONFIGMAP,
    MCE_NAMESPACE,
)
from lib.exceptions import SwitchoverError
from lib.run_record import HubFacts, RunRecord
from lib.utils import StateManager
from modules.activation import SecondaryActivation
from modules.finalization import Finalization
from modules.preflight import AutoImportStrategyValidator, ValidationReporter


@pytest.mark.unit
class TestAutoImportPreflight:
    def test_secondary_with_existing_clusters_and_default(self):
        reporter = ValidationReporter()
        validator = AutoImportStrategyValidator(reporter)
        primary = Mock()
        secondary = Mock()

        # Primary 2.14 default
        primary_cm = None
        primary.get_configmap.return_value = primary_cm
        # Secondary has one non-local cluster, default strategy
        secondary.get_configmap.return_value = None
        secondary.list_custom_resources.return_value = [
            {"metadata": {"name": "cluster-a"}},
            {"metadata": {"name": "local-cluster"}},
        ]

        validator.run(primary, secondary, primary_version="2.14.0", secondary_version="2.14.1")

        # Expect a warning (non-critical) on secondary suggesting ImportAndSync
        msgs = [r for r in reporter.results if r["check"].startswith("Auto-Import Strategy (secondary)")]
        assert msgs, "Expected secondary auto-import strategy message"
        assert msgs[0]["passed"] is False
        assert "ImportAndSync" in msgs[0]["message"]

    def test_primary_non_default_warns(self):
        reporter = ValidationReporter()
        validator = AutoImportStrategyValidator(reporter)
        primary = Mock()
        secondary = Mock()

        primary.get_configmap.return_value = {"data": {AUTO_IMPORT_STRATEGY_KEY: AUTO_IMPORT_STRATEGY_SYNC}}
        secondary.get_configmap.return_value = None
        secondary.list_custom_resources.return_value = []

        validator.run(primary, secondary, primary_version="2.14.0", secondary_version="2.14.0")
        msgs = [r for r in reporter.results if r["check"].startswith("Auto-Import Strategy (primary)")]
        assert msgs and msgs[0]["passed"] is False


@pytest.mark.unit
class TestActivationManageFlag:
    def test_sets_import_and_sync_when_flag_on(self, tmp_path):
        # Prepare state with ACM >= 2.14
        state = StateManager(str(tmp_path / "state.json"))
        RunRecord(state).record_hub_facts(HubFacts(secondary_version="2.14.2"))

        # Mock client with one non-local managed cluster and default strategy
        client = Mock()
        client.list_custom_resources.return_value = [{"metadata": {"name": "c1"}}]
        client.get_configmap.return_value = None

        act = SecondaryActivation(
            secondary_client=client,
            state_manager=state,
            method="passive",
            manage_auto_import_strategy=True,
        )

        # Call internal helper directly to keep the test focused
        act._maybe_set_auto_import_strategy()

        client.create_or_patch_configmap.assert_called_once()
        args, kwargs = client.create_or_patch_configmap.call_args
        assert kwargs["namespace"] == MCE_NAMESPACE
        assert kwargs["name"] == IMPORT_CONTROLLER_CONFIGMAP
        assert kwargs["data"][AUTO_IMPORT_STRATEGY_KEY] == AUTO_IMPORT_STRATEGY_SYNC
        assert RunRecord(state).auto_import_override_pending() is True

    def test_raises_when_explicit_management_fails(self, tmp_path):
        """Explicit autoImportStrategy management should fail closed on patch errors."""
        state = StateManager(str(tmp_path / "state.json"))
        RunRecord(state).record_hub_facts(HubFacts(secondary_version="2.14.2"))

        client = Mock()
        client.list_custom_resources.return_value = [{"metadata": {"name": "cluster-a"}}]
        client.get_configmap.return_value = None
        client.create_or_patch_configmap.side_effect = RuntimeError("permission denied")

        act = SecondaryActivation(
            secondary_client=client,
            state_manager=state,
            method="passive",
            manage_auto_import_strategy=True,
        )

        with pytest.raises(SwitchoverError, match="autoImportStrategy"):
            act._maybe_set_auto_import_strategy()

    def test_detect_only_logs_warning_when_strategy_lookup_fails(self, tmp_path):
        """Detect-only mode should remain non-fatal when strategy lookup fails."""
        state = StateManager(str(tmp_path / "state.json"))
        RunRecord(state).record_hub_facts(HubFacts(secondary_version="2.14.2"))

        client = Mock()
        client.list_custom_resources.return_value = [{"metadata": {"name": "cluster-a"}}]
        client.get_configmap.side_effect = RuntimeError("temporary API error")

        act = SecondaryActivation(
            secondary_client=client,
            state_manager=state,
            method="passive",
            manage_auto_import_strategy=False,
        )

        with patch("modules.activation.logger") as logger:
            act._maybe_set_auto_import_strategy()

        logger.warning.assert_called_once()

    @pytest.mark.parametrize("manage", [True, False], ids=["manage-enabled", "detect-only"])
    def test_handles_sdk_to_dict_configmap_with_none_data(self, tmp_path, manage):
        """#462: Real V1ConfigMap(data=None).to_dict() must not raise AttributeError."""
        from kubernetes.client import V1ConfigMap, V1ObjectMeta

        state = StateManager(str(tmp_path / "state.json"))
        RunRecord(state).record_hub_facts(HubFacts(secondary_version="2.14.2"))
        client = Mock()
        client.list_custom_resources.return_value = [{"metadata": {"name": "cluster-a"}}]
        client.get_configmap.return_value = V1ConfigMap(
            metadata=V1ObjectMeta(name=IMPORT_CONTROLLER_CONFIGMAP),
            data=None,
        ).to_dict()

        act = SecondaryActivation(
            secondary_client=client,
            state_manager=state,
            method="passive",
            manage_auto_import_strategy=manage,
        )
        with patch("modules.activation.logger") as logger:
            act._maybe_set_auto_import_strategy()

        if manage:
            client.create_or_patch_configmap.assert_called_once()
        else:
            client.create_or_patch_configmap.assert_not_called()
            logger.warning.assert_not_called()
            assert any("Detect-only" in call_obj.args[0] for call_obj in logger.info.call_args_list)


@pytest.mark.unit
class TestFinalizationReset:
    def test_does_not_reset_without_state_flag(self, tmp_path):
        state = StateManager(str(tmp_path / "state.json"))
        fin = Finalization(
            secondary_client=Mock(),
            state_manager=state,
            acm_version="2.14.1",
            manage_auto_import_strategy=True,
        )
        # Pretend ImportAndSync is set but not managed by this run
        fin.secondary.get_configmap.return_value = {"data": {AUTO_IMPORT_STRATEGY_KEY: AUTO_IMPORT_STRATEGY_SYNC}}

        fin._ensure_auto_import_default()

        fin.secondary.delete_configmap.assert_not_called()

    def test_clears_state_flag_after_reset(self, tmp_path):
        state = StateManager(str(tmp_path / "state.json"))
        RunRecord(state).record_auto_import_override()
        fin = Finalization(
            secondary_client=Mock(),
            state_manager=state,
            acm_version="2.14.1",
            manage_auto_import_strategy=False,
        )
        fin.secondary.get_configmap.return_value = {"data": {AUTO_IMPORT_STRATEGY_KEY: AUTO_IMPORT_STRATEGY_SYNC}}

        fin._ensure_auto_import_default()

        fin.secondary.delete_configmap.assert_called_once_with(MCE_NAMESPACE, IMPORT_CONTROLLER_CONFIGMAP)
        assert RunRecord(state).auto_import_override_pending() is False
