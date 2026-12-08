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

import copy
import json
import logging
from pathlib import Path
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


def _mch(version, name="multiclusterhub"):
    status = {} if version is None else {"currentVersion": version}
    return {"metadata": {"name": name}, "status": status}


def _hub(version, *extra_mchs):
    """A hub client whose MultiClusterHub reports ``version`` (``None``: no currentVersion).

    The strict LIST serves every MultiClusterHub; the named GET serves the first one.
    """
    client = Mock()
    items = [_mch(version)] + list(extra_mchs)
    client.get_custom_resource.return_value = items[0]
    client.list_custom_resources_strict.return_value = StrictReadOutcome.from_items(items)
    return client


def _contract_results(reporter):
    return {r["check"]: r for r in reporter.results if r["check"].startswith(CHECK)}


def _run(primary_version, secondary_version, *, restore_only=False):
    reporter = ValidationReporter()
    primary = None if restore_only else _hub(primary_version)
    VersionValidator(reporter).run(primary, _hub(secondary_version))
    return reporter, _contract_results(reporter)


REFUSED = [
    pytest.param("5.1.0", id="acm-5.1"),
    pytest.param("2.13.7", id="acm-2.13-dropped"),
    pytest.param("2.12.9", id="acm-2.12-dropped"),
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
    [
        ("2.14.2", "legacy_2_12_2_16"),
        ("2.16.0-rc1", "legacy_2_12_2_16"),
        ("2.17.0", "active_2_17"),
        ("5.0.1", "active_2_17"),
        ("5.0", "active_2_17"),
    ],
)
def test_a_pinned_minor_passes_with_its_contract(version, contract):
    reporter, results = _run(version, version)

    assert len(results) == 2
    for result in results.values():
        assert result["passed"] is True and result["critical"] is True
        assert contract in result["message"]
    assert reporter.critical_failures() == []


def test_restore_only_checks_the_secondary_only():
    _reporter, results = _run(None, "5.1.0", restore_only=True)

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
    _reporter, results = _run("5.1.0", "5.1.0")

    assert len(results) == 2
    for result in results.values():
        assert result["message"].endswith(f"accepted minors: {', '.join(ACM_MINOR_CONTRACTS)}")


def test_the_check_is_driven_by_the_contract_table():
    """A minor added to the table passes and a removed one is refused, with no second list to edit."""
    saved = dict(ACM_MINOR_CONTRACTS)
    try:
        ACM_MINOR_CONTRACTS["5.1"] = "active_2_17"
        del ACM_MINOR_CONTRACTS["2.14"]
        _reporter, accepted = _run("5.1.0", "5.1.0")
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

    _run("5.1.0", "5.1.0")

    refusals = [r.getMessage() for r in caplog.records if "unknown_acm_minor" in r.getMessage()]
    assert len(refusals) == 2
    assert any("primary hub" in message for message in refusals)
    assert any("secondary hub" in message for message in refusals)


# -- The workflow: refused at PREFLIGHT, so PRIMARY_PREP never runs ---------------------------


def _preflight_with_real_version_validator(version):
    """PreflightValidator with every other validator stubbed and the real VersionValidator."""

    def build(primary, secondary, *args, **kwargs):
        validator = PreflightValidator(_hub(version) if primary is not None else None, _hub(version), *args, **kwargs)
        if validator.primary is not None:
            validator.primary.list_managed_clusters_strict.return_value = StrictReadOutcome.from_items([])
        validator.kubeconfig_validator.run = Mock()
        validator.tooling_validator.run = Mock()
        validator.namespace_validator.run = Mock()
        validator.hub_component_validator.run = Mock()
        validator.backup_validator.run = Mock()
        validator.backup_validator.check_activation_eligibility = Mock()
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


@pytest.mark.parametrize("version", ["5.1.0", "2.11.3"])
def test_an_unmapped_minor_stops_the_switchover_before_primary_prep(tmp_path, version):
    result, state, primary_prep, activation = _switchover(tmp_path, version, validate_only=False)

    assert result is False
    primary_prep.assert_not_called()
    activation.assert_not_called()
    assert state.get_current_phase() == Phase.FAILED
    assert state.get_last_error_phase() == Phase.PREFLIGHT


def test_validate_only_reports_the_refusal_with_its_reason_code(tmp_path):
    result, state, primary_prep, _activation = _switchover(tmp_path, "5.1.0", validate_only=True)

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


# -- Review round 1: the MultiClusterHub inventory must be one complete, unique LIST ----------


def test_a_second_multiclusterhub_fails_preflight_even_when_the_named_one_is_accepted():
    reporter = ValidationReporter()
    VersionValidator(reporter).run(_hub("2.14.2"), _hub("2.14.2", _mch("5.1.0", name="other-hub")))

    results = _contract_results(reporter)
    secondary = results[f"{CHECK} (secondary)"]
    assert secondary["passed"] is False
    assert secondary["message"].startswith("multiclusterhub_not_unique: ")
    assert "found 2" in secondary["message"]
    assert results[f"{CHECK} (primary)"]["passed"] is True
    assert f"{CHECK} (secondary)" in {f["check"] for f in reporter.critical_failures()}


@pytest.mark.parametrize(
    ("outcome", "code"),
    [
        pytest.param(StrictReadOutcome.from_items([]), "multiclusterhub_not_unique", id="none"),
        pytest.param(StrictReadOutcome.error("read_failed"), "multiclusterhub_unreadable", id="read-failed"),
        pytest.param(StrictReadOutcome.crd_absent("kind_not_served"), "multiclusterhub_unreadable", id="not-served"),
        pytest.param(Mock(), "multiclusterhub_unreadable", id="not-a-strict-outcome"),
    ],
)
def test_an_unproven_inventory_fails_preflight_closed(outcome, code):
    client = Mock()
    client.list_custom_resources_strict.return_value = outcome
    reporter = ValidationReporter()
    VersionValidator(reporter).run(None, client)

    (result,) = _contract_results(reporter).values()
    assert result["passed"] is False and result["message"].startswith(f"{code}: ")
    versions = [r for r in reporter.results if r["check"] == "ACM version (secondary)"]
    assert [r["passed"] for r in versions] == [False]


def test_a_raising_read_fails_preflight_closed():
    client = Mock()
    client.list_custom_resources_strict.side_effect = RuntimeError("boom")
    reporter = ValidationReporter()
    VersionValidator(reporter).run(None, client)

    (result,) = _contract_results(reporter).values()
    assert result["message"].startswith("multiclusterhub_unreadable: ")


# -- Review round 1: primary preparation decides again at every entry ------------------------


def _prep_hub(version, *extra_mchs):
    """A hub where every primary-preparation write would succeed, so only the gate can stop it."""
    client = _hub(version, *extra_mchs)

    def list_resources(*_args, **kwargs):
        if kwargs.get("plural") == "backupschedules":
            return [{"metadata": {"name": "schedule-rhacm"}, "spec": {"paused": False}}]
        return []

    client.list_custom_resources.side_effect = list_resources
    client.list_managed_clusters.return_value = [{"metadata": {"name": "cluster1"}}]
    client.patch_custom_resource.return_value = True
    return client


_WRITES = ("patch_custom_resource", "delete_custom_resource", "patch_managed_cluster", "scale_statefulset")


def _writes(client):
    return [name for name in _WRITES if getattr(client, name).called]


def _prepare(tmp_path, primary, secondary, *, argocd_manage=False):
    from modules.primary_prep import PrimaryPreparation

    state = StateManager(str(tmp_path / "state.json"))
    prep = PrimaryPreparation(
        primary_client=primary,
        state_manager=state,
        acm_version="2.14.2",
        has_observability=False,
        argocd_manage=argocd_manage,
        secondary_client=secondary,
    )
    with patch("modules.primary_prep.ArgocdPauseRegister") as register:
        register.return_value.pause_hubs.return_value = Mock(blocked=0, failed=0, run_id=None)
        result = prep.prepare()
    return result, state, register


@pytest.mark.parametrize(
    ("primary_version", "secondary_version"),
    [("2.14.2", "5.1.0"), ("5.1.0", "2.14.2"), ("2.11.3", "2.11.3")],
    ids=["secondary-5.0", "primary-5.0", "both-2.11"],
)
def test_primary_preparation_refuses_an_unmapped_live_minor_before_any_write(
    tmp_path, primary_version, secondary_version
):
    primary, secondary = _prep_hub(primary_version), _prep_hub(secondary_version)

    result, state, register = _prepare(tmp_path, primary, secondary, argocd_manage=True)

    assert result is False
    assert _writes(primary) == [] and _writes(secondary) == []
    register.return_value.pause_hubs.assert_not_called()
    assert not state.is_step_completed("pause_backup_schedule")
    (error,) = state.get_errors()
    assert "unknown_acm_minor" in error["error"] and "before any further change" in error["error"]


def test_primary_preparation_refuses_a_second_multiclusterhub(tmp_path):
    primary = _prep_hub("2.14.2")
    secondary = _prep_hub("2.14.2", _mch("5.1.0", name="other-hub"))

    result, state, _register = _prepare(tmp_path, primary, secondary)

    assert result is False and _writes(primary) == []
    assert "multiclusterhub_not_unique" in state.get_errors()[0]["error"]


def test_primary_preparation_refuses_without_a_secondary_client(tmp_path):
    primary = _prep_hub("2.14.2")

    result, state, _register = _prepare(tmp_path, primary, None)

    assert result is False and _writes(primary) == []
    assert "multiclusterhub_unreadable" in state.get_errors()[0]["error"]


def test_primary_preparation_proceeds_on_a_pinned_minor(tmp_path):
    primary, secondary = _prep_hub("2.14.2"), _prep_hub("2.14.2")

    result, _state, _register = _prepare(tmp_path, primary, secondary)

    assert result is True
    assert "patch_custom_resource" in _writes(primary)


def test_a_resumed_primary_preparation_refuses_a_hub_upgraded_after_preflight(tmp_path):
    """Preflight passed earlier and is not rerun from PRIMARY_PREP; the live hub is now on 5.0."""
    from lib.run_record import HubFacts, RunRecord

    args = _args(tmp_path, validate_only=False)
    args.dry_run = False
    state = StateManager(args.state_file)
    RunRecord(state).record_hub_facts(HubFacts(primary_version="2.14.2", secondary_version="2.14.2"))
    state.set_phase(Phase.PRIMARY_PREP)
    state.mark_step_completed("pause_backup_schedule")  # an interrupted earlier attempt
    primary, secondary = _prep_hub("5.1.0"), _prep_hub("5.1.0")

    with patch("acm_switchover._run_phase_preflight") as preflight, patch(
        "acm_switchover._run_phase_activation", return_value=True
    ) as activation:
        result = run_switchover(args, state, primary, secondary, logging.getLogger("acm_switchover"))

    assert result is False
    preflight.assert_not_called()
    activation.assert_not_called()
    assert _writes(primary) == [] and _writes(secondary) == []
    assert not state.is_step_completed("disable_auto_import")
    assert "unknown_acm_minor" in state.get_errors()[-1]["error"]


# -- Review round 1: Python restore-only reruns preflight before its Argo CD pause -----------


def _restore_only_args(tmp_path):
    return SimpleNamespace(
        force=False,
        validate_only=False,
        dry_run=False,
        restore_only=True,
        state_file=str(tmp_path / "state.json"),
        method="full",
        skip_rbac_validation=True,
        skip_observability_checks=False,
        old_hub_action="none",
        argocd_manage=True,
    )


@pytest.mark.parametrize(
    ("resume", "version", "pauses"),
    [
        ("preflight-completed", "5.1.0", False),
        ("failed-in-preflight", "5.1.0", False),
        ("preflight-completed", "2.14.2", True),  # control: the pause is reachable on a pinned minor
    ],
)
def test_a_resumed_restore_only_reruns_preflight_before_its_argocd_pause(tmp_path, resume, version, pauses):
    """A pin, not a red-green test: the Python runner already allows the restore-only pause only at
    PREFLIGHT, after the preflight handler in the same pass, so no new gate is needed there. The
    collection playbook, which skips a completed preflight, got its own gate in restore_only.yml."""
    from acm_switchover import run_restore_only

    args = _restore_only_args(tmp_path)
    state = StateManager(args.state_file)
    state.set_phase(Phase.PREFLIGHT)
    if resume == "failed-in-preflight":
        state.add_error("earlier preflight failure", Phase.PREFLIGHT.value)
        state.set_phase(Phase.FAILED)

    with patch(
        "acm_switchover.PreflightValidator", side_effect=_preflight_with_real_version_validator(version)
    ) as validator_class, patch("modules.preflight_coordinator.AutoImportStrategyValidator"), patch(
        "acm_switchover.ArgocdPauseRegister"
    ) as register, patch(
        "acm_switchover._run_phase_activation", return_value=False
    ) as activation:
        register.return_value.pause_hubs.return_value = Mock(blocked=0, failed=0, run_id=None)
        result = run_restore_only(args, state, Mock(), logging.getLogger("acm_switchover"))

    assert result is False
    validator_class.assert_called_once()
    assert register.return_value.pause_hubs.called is pauses
    if not pauses:
        activation.assert_not_called()
        assert state.get_errors()[-1]["error"] == "Pre-flight validation failed! Cannot proceed."
        assert state.get_last_error_phase() == Phase.PREFLIGHT


# -- Review round 2: activation decides the live contract before its first write ------------

_ACTIVATION_WRITES = (
    "create_or_patch_configmap",
    "json_patch_custom_resource_guarded",
    "create_restore_guarded",
    "delete_restore_guarded",
    "patch_custom_resource",
    "create_custom_resource",
    "delete_custom_resource",
    "patch_managed_cluster",
)


def _destination(version):
    """A destination hub with a non-local ManagedCluster and no import-controller-config, so a
    requested --manage-auto-import-strategy would write ImportAndSync."""
    client = _hub(version)
    client.list_custom_resources.return_value = [
        {"metadata": {"name": "local-cluster"}},
        {"metadata": {"name": "cluster-a"}},
    ]
    client.get_configmap.return_value = None
    return client


def _activation_resume_args(tmp_path, method):
    return SimpleNamespace(
        force=False,
        validate_only=False,
        dry_run=False,
        state_file=str(tmp_path / "state.json"),
        method=method,
        activation_method="patch",
        manage_auto_import_strategy=True,
        old_hub_action="secondary",
        skip_rbac_validation=True,
        skip_observability_checks=False,
        argocd_manage=False,
        min_managed_clusters=None,
    )


@pytest.mark.parametrize("method", ["passive", "full"])
@pytest.mark.parametrize("resume", ["secondary_verify", "activation", "failed-in-activation"])
def test_a_resumed_activation_refuses_an_upgraded_destination_before_any_write(tmp_path, method, resume):
    """Preflight and primary preparation are behind the run; the saved secondary version is 2.14.2,
    the live destination now reports 5.1.0. Activation must refuse before its auto-import write."""
    from lib.constants import MANAGED_CLUSTER_EXPECTATION_DERIVED_FROM_PREFLIGHT
    from lib.run_record import HubFacts, RunRecord

    args = _activation_resume_args(tmp_path, method)
    state = StateManager(args.state_file)
    record = RunRecord(state)
    record.record_hub_facts(HubFacts(primary_version="2.14.2", secondary_version="2.14.2"))
    record.record_managed_cluster_expectation(["cluster-a"], 1, MANAGED_CLUSTER_EXPECTATION_DERIVED_FROM_PREFLIGHT)
    state.mark_step_completed("verify_passive_sync")  # an earlier attempt verified the passive Restore
    phase = Phase.SECONDARY_VERIFY if resume == "secondary_verify" else Phase.ACTIVATION
    state.set_phase(phase)
    if resume == "failed-in-activation":
        state.add_error("earlier activation failure", Phase.ACTIVATION.value)
        state.set_phase(Phase.FAILED)
    primary, secondary = _prep_hub("2.14.2"), _destination("5.1.0")

    with patch("acm_switchover._run_phase_preflight") as preflight, patch(
        "acm_switchover._run_phase_primary_prep"
    ) as primary_prep, patch("acm_switchover._run_phase_post_activation") as post_activation:
        result = run_switchover(args, state, primary, secondary, logging.getLogger("acm_switchover"))

    assert result is False
    preflight.assert_not_called()
    primary_prep.assert_not_called()
    post_activation.assert_not_called()
    assert [name for name in _ACTIVATION_WRITES if getattr(secondary, name).called] == []
    assert _writes(primary) == []
    error = state.get_errors()[-1]["error"]
    assert "unknown_acm_minor" in error and "before any further change" in error


@pytest.mark.parametrize("method", ["passive", "full"])
def test_a_pinned_destination_still_reaches_the_auto_import_write(tmp_path, method):
    """Control: on 2.14.2 the same resume reaches create_or_patch_configmap, the write the gate guards."""
    from lib.constants import MANAGED_CLUSTER_EXPECTATION_DERIVED_FROM_PREFLIGHT
    from lib.run_record import HubFacts, RunRecord

    args = _activation_resume_args(tmp_path, method)
    state = StateManager(args.state_file)
    record = RunRecord(state)
    record.record_hub_facts(HubFacts(primary_version="2.14.2", secondary_version="2.14.2"))
    record.record_managed_cluster_expectation(["cluster-a"], 1, MANAGED_CLUSTER_EXPECTATION_DERIVED_FROM_PREFLIGHT)
    state.mark_step_completed("verify_passive_sync")
    state.set_phase(Phase.ACTIVATION)
    secondary = _destination("2.14.2")

    with patch("acm_switchover._run_phase_post_activation"):
        run_switchover(args, state, _prep_hub("2.14.2"), secondary, logging.getLogger("acm_switchover"))

    secondary.create_or_patch_configmap.assert_called_once()


# -- #422: the recorded journal is proven before activation's first write ------------------------
# Amendment 2026-12-01 section 4.2 rule 2. The #418 gate reads the live MultiClusterHub only; a
# journal that is invalid, records another activation method, or was frozen on another ACM minor
# must refuse before the import-controller-config ConfigMap and any Restore or journal write.


def _vector_journal(case_id):
    path = Path(__file__).parent / "fixtures" / "r4_04_migration_evidence_vectors.json"
    cases = json.loads(path.read_text(encoding="utf-8"))["cases"]
    return copy.deepcopy(next(case for case in cases if case["id"] == case_id)["input"]["candidate"])


def _restore_with(case_id, **fields):
    journal = _vector_journal(case_id)
    journal["restore"].update(fields)
    return journal


_PATCH_ON_214 = "journal-passive-patch-pre-patch-null-generation-legacy"
_FULL_ON_214 = "journal-pre-mutation-full-restore-legacy"
_PATCH_ON_217 = "journal-passive-patch-pre-patch-null-generation-2.17"


@pytest.mark.parametrize(
    "method, journal, live, refusal, dry_run",
    [
        pytest.param(
            "passive",
            _restore_with(_PATCH_ON_214, acm_minor="2.11"),
            "2.14.2",
            "restore.acm_minor is invalid",
            False,
            id="minor-outside-the-table",
        ),
        pytest.param(
            "passive",
            _restore_with(_PATCH_ON_214, acm_minor="2.12"),
            "2.14.2",
            "restore.acm_minor is invalid",
            False,
            id="minor-dropped-2.12",
        ),
        pytest.param(
            "passive",
            _restore_with(_PATCH_ON_214, acm_minor="2.13"),
            "2.14.2",
            "restore.acm_minor is invalid",
            False,
            id="minor-dropped-2.13",
        ),
        pytest.param(
            "passive",
            _vector_journal(_PATCH_ON_217),
            "5.0.1",
            "(controller_lane_changed)",
            False,
            id="lane-changed-2.17-to-5.0",
        ),
        pytest.param(
            "passive",
            _restore_with(_PATCH_ON_214, controller_contract="active_2_17"),
            "2.14.2",
            "controller_contract_mismatch",
            False,
            id="contract-not-the-tables",
        ),
        pytest.param(
            "passive", _vector_journal(_PATCH_ON_214), "2.15.1", "(controller_lane_changed)", False, id="lane-changed"
        ),
        pytest.param(
            "full", _vector_journal(_FULL_ON_214), "2.15.1", "(controller_lane_changed)", False, id="lane-changed-full"
        ),
        pytest.param(
            "full",
            _vector_journal(_PATCH_ON_214),
            "2.14.2",
            "resume with the original activation method",
            False,
            id="kind-changed",
        ),
        pytest.param(
            "passive",
            _vector_journal(_PATCH_ON_214),
            "2.15.1",
            "(controller_lane_changed)",
            True,
            id="lane-changed-dry-run",
        ),
    ],
)
def test_a_resumed_activation_refuses_an_incompatible_journal_before_any_write(
    tmp_path, caplog, method, journal, live, refusal, dry_run
):
    """Preflight and primary preparation are behind the run; --manage-auto-import-strategy, a
    recorded 2.14+ secondary version and a non-local ManagedCluster would make activation write
    ImportAndSync. The journal check must refuse first, in a dry run too."""
    from lib.constants import MANAGED_CLUSTER_EXPECTATION_DERIVED_FROM_PREFLIGHT
    from lib.run_record import HubFacts, RunRecord

    args = _activation_resume_args(tmp_path, method)
    args.dry_run = dry_run
    state = StateManager(args.state_file)
    record = RunRecord(state)
    record.record_hub_facts(HubFacts(primary_version=live, secondary_version=live))
    record.record_managed_cluster_expectation(["cluster-a"], 1, MANAGED_CLUSTER_EXPECTATION_DERIVED_FROM_PREFLIGHT)
    state.mark_step_completed("verify_passive_sync")
    recorded = copy.deepcopy(journal)  # the comparison must not share the object the run holds
    state.state["config"]["migration_backups"] = copy.deepcopy(journal)
    state.set_phase(Phase.ACTIVATION)
    state.flush_state()
    before = (tmp_path / "state.json").read_bytes()
    primary, secondary = _prep_hub(live), _destination(live)
    primary.dry_run = secondary.dry_run = dry_run

    with patch("acm_switchover._run_phase_post_activation") as post_activation:
        result = run_switchover(args, state, primary, secondary, logging.getLogger("acm_switchover"))

    assert result is False
    post_activation.assert_not_called()
    assert [name for name in _ACTIVATION_WRITES if getattr(secondary, name).called] == []
    assert _writes(primary) == []
    assert refusal in caplog.text
    if not dry_run:  # a dry run rehearses the state (StateManager.rehearse) and keeps no error record
        assert refusal in state.get_errors()[-1]["error"]
    else:  # #422 review: a preview leaves the state file byte-identical, the phase entry included
        assert (tmp_path / "state.json").read_bytes() == before
    stored = json.loads((tmp_path / "state.json").read_text(encoding="utf-8"))
    assert stored["config"]["migration_backups"] == recorded


@pytest.mark.parametrize("dry_run", [False, True], ids=["execute", "dry-run"])
def test_a_resumed_activation_refuses_an_unreadable_destination_as_a_read_failure(tmp_path, caplog, dry_run):
    """#422 review: with a recorded journal, an unreadable destination MultiClusterHub refuses as
    multiclusterhub_unreadable before any write: never as a lane change, and never by passing a
    journal check it could not make."""
    from lib.constants import MANAGED_CLUSTER_EXPECTATION_DERIVED_FROM_PREFLIGHT
    from lib.run_record import HubFacts, RunRecord

    journal = _vector_journal(_PATCH_ON_214)
    args = _activation_resume_args(tmp_path, "passive")
    args.dry_run = dry_run
    state = StateManager(args.state_file)
    record = RunRecord(state)
    record.record_hub_facts(HubFacts(primary_version="2.14.2", secondary_version="2.14.2"))
    record.record_managed_cluster_expectation(["cluster-a"], 1, MANAGED_CLUSTER_EXPECTATION_DERIVED_FROM_PREFLIGHT)
    state.mark_step_completed("verify_passive_sync")
    state.state["config"]["migration_backups"] = copy.deepcopy(journal)
    state.set_phase(Phase.ACTIVATION)
    state.flush_state()
    primary, secondary = _prep_hub("2.14.2"), _destination("2.14.2")
    secondary.list_custom_resources_strict.return_value = StrictReadOutcome.error("read_failed")
    primary.dry_run = secondary.dry_run = dry_run

    with patch("acm_switchover._run_phase_post_activation") as post_activation:
        result = run_switchover(args, state, primary, secondary, logging.getLogger("acm_switchover"))

    assert result is False
    post_activation.assert_not_called()
    assert [name for name in _ACTIVATION_WRITES if getattr(secondary, name).called] == []
    assert _writes(primary) == []
    assert "multiclusterhub_unreadable" in caplog.text
    assert "controller_lane_changed" not in caplog.text
    if not dry_run:
        assert "multiclusterhub_unreadable" in state.get_errors()[-1]["error"]
    stored = json.loads((tmp_path / "state.json").read_text(encoding="utf-8"))
    assert stored["config"]["migration_backups"] == journal
