"""#418: preflight refuses an ACM minor that has no pinned controller contract.

Activation resolves the destination hub's live minor through
lib.migration_evidence.controller_contract_for_acm_minor and refuses an unmapped
one with ``unknown_acm_minor``. Before #418 that refusal fired only at ACTIVATION,
after PRIMARY_PREP had already paused the BackupSchedule, disabled auto-import and
scaled down the Thanos compactor on the primary hub. Preflight now runs the same
lookup on every hub it reads, against the same table, so the pair is refused before
any change. The collection half and the cross-form-factor parity live in
ansible_collections/tomazb/acm_switchover/tests/unit/test_preflight_acm_minor_contract.py
and tests/test_preflight_acm_minor_parity.py.
"""

import logging
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from acm_switchover import run_switchover
from lib.cli_outcomes import report_target
from lib.migration_evidence import ACM_MINOR_CONTRACTS
from lib.report_artifacts import build_operation_report
from lib.strict_read import StrictReadOutcome
from lib.utils import Phase, StateManager
from modules.preflight import ValidationReporter, VersionValidator
from modules.preflight.reporter import _public_check_category
from modules.preflight_coordinator import PreflightValidator

CHECK = "ACM controller contract"


def _hub(version):
    """A hub client whose MultiClusterHub reports ``version`` (``None``: no currentVersion)."""
    client = Mock()
    status = {} if version is None else {"currentVersion": version}
    client.get_custom_resource.return_value = {"metadata": {"name": "multiclusterhub"}, "status": status}
    return client


def _contract_results(reporter):
    return {r["check"]: r for r in reporter.results if r["check"].startswith(CHECK)}


def _run(primary_version, secondary_version, *, restore_only=False):
    reporter = ValidationReporter()
    primary = None if restore_only else _hub(primary_version)
    VersionValidator(reporter).run(primary, _hub(secondary_version))
    return reporter, _contract_results(reporter)


REFUSED = [
    pytest.param("5.0.1", id="acm-5.0"),
    pytest.param("2.11.3", id="acm-2.11"),
    pytest.param("2.18.0", id="future-2.x-minor"),
]
UNPARSEABLE = [
    pytest.param("unknown", id="literal-unknown"),
    pytest.param("", id="empty"),
    pytest.param("v2.14.2", id="prefixed"),
    pytest.param("2", id="no-minor"),
    pytest.param("garbage", id="garbage"),
]


@pytest.mark.parametrize("version", REFUSED)
def test_an_unmapped_minor_fails_preflight_on_both_hubs(version):
    reporter, results = _run(version, version)

    assert set(results) == {f"{CHECK} (primary)", f"{CHECK} (secondary)"}
    for result in results.values():
        assert result["passed"] is False and result["critical"] is True
        assert result["message"].startswith("unknown_acm_minor: ")
        assert version in result["message"]
    assert {f["check"] for f in reporter.critical_failures()} >= set(results)


@pytest.mark.parametrize("version", UNPARSEABLE)
def test_an_unparseable_version_fails_closed(version):
    _reporter, results = _run(version, version)

    assert set(results) == {f"{CHECK} (primary)", f"{CHECK} (secondary)"}
    for result in results.values():
        assert result["passed"] is False and result["critical"] is True
        assert result["message"].startswith("unknown_acm_minor: ")
        assert "not parseable" in result["message"]


@pytest.mark.parametrize(
    ("version", "contract"),
    [("2.14.2", "legacy_2_12_2_16"), ("2.16.0-rc1", "legacy_2_12_2_16"), ("2.17.0", "active_2_17")],
)
def test_a_pinned_minor_passes_with_its_contract(version, contract):
    reporter, results = _run(version, version)

    assert len(results) == 2
    for result in results.values():
        assert result["passed"] is True and result["critical"] is True
        assert contract in result["message"]
    assert reporter.critical_failures() == []


def test_restore_only_checks_the_secondary_only():
    _reporter, results = _run(None, "5.0.1", restore_only=True)

    assert set(results) == {f"{CHECK} (secondary)"}
    assert results[f"{CHECK} (secondary)"]["passed"] is False


def test_restore_only_refuses_a_multiclusterhub_without_current_version():
    """_detect_version records a pass with "unknown" here, and restore-only has no match check."""
    reporter, results = _run(None, None, restore_only=True)

    assert [r["passed"] for r in reporter.results if r["check"] == "ACM version (secondary)"] == [True]
    (result,) = results.values()
    assert result["passed"] is False and "not parseable" in result["message"]
    assert [f["check"] for f in reporter.critical_failures()] == [f"{CHECK} (secondary)"]


def test_the_refusal_lists_the_accepted_minors_from_the_table():
    _reporter, results = _run("5.0.1", "5.0.1")

    assert len(results) == 2
    for result in results.values():
        assert result["message"].endswith(f"accepted minors: {', '.join(ACM_MINOR_CONTRACTS)}")


def test_the_check_is_driven_by_the_contract_table():
    """A minor added to the table passes and a removed one is refused, with no second list to edit."""
    saved = dict(ACM_MINOR_CONTRACTS)
    try:
        ACM_MINOR_CONTRACTS["5.0"] = "active_2_17"
        del ACM_MINOR_CONTRACTS["2.14"]
        _reporter, accepted = _run("5.0.1", "5.0.1")
        _reporter, refused = _run("2.14.2", "2.14.2")
    finally:  # restore in place and in order: the accepted list is printed in table order
        ACM_MINOR_CONTRACTS.clear()
        ACM_MINOR_CONTRACTS.update(saved)

    assert len(accepted) == len(refused) == 2
    assert all(r["passed"] for r in accepted.values())
    assert not any(r["passed"] for r in refused.values())


def test_the_check_has_its_own_public_log_category():
    """Not "ACM version": the console must name the failing check, not a neighbouring one."""
    assert _public_check_category(f"{CHECK} (primary)") == CHECK
    assert _public_check_category(f"{CHECK} (secondary)") == CHECK


def test_the_refusal_is_logged_with_its_reason_code(caplog):
    caplog.set_level(logging.ERROR, logger="acm_switchover")

    _run("5.0.1", "5.0.1")

    refusals = [r.getMessage() for r in caplog.records if "unknown_acm_minor" in r.getMessage()]
    assert len(refusals) == 2
    assert any("primary hub" in message for message in refusals)
    assert any("secondary hub" in message for message in refusals)


# -- The workflow: refused at PREFLIGHT, so PRIMARY_PREP never runs ---------------------------


def _preflight_with_real_version_validator(version):
    """PreflightValidator with every other validator stubbed and the real VersionValidator."""

    def build(primary, secondary, *args, **kwargs):
        validator = PreflightValidator(_hub(version), _hub(version), *args, **kwargs)
        validator.primary.list_managed_clusters_strict.return_value = StrictReadOutcome.from_items([])
        validator.kubeconfig_validator.run = Mock()
        validator.tooling_validator.run = Mock()
        validator.namespace_validator.run = Mock()
        validator.hub_component_validator.run = Mock()
        validator.backup_validator.run = Mock()
        validator.backup_schedule_validator.run = Mock()
        validator.backup_storage_location_validator.run = Mock()
        validator.cluster_deployment_validator.run = Mock()
        validator.managed_cluster_backup_validator.run = Mock()
        validator.passive_sync_validator.run = Mock()
        validator.observability_detector.detect = Mock(return_value=(False, False))
        validator.observability_prereq_validator.run = Mock()
        return validator

    return build


def _args(tmp_path, *, validate_only):
    return SimpleNamespace(
        force=False,
        validate_only=validate_only,
        state_file=str(tmp_path / "state.json"),
        method="passive",
        skip_rbac_validation=True,
        skip_observability_checks=False,
        old_hub_action="secondary",
        argocd_manage=False,
    )


def _successful_phase(next_phase):
    def handler(_args, phase_state, *_rest):
        phase_state.set_phase(next_phase)
        return True

    return handler


def _switchover(tmp_path, version, *, validate_only):
    args = _args(tmp_path, validate_only=validate_only)
    state = StateManager(args.state_file)
    with patch("acm_switchover.PreflightValidator", side_effect=_preflight_with_real_version_validator(version)), patch(
        "modules.preflight_coordinator.AutoImportStrategyValidator"
    ), patch(
        "acm_switchover._run_phase_primary_prep", side_effect=_successful_phase(Phase.PRIMARY_PREP)
    ) as primary_prep, patch(
        "acm_switchover._run_phase_activation", side_effect=_successful_phase(Phase.ACTIVATION)
    ) as activation, patch(
        "acm_switchover._run_phase_post_activation", side_effect=_successful_phase(Phase.POST_ACTIVATION)
    ), patch(
        "acm_switchover._run_phase_finalization", side_effect=_successful_phase(Phase.FINALIZATION)
    ):
        result = run_switchover(args, state, Mock(), Mock(), logging.getLogger("acm_switchover"))
    return result, state, primary_prep, activation


@pytest.mark.parametrize("version", ["5.0.1", "2.11.3"])
def test_an_unmapped_minor_stops_the_switchover_before_primary_prep(tmp_path, version):
    result, state, primary_prep, activation = _switchover(tmp_path, version, validate_only=False)

    assert result is False
    primary_prep.assert_not_called()
    activation.assert_not_called()
    assert state.get_current_phase() == Phase.FAILED
    assert state.get_last_error_phase() == Phase.PREFLIGHT


def test_validate_only_reports_the_refusal_with_its_reason_code(tmp_path):
    result, state, primary_prep, _activation = _switchover(tmp_path, "5.0.1", validate_only=True)

    assert result is False
    primary_prep.assert_not_called()
    args = _args(tmp_path, validate_only=True)
    report_type, _filename = report_target(args)
    report = build_operation_report(report_type, "fail", "python", args, state.capture_state_snapshot())
    failures = [r for r in report["results"] if r["details"]["check"].startswith(CHECK) and r["status"] == "fail"]
    assert {r["details"]["check"] for r in failures} == {f"{CHECK} (primary)", f"{CHECK} (secondary)"}
    assert all(r["severity"] == "critical" and "unknown_acm_minor" in r["message"] for r in failures)


def test_an_accepted_minor_reaches_primary_prep(tmp_path):
    _result, _state, primary_prep, activation = _switchover(tmp_path, "2.14.2", validate_only=False)

    primary_prep.assert_called_once()
    activation.assert_called_once()
