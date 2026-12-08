import itertools
import json
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, call, patch

import pytest

from lib import path_safety
from lib.cli_outcomes import (
    CliOperationHooks,
    phase_report_from_state,
    report_target,
    run_operation_mode,
    run_setup_mode,
    write_python_report,
)
from lib.constants import (
    REPORT_FILENAME_DECOMMISSION,
    REPORT_FILENAME_PREFLIGHT,
    REPORT_FILENAME_RESTORE_ONLY,
    REPORT_FILENAME_SWITCHOVER,
    REPORT_TYPE_DECOMMISSION,
    REPORT_TYPE_PREFLIGHT,
    REPORT_TYPE_RESTORE,
    REPORT_TYPE_SWITCHOVER,
)
from lib.exceptions import SwitchoverError
from lib.utils import Phase, StateIdentityMismatch, StateManager


def test_report_target_maps_cli_modes():
    assert report_target(SimpleNamespace(validate_only=True, decommission=False, restore_only=False)) == (
        REPORT_TYPE_PREFLIGHT,
        REPORT_FILENAME_PREFLIGHT,
    )
    assert report_target(SimpleNamespace(validate_only=False, decommission=True, restore_only=False)) == (
        REPORT_TYPE_DECOMMISSION,
        REPORT_FILENAME_DECOMMISSION,
    )
    assert report_target(SimpleNamespace(validate_only=False, decommission=False, restore_only=True)) == (
        REPORT_TYPE_RESTORE,
        REPORT_FILENAME_RESTORE_ONLY,
    )
    assert report_target(SimpleNamespace(validate_only=False, decommission=False, restore_only=False)) == (
        REPORT_TYPE_SWITCHOVER,
        REPORT_FILENAME_SWITCHOVER,
    )


def test_selected_report_filename_matches_report_target_and_skips_setup():
    """Keep selected_report_filename and report_target aligned across all flags and skip setup."""
    for validate_only, decommission, restore_only, dry_run in itertools.product((False, True), repeat=4):
        args = SimpleNamespace(
            setup=False,
            validate_only=validate_only,
            decommission=decommission,
            restore_only=restore_only,
            dry_run=dry_run,
        )
        assert path_safety.selected_report_filename(args) == report_target(args)[1]

    setup_args = SimpleNamespace(
        setup=True,
        validate_only=False,
        decommission=False,
        restore_only=False,
        dry_run=False,
        report_dir="/tmp/reports",
    )
    assert path_safety.selected_report_filename(setup_args) is None
    with pytest.raises(ValueError, match="does not produce a report artifact"):
        report_target(setup_args)

    logger = Mock()
    with patch("lib.cli_outcomes.write_json_report_artifact") as write_artifact:
        write_python_report(setup_args, Mock(state_file="/tmp/state.json"), "pass", logger)
    write_artifact.assert_not_called()
    logger.error.assert_not_called()


def test_phase_report_from_state_marks_completed_and_failed_phases():
    state_snapshot = {
        "completed_steps": [
            {"name": "preflight_cluster_access"},
            {"name": "pause_backup_schedule"},
            {"name": "verify_clusters_connected"},
        ],
        "current_phase": Phase.FAILED.value,
        "errors": [{"phase": Phase.ACTIVATION.value, "message": "boom"}],
    }

    phases = phase_report_from_state(state_snapshot)

    assert phases["preflight"]["status"] == "pass"
    assert phases["primary_prep"]["steps"] == ["pause_backup_schedule"]
    assert phases["post_activation"]["steps"] == ["verify_clusters_connected"]
    assert phases["activation"]["status"] == "fail"


def test_phase_report_from_state_maps_every_recorded_step_name():
    """Every step name the CLI actually records must land in a report phase."""
    expected_phase_by_step = {
        "pause_argocd_apps": "primary_prep",
        "pause_backup_schedule": "primary_prep",
        "disable_auto_import": "primary_prep",
        "scale_down_thanos": "primary_prep",
        "verify_passive_sync": "activation",
        "activate_managed_clusters": "activation",
        "create_full_restore": "activation",
        "wait_restore_completion": "activation",
        "clear_destination_disable_auto_import": "activation",
        "apply_immediate_import_annotations": "activation",
        "verify_clusters_connected": "post_activation",
        "verify_klusterlet_connections": "post_activation",
        "verify_auto_import_cleanup": "post_activation",
        "scale_up_observability_components": "post_activation",
        "restart_observatorium_api": "post_activation",
        "verify_observability_pods": "post_activation",
        "verify_metrics_collection": "post_activation",
        "enable_backup_schedule": "finalization",
        "verify_backup_schedule_enabled": "finalization",
        "fix_backup_collision": "finalization",
        "verify_new_backups": "finalization",
        "verify_backup_integrity": "finalization",
        "verify_mch_health": "finalization",
        "handle_old_hub": "finalization",
        "verify_old_hub_state": "finalization",
        "disable_observability_on_secondary": "finalization",
        "reset_auto_import_strategy": "finalization",
    }

    state_snapshot = {
        "completed_steps": [{"name": name} for name in expected_phase_by_step],
        "current_phase": Phase.COMPLETED.value,
        "errors": [],
    }

    phases = phase_report_from_state(state_snapshot)

    reported_phase_by_step = {step: phase for phase, entry in phases.items() for step in entry["steps"]}
    assert reported_phase_by_step == expected_phase_by_step


def test_phase_report_from_state_prefers_recorded_phase():
    """A phase recorded at completion time wins over the static fallback map."""
    state_snapshot = {
        "completed_steps": [
            # restore-only runs the pause under PREFLIGHT (lib/operation_runners.py)
            {"name": "pause_argocd_apps", "phase": "preflight"},
            # invalid recorded phase falls back to the static map
            {"name": "pause_backup_schedule", "phase": "not-a-phase"},
        ],
        "current_phase": Phase.COMPLETED.value,
        "errors": [],
    }

    phases = phase_report_from_state(state_snapshot)

    assert phases["preflight"]["steps"] == ["pause_argocd_apps"]
    assert phases["primary_prep"]["steps"] == ["pause_backup_schedule"]


def test_phase_report_from_state_step_names_match_source():
    """Contract: every step-name literal in the CLI source resolves to a report phase."""
    import re
    from pathlib import Path

    from lib import constants
    from lib.cli_outcomes import fallback_phase_for_step

    repo_root = Path(__file__).resolve().parent.parent
    sources = (
        sorted((repo_root / "modules").rglob("*.py"))
        + sorted((repo_root / "lib").rglob("*.py"))
        + [repo_root / "acm_switchover.py"]
    )
    pattern = re.compile(
        r"""(?:\.step|is_step_completed|mark_step_completed|clear_step_completed|step_name\s*=)\s*\(?\s*["']([^"']+)["']"""
    )

    step_names = set()
    for source in sources:
        step_names.update(pattern.findall(source.read_text()))
    step_names.update(value for name, value in vars(constants).items() if name.startswith("STEP_"))

    assert step_names, "source scan found no step names; the regex is broken"
    unmapped = sorted(name for name in step_names if fallback_phase_for_step(name) is None)
    assert not unmapped, f"steps missing from the report phase map: {unmapped}"


def test_phase_report_from_state_ignores_malformed_snapshot_entries():
    state_snapshot = {
        "completed_steps": [
            "not-a-step-mapping",
            {"name": "pause_backup_schedule"},
            None,
        ],
        "current_phase": Phase.FAILED.value,
        "errors": [
            "not-an-error-mapping",
            {"phase": Phase.ACTIVATION.value, "message": "boom"},
        ],
    }

    phases = phase_report_from_state(state_snapshot)

    assert phases["primary_prep"]["steps"] == ["pause_backup_schedule"]
    assert phases["activation"]["status"] == "fail"


def test_write_python_report_is_noop_without_report_dir_or_state():
    logger = Mock()

    write_python_report(SimpleNamespace(report_dir=None), Mock(), "pass", logger)
    write_python_report(SimpleNamespace(report_dir="/tmp/reports"), None, "pass", logger)

    logger.info.assert_not_called()
    logger.error.assert_not_called()


def test_write_python_report_builds_and_writes_artifact():
    args = SimpleNamespace(
        report_dir="/tmp/reports",
        validate_only=False,
        decommission=False,
        restore_only=False,
    )
    state = Mock()
    state.state_file = "/tmp/state.json"
    state.capture_state_snapshot.return_value = {
        "completed_steps": [{"name": "preflight_cluster_access"}],
        "current_phase": Phase.COMPLETED.value,
        "errors": [],
    }
    logger = Mock()

    with patch(
        "lib.cli_outcomes.build_operation_report", return_value={"schema_version": "1.0"}
    ) as build_report, patch(
        "lib.cli_outcomes.write_json_report_artifact",
        return_value="/tmp/reports/switchover-report.json",
    ) as write_artifact:
        write_python_report(args, state, "pass", logger)

    build_report.assert_called_once()
    write_artifact.assert_called_once_with(
        {"schema_version": "1.0"},
        "/tmp/reports/switchover-report.json",
        protected_path="/tmp/state.json",
    )
    logger.info.assert_called_once_with("Wrote report artifact: %s", "/tmp/reports/switchover-report.json")


@pytest.mark.parametrize(
    ("mode_kwargs", "filename"),
    [
        (
            {"dry_run": False, "validate_only": False, "decommission": False, "restore_only": False},
            "switchover-report.json",
        ),
        (
            {"dry_run": False, "validate_only": True, "decommission": False, "restore_only": False},
            "preflight-report.json",
        ),
        (
            {"dry_run": False, "validate_only": False, "decommission": True, "restore_only": False},
            "decommission-report.json",
        ),
        (
            {"dry_run": False, "validate_only": False, "decommission": False, "restore_only": True},
            "restore-only-report.json",
        ),
        (
            {"dry_run": True, "validate_only": False, "decommission": False, "restore_only": False},
            "switchover-report.json",
        ),
    ],
    ids=["execute", "validate-only", "decommission", "restore-only", "dry-run"],
)
@pytest.mark.parametrize("alias", ["same-path", "hardlink", "symlink", "absent", "ancestor"])
def test_report_cannot_overwrite_checkpoint_in_any_mode(tmp_path, mode_kwargs, filename, alias):
    destination = tmp_path / filename
    path = tmp_path / "state.json" if alias in ("hardlink", "symlink") else destination
    contents = (
        json.dumps(
            {
                "current_phase": Phase.PRIMARY_PREP.value,
                "completed_steps": [{"name": "pause_argocd"}],
            }
        ).encode("utf-8")
        + b"\n"
    )
    if alias == "ancestor":
        destination = path / "reports" / destination.name
    if alias in ("same-path", "hardlink", "symlink"):
        path.write_bytes(contents)
    if alias == "hardlink":
        destination.hardlink_to(path)
    if alias == "symlink":
        destination.symlink_to(path)
    state = StateManager(str(path), persist_state=False)

    write_python_report(SimpleNamespace(report_dir=str(destination.parent), **mode_kwargs), state, "pass", Mock())

    if alias in ("absent", "ancestor"):
        assert not path.exists()
    else:
        assert path.read_bytes() == contents
        reloaded = StateManager(str(path), persist_state=False)
        assert reloaded.get_current_phase() == Phase.PRIMARY_PREP


@pytest.mark.parametrize("restore_only", [False, True], ids=["switchover", "restore-only"])
@pytest.mark.parametrize("alias", ["same-path", "hardlink", "absent", "ancestor"])
def test_validate_only_report_cannot_overwrite_checkpoint(tmp_path, alias, restore_only):
    destination = tmp_path / "preflight-report.json"
    path = tmp_path / "state.json" if alias == "hardlink" else destination
    contents = f'{{ "current_phase": "{Phase.POST_ACTIVATION.value}" }}\n'.encode()
    if alias == "ancestor":
        destination = path / "reports" / destination.name
    if alias in ("same-path", "hardlink"):
        path.write_bytes(contents)
    if alias == "hardlink":
        destination.hardlink_to(path)
    state = StateManager(str(path), persist_state=False)

    write_python_report(
        SimpleNamespace(report_dir=str(destination.parent), validate_only=True, restore_only=restore_only),
        state,
        "pass",
        Mock(),
    )

    if alias in ("absent", "ancestor"):
        assert not path.exists()
    else:
        assert path.read_bytes() == contents


def test_write_python_report_logs_error_without_raising():
    args = SimpleNamespace(
        report_dir="/tmp/reports",
        validate_only=False,
        decommission=False,
        restore_only=False,
    )
    state = Mock()
    state.state_file = "/tmp/state.json"
    failure = RuntimeError("snapshot failed")
    state.capture_state_snapshot.side_effect = failure
    logger = Mock()

    write_python_report(args, state, "pass", logger)

    logger.error.assert_called_once_with("Failed to write report artifact: %s", failure)


@pytest.mark.parametrize("state_factory", [Mock, MagicMock], ids=["mock", "magic-mock"])
def test_write_python_report_uses_args_state_file_fallback_when_state_attr_non_path(tmp_path, state_factory):
    """When state.state_file is non-path (Mock/MagicMock), args.state_file must still protect it."""
    report_dir = tmp_path / "reports"
    report_dir.mkdir()
    checkpoint = report_dir / "switchover-report.json"
    checkpoint.write_text('{"current_phase": "activation"}\n', encoding="utf-8")

    args = SimpleNamespace(
        report_dir=str(report_dir),
        state_file=str(checkpoint),
        validate_only=False,
        decommission=False,
        restore_only=False,
    )
    state = state_factory()
    state.capture_state_snapshot.return_value = {
        "completed_steps": [{"name": "preflight_cluster_access"}],
        "current_phase": Phase.ACTIVATION.value,
        "errors": [],
    }
    logger = Mock()

    write_python_report(args, state, "pass", logger)

    assert checkpoint.read_text(encoding="utf-8") == '{"current_phase": "activation"}\n'
    logger.error.assert_called_once()
    assert path_safety.REPORT_STATE_CONFLICT_MESSAGE in str(logger.error.call_args[0][1])


@pytest.mark.parametrize("state_factory", [Mock, MagicMock], ids=["mock", "magic-mock"])
def test_write_python_report_refuses_when_no_valid_state_file_available(tmp_path, state_factory):
    """Without any valid state_file path, write_python_report must fail closed instead of calling O_TRUNC."""
    args = SimpleNamespace(
        report_dir=str(tmp_path),
        validate_only=False,
        decommission=False,
        restore_only=False,
    )
    state = state_factory()
    state.capture_state_snapshot.return_value = {
        "completed_steps": [{"name": "preflight_cluster_access"}],
        "current_phase": Phase.ACTIVATION.value,
        "errors": [],
    }
    logger = Mock()

    with patch("lib.cli_outcomes.write_json_report_artifact") as write_artifact:
        write_python_report(args, state, "pass", logger)

    write_artifact.assert_not_called()
    logger.error.assert_called_once()
    assert "Cannot safely write report artifact without a valid state file path to protect." in str(
        logger.error.call_args[0][1]
    )
    assert not (tmp_path / "switchover-report.json").exists()


def test_run_setup_mode_returns_success_exit_code_and_logs_success():
    logger = Mock()

    exit_code = run_setup_mode(
        SimpleNamespace(verbose=False),
        logger,
        run_setup=lambda args, logger: True,
        exit_success=0,
        exit_failure=1,
        exit_interrupt=130,
    )

    assert exit_code == 0
    logger.info.assert_called_once_with("\n✓ Setup completed successfully!")
    logger.warning.assert_not_called()
    logger.error.assert_not_called()


def test_run_setup_mode_handles_keyboard_interrupt():
    logger = Mock()

    def _raise_interrupt(args, logger):
        raise KeyboardInterrupt

    exit_code = run_setup_mode(
        SimpleNamespace(verbose=False),
        logger,
        run_setup=_raise_interrupt,
        exit_success=0,
        exit_failure=1,
        exit_interrupt=130,
    )

    assert exit_code == 130
    logger.warning.assert_called_once_with("\n\nSetup interrupted by user")
    logger.info.assert_not_called()
    logger.error.assert_not_called()


def test_run_setup_mode_returns_failure_exit_code_when_runner_returns_false():
    logger = Mock()

    exit_code = run_setup_mode(
        SimpleNamespace(verbose=False),
        logger,
        run_setup=lambda args, logger: False,
        exit_success=0,
        exit_failure=1,
        exit_interrupt=130,
    )

    assert exit_code == 1
    logger.error.assert_called_once_with("\n✗ Setup failed!")
    logger.info.assert_not_called()
    logger.warning.assert_not_called()


def test_run_setup_mode_logs_unexpected_exception_with_verbose_flag():
    logger = Mock()
    failure = RuntimeError("boom")

    def _raise_failure(args, logger):
        raise failure

    exit_code = run_setup_mode(
        SimpleNamespace(verbose=True),
        logger,
        run_setup=_raise_failure,
        exit_success=0,
        exit_failure=1,
        exit_interrupt=130,
    )

    assert exit_code == 1
    logger.error.assert_called_once_with("\n✗ Setup failed: %s", failure, exc_info=True)
    logger.info.assert_not_called()
    logger.warning.assert_not_called()


def test_run_operation_mode_returns_success_and_writes_pass_report():
    args = SimpleNamespace(argocd_resume_only=False, verbose=False, state_file="state.json")
    state = Mock()
    logger = Mock()
    reporter = Mock()
    hooks = CliOperationHooks(
        bind_runtime_hub_identities=Mock(),
        run_argocd_resume_only=Mock(),
        execute_operation=Mock(return_value=True),
        write_python_report=Mock(),
        gitops_reporter_factory=lambda: reporter,
    )

    exit_code = run_operation_mode(
        args,
        state,
        Mock(),
        Mock(),
        logger,
        should_bind_state=True,
        should_record_state_errors=True,
        hooks=hooks,
        exit_success=0,
        exit_failure=1,
        exit_interrupt=130,
    )

    assert exit_code == 0
    logger.info.assert_any_call("\n✓ Operation completed successfully!")
    hooks.write_python_report.assert_called_once_with(args, state, "pass", logger)
    reporter.print_report.assert_called_once()


def test_run_operation_mode_uses_generic_failure_message():
    args = SimpleNamespace(argocd_resume_only=False, verbose=False, state_file="state.json")
    state = Mock()
    logger = Mock()
    reporter = Mock()
    hooks = CliOperationHooks(
        bind_runtime_hub_identities=Mock(),
        run_argocd_resume_only=Mock(),
        execute_operation=Mock(return_value=False),
        write_python_report=Mock(),
        gitops_reporter_factory=lambda: reporter,
    )

    exit_code = run_operation_mode(
        args,
        state,
        Mock(),
        Mock(),
        logger,
        should_bind_state=True,
        should_record_state_errors=True,
        hooks=hooks,
        exit_success=0,
        exit_failure=1,
        exit_interrupt=130,
    )

    assert exit_code == 1
    logger.error.assert_any_call("\n✗ Operation failed!")
    hooks.write_python_report.assert_called_once_with(args, state, "fail", logger)
    reporter.print_report.assert_called_once()


def test_run_operation_mode_uses_resume_only_failure_message():
    args = SimpleNamespace(argocd_resume_only=True, verbose=False, state_file="state.json")
    state = Mock()
    logger = Mock()
    reporter = Mock()
    hooks = CliOperationHooks(
        bind_runtime_hub_identities=Mock(),
        run_argocd_resume_only=Mock(return_value=False),
        execute_operation=Mock(),
        write_python_report=Mock(),
        gitops_reporter_factory=lambda: reporter,
    )

    exit_code = run_operation_mode(
        args,
        state,
        Mock(),
        Mock(),
        logger,
        should_bind_state=False,
        should_record_state_errors=True,
        hooks=hooks,
        exit_success=0,
        exit_failure=1,
        exit_interrupt=130,
    )

    assert exit_code == 1
    logger.error.assert_any_call("\n✗ Argo CD resume failed or had nothing to restore.")
    hooks.write_python_report.assert_called_once_with(args, state, "fail", logger)
    reporter.print_report.assert_called_once()


def test_run_operation_mode_handles_keyboard_interrupt_without_recording_state_error():
    args = SimpleNamespace(argocd_resume_only=False, verbose=False, state_file="state.json")
    state = Mock()
    logger = Mock()
    reporter = Mock()
    hooks = CliOperationHooks(
        bind_runtime_hub_identities=Mock(side_effect=KeyboardInterrupt),
        run_argocd_resume_only=Mock(),
        execute_operation=Mock(),
        write_python_report=Mock(),
        gitops_reporter_factory=lambda: reporter,
    )

    exit_code = run_operation_mode(
        args,
        state,
        Mock(),
        Mock(),
        logger,
        should_bind_state=True,
        should_record_state_errors=True,
        hooks=hooks,
        exit_success=0,
        exit_failure=1,
        exit_interrupt=130,
    )

    assert exit_code == 130
    state.add_error.assert_not_called()
    logger.warning.assert_called_once_with("\n\nOperation interrupted by user")
    logger.info.assert_any_call("State saved to: %s", "state.json")
    logger.info.assert_any_call("Re-run the same command to resume from last successful step")
    hooks.write_python_report.assert_called_once_with(args, state, "fail", logger)
    reporter.print_report.assert_called_once()


def test_run_operation_mode_handles_keyboard_interrupt_without_state_file_attribute():
    args = SimpleNamespace(argocd_resume_only=False, verbose=False)
    state = Mock()
    logger = Mock()
    reporter = Mock()
    hooks = CliOperationHooks(
        bind_runtime_hub_identities=Mock(side_effect=KeyboardInterrupt),
        run_argocd_resume_only=Mock(),
        execute_operation=Mock(),
        write_python_report=Mock(),
        gitops_reporter_factory=lambda: reporter,
    )

    exit_code = run_operation_mode(
        args,
        state,
        Mock(),
        Mock(),
        logger,
        should_bind_state=True,
        should_record_state_errors=True,
        hooks=hooks,
        exit_success=0,
        exit_failure=1,
        exit_interrupt=130,
    )

    assert exit_code == 130
    state.add_error.assert_not_called()
    logger.info.assert_any_call("State saved to: %s", None)
    hooks.write_python_report.assert_called_once_with(args, state, "fail", logger)
    reporter.print_report.assert_called_once()


def test_run_operation_mode_records_unexpected_error_and_finalizes_report():
    args = SimpleNamespace(argocd_resume_only=False, verbose=False, state_file="state.json")
    state = Mock()
    logger = Mock()
    report_order = []
    reporter = Mock()
    reporter.print_report.side_effect = lambda: report_order.append("gitops")
    hooks = CliOperationHooks(
        bind_runtime_hub_identities=Mock(side_effect=RuntimeError("boom")),
        run_argocd_resume_only=Mock(),
        execute_operation=Mock(),
        write_python_report=lambda *call_args: report_order.append("report"),
        gitops_reporter_factory=lambda: reporter,
    )

    exit_code = run_operation_mode(
        args,
        state,
        Mock(),
        Mock(),
        logger,
        should_bind_state=True,
        should_record_state_errors=True,
        hooks=hooks,
        exit_success=0,
        exit_failure=1,
        exit_interrupt=130,
    )

    assert exit_code == 1
    state.add_error.assert_called_once_with("boom")
    assert report_order == ["report", "gitops"]


def test_run_operation_mode_handles_switchover_error_without_exc_info():
    args = SimpleNamespace(argocd_resume_only=False, verbose=True, state_file="state.json")
    state = Mock()
    logger = Mock()
    reporter = Mock()
    failure = SwitchoverError("bad news")
    hooks = CliOperationHooks(
        bind_runtime_hub_identities=Mock(),
        run_argocd_resume_only=Mock(),
        execute_operation=Mock(side_effect=failure),
        write_python_report=Mock(),
        gitops_reporter_factory=lambda: reporter,
    )

    exit_code = run_operation_mode(
        args,
        state,
        Mock(),
        Mock(),
        logger,
        should_bind_state=False,
        should_record_state_errors=True,
        hooks=hooks,
        exit_success=0,
        exit_failure=1,
        exit_interrupt=130,
    )

    assert exit_code == 1
    logger.error.assert_called_once_with("\n✗ %s", failure)
    state.add_error.assert_called_once_with("bad news")
    hooks.write_python_report.assert_called_once_with(args, state, "fail", logger)
    reporter.print_report.assert_called_once()


def test_run_operation_mode_identity_mismatch_never_touches_state():
    """A refused identity binding must not write errors into the refused state file."""
    args = SimpleNamespace(argocd_resume_only=False, verbose=False, state_file="state.json")
    state = Mock()
    logger = Mock()
    reporter = Mock()
    failure = StateIdentityMismatch("primary hub identity mismatch")
    hooks = CliOperationHooks(
        bind_runtime_hub_identities=Mock(side_effect=failure),
        run_argocd_resume_only=Mock(),
        execute_operation=Mock(),
        write_python_report=Mock(),
        gitops_reporter_factory=lambda: reporter,
    )

    exit_code = run_operation_mode(
        args,
        state,
        Mock(),
        Mock(),
        logger,
        should_bind_state=True,
        should_record_state_errors=True,
        hooks=hooks,
        exit_success=0,
        exit_failure=1,
        exit_interrupt=130,
    )

    assert exit_code == 1
    state.add_error.assert_not_called()
    logger.error.assert_any_call("\n✗ %s", failure)
    hooks.execute_operation.assert_not_called()
    hooks.write_python_report.assert_called_once_with(args, state, "fail", logger)
    reporter.print_report.assert_called_once()


def test_run_operation_mode_skips_state_error_when_recording_disabled():
    args = SimpleNamespace(argocd_resume_only=False, verbose=False, state_file="state.json")
    state = Mock()
    logger = Mock()
    reporter = Mock()
    hooks = CliOperationHooks(
        bind_runtime_hub_identities=Mock(side_effect=RuntimeError("boom")),
        run_argocd_resume_only=Mock(),
        execute_operation=Mock(),
        write_python_report=Mock(),
        gitops_reporter_factory=lambda: reporter,
    )

    exit_code = run_operation_mode(
        args,
        state,
        Mock(),
        Mock(),
        logger,
        should_bind_state=True,
        should_record_state_errors=False,
        hooks=hooks,
        exit_success=0,
        exit_failure=1,
        exit_interrupt=130,
    )

    assert exit_code == 1
    state.add_error.assert_not_called()
    hooks.write_python_report.assert_called_once_with(args, state, "fail", logger)


def test_an_interrupt_never_reports_state_saved_when_the_state_write_is_not_durable():
    """R4-04 PR A: an interrupted run says "State saved" only after the state write succeeded.

    The SIGINT handler flushes before the interrupt reaches this handler, and a failed directory
    fsync leaves the state dirty; the handler retries the save and, if that fails too, reports the
    on-disk state as indeterminate instead of claiming it was saved.
    """
    args = SimpleNamespace(argocd_resume_only=False, verbose=False, state_file="state.json")
    state = Mock()
    state.save_state.side_effect = OSError(5, "directory fsync failed")
    logger = Mock()
    hooks = CliOperationHooks(
        bind_runtime_hub_identities=Mock(side_effect=KeyboardInterrupt),
        run_argocd_resume_only=Mock(),
        execute_operation=Mock(),
        write_python_report=Mock(),
        gitops_reporter_factory=lambda: Mock(),
    )

    exit_code = run_operation_mode(
        args,
        state,
        Mock(),
        Mock(),
        logger,
        should_bind_state=True,
        should_record_state_errors=True,
        hooks=hooks,
        exit_success=0,
        exit_failure=1,
        exit_interrupt=130,
    )

    assert exit_code == 130
    state.save_state.assert_called_once_with()
    assert call("State saved to: %s", "state.json") not in logger.info.call_args_list
    logged = " ".join(str(c) for c in logger.error.call_args_list)
    assert "indeterminate" in logged and "state.json" in logged


def test_an_interrupt_reports_state_saved_after_a_successful_state_write():
    args = SimpleNamespace(argocd_resume_only=False, verbose=False, state_file="state.json")
    state = Mock()
    logger = Mock()
    hooks = CliOperationHooks(
        bind_runtime_hub_identities=Mock(side_effect=KeyboardInterrupt),
        run_argocd_resume_only=Mock(),
        execute_operation=Mock(),
        write_python_report=Mock(),
        gitops_reporter_factory=lambda: Mock(),
    )

    exit_code = run_operation_mode(
        args,
        state,
        Mock(),
        Mock(),
        logger,
        should_bind_state=True,
        should_record_state_errors=True,
        hooks=hooks,
        exit_success=0,
        exit_failure=1,
        exit_interrupt=130,
    )

    assert exit_code == 130
    state.save_state.assert_called_once_with()
    logger.info.assert_any_call("State saved to: %s", "state.json")


@pytest.mark.parametrize("retry_succeeds", [True, False], ids=["retry-succeeds", "retry-fails"])
def test_an_interrupted_state_write_is_saved_or_reported_indeterminate_never_assumed(tmp_path, retry_succeeds):
    """A SIGINT that lands inside a state write must not end in an unearned "State saved".

    Drives a real StateManager through the real interrupt handler: the directory fsync of the
    operation's write is interrupted, so the handler's retry decides the message.
    """
    import os
    import stat

    state = StateManager(str(tmp_path / "state.json"))
    state.flush_state()
    real_fsync = os.fsync
    calls = {"directory": 0}

    def directory_fsync(fd):
        if stat.S_ISDIR(os.fstat(fd).st_mode):
            calls["directory"] += 1
            if calls["directory"] == 1:
                raise KeyboardInterrupt
            if not retry_succeeds:
                raise OSError(5, "directory fsync failed")
        return real_fsync(fd)

    def operation(*_args):
        state.state["config"]["marker"] = "after"
        state._dirty = True
        state.save_state()

    args = SimpleNamespace(argocd_resume_only=False, verbose=False, state_file=str(tmp_path / "state.json"))
    logger = Mock()
    hooks = CliOperationHooks(
        bind_runtime_hub_identities=Mock(),
        run_argocd_resume_only=Mock(),
        execute_operation=operation,
        write_python_report=Mock(),
        gitops_reporter_factory=lambda: Mock(),
    )
    with patch.object(os, "fsync", directory_fsync):
        exit_code = run_operation_mode(
            args,
            state,
            Mock(),
            Mock(),
            logger,
            should_bind_state=False,
            should_record_state_errors=False,
            hooks=hooks,
            exit_success=0,
            exit_failure=1,
            exit_interrupt=130,
        )

    assert exit_code == 130
    # The interrupted write left the state pending, so the handler retried it.
    assert calls["directory"] == 2
    saved = call("State saved to: %s", args.state_file) in logger.info.call_args_list
    assert saved is retry_succeeds
    if not retry_succeeds:
        assert "indeterminate" in " ".join(str(c) for c in logger.error.call_args_list)


def test_api_error_from_a_real_kube_client_reaches_state_and_report_by_status_only(tmp_path, caplog):
    """#283: `add_error(str(exc))` and the verbose traceback carry no API body, header, data or reason."""
    import json
    import logging

    from lib.kube_client import KubeClient
    from tests.api_error_canary import assert_no_canary, canary_api_exception, real_kube_client_apis

    state_path = tmp_path / "state.json"
    report_dir = tmp_path / "reports"
    logger = logging.getLogger("acm_switchover")
    with real_kube_client_apis() as apis:
        client = KubeClient(context="primary", dry_run=False)
        apis["apps_api"].patch_namespaced_stateful_set_scale.side_effect = canary_api_exception(403)
        state = StateManager(str(state_path))
        args = SimpleNamespace(
            argocd_resume_only=False,
            verbose=True,
            state_file=str(state_path),
            report_dir=str(report_dir),
            validate_only=False,
            decommission=False,
            restore_only=False,
        )
        hooks = CliOperationHooks(
            bind_runtime_hub_identities=Mock(),
            run_argocd_resume_only=Mock(),
            execute_operation=lambda *_args: client.scale_statefulset("compactor", "observability", 0),
            write_python_report=write_python_report,
            gitops_reporter_factory=Mock,
        )

        with caplog.at_level(logging.DEBUG, logger="acm_switchover"):
            exit_code = run_operation_mode(
                args,
                state,
                client,
                None,
                logger,
                should_bind_state=False,
                should_record_state_errors=True,
                hooks=hooks,
                exit_success=0,
                exit_failure=1,
                exit_interrupt=130,
            )

    assert exit_code == 1
    state_text = state_path.read_text(encoding="utf-8")
    report_text = next(report_dir.iterdir()).read_text(encoding="utf-8")
    errors = json.loads(state_text)["errors"]
    assert [entry["error"] for entry in errors] == ["(403)\nReason: Forbidden\n"]
    assert json.loads(report_text)["errors"] == errors
    assert "Traceback" in caplog.text, "the verbose traceback route is exercised"
    assert_no_canary(state_text, report_text, caplog.text)


@pytest.mark.parametrize("should_record_state_errors", [False, True])
@pytest.mark.parametrize(
    "exc",
    [SwitchoverError("validate-only boom"), RuntimeError("unexpected validate-only boom")],
    ids=["switchover-error", "unexpected-error"],
)
def test_validate_only_exception_never_appends_failed_error_or_breaks_journal_resume(
    tmp_path, exc, should_record_state_errors
):
    """#445: exceptions during --validate-only must keep FAILED state resumable."""
    import json
    import logging

    from lib.workflow import FailedStateConfig, handle_failed_state

    state_path = tmp_path / "state.json"
    report_dir = tmp_path / "reports"
    state = StateManager(str(state_path))
    state.set_phase(Phase.POST_ACTIVATION)
    state._set_config("migration_backups", {"schema_version": 2, "restore_name": "acm-restore-1"})
    state.add_error("post activation failed", Phase.POST_ACTIVATION.value)
    state.set_phase(Phase.FAILED)
    before_bytes = state_path.read_bytes()

    args = SimpleNamespace(
        argocd_resume_only=False,
        verbose=False,
        dry_run=False,
        validate_only=True,
        decommission=False,
        restore_only=False,
        force=False,
        state_file=str(state_path),
        report_dir=str(report_dir),
    )

    def _failing_validate_only(_args, target_state, *_rest):
        with target_state.validate_only_guard():
            target_state.set_phase(Phase.PREFLIGHT)
            target_state.add_error("transient preflight error", Phase.PREFLIGHT.value)
            raise exc

    hooks = CliOperationHooks(
        bind_runtime_hub_identities=Mock(),
        run_argocd_resume_only=Mock(),
        execute_operation=_failing_validate_only,
        write_python_report=write_python_report,
        gitops_reporter_factory=Mock,
    )

    exit_code = run_operation_mode(
        args,
        state,
        Mock(),
        Mock(),
        logging.getLogger("test"),
        should_bind_state=True,
        should_record_state_errors=should_record_state_errors,
        hooks=hooks,
        exit_success=0,
        exit_failure=1,
        exit_interrupt=130,
    )

    assert exit_code == 1
    assert state_path.read_bytes() == before_bytes
    reloaded = StateManager(str(state_path))
    assert reloaded.get_current_phase() == Phase.FAILED
    assert reloaded.get_last_error_phase() == Phase.POST_ACTIVATION

    # Normal retry from the untouched FAILED state must still resume POST_ACTIVATION.
    args.validate_only = False
    handle_failed_state(
        args,
        reloaded,
        logging.getLogger("test"),
        FailedStateConfig(resumable_phases=(Phase.POST_ACTIVATION,), operation_noun="switchover"),
    )
    assert reloaded.get_current_phase() == Phase.POST_ACTIVATION

    report = json.loads((report_dir / "preflight-report.json").read_text(encoding="utf-8"))
    assert report["status"] == "fail"


def test_validate_only_interrupt_does_not_flush_or_report_saved_state(tmp_path):
    """#445: KeyboardInterrupt in --validate-only must not flush state or log 'State saved to'."""
    state = Mock()
    logger = Mock()
    args = SimpleNamespace(
        argocd_resume_only=False,
        dry_run=False,
        validate_only=True,
        decommission=False,
        restore_only=False,
        state_file=str(tmp_path / "state.json"),
        report_dir=None,
    )
    hooks = CliOperationHooks(
        bind_runtime_hub_identities=Mock(),
        run_argocd_resume_only=Mock(),
        execute_operation=Mock(side_effect=KeyboardInterrupt),
        write_python_report=Mock(),
        gitops_reporter_factory=Mock,
    )

    exit_code = run_operation_mode(
        args,
        state,
        Mock(),
        Mock(),
        logger,
        should_bind_state=False,
        should_record_state_errors=False,
        hooks=hooks,
        exit_success=0,
        exit_failure=1,
        exit_interrupt=130,
    )

    assert exit_code == 130
    state.save_state.assert_not_called()
    assert call("State saved to: %s", args.state_file) not in logger.info.call_args_list


@pytest.mark.parametrize(
    ("failure_stage", "exc_factory", "expected_exit"),
    [
        ("operation", lambda: RuntimeError("early preflight failure"), 1),
        ("operation", lambda: KeyboardInterrupt(), 130),
        ("bind", lambda: StateIdentityMismatch("identity mismatch during validate-only"), 1),
    ],
    ids=["runtime-error", "keyboard-interrupt", "identity-mismatch-before-guard"],
)
def test_validate_only_abort_emits_empty_report_results_without_historical_leakage(
    tmp_path, failure_stage, exc_factory, expected_exit
):
    """#445: --validate-only abort before recording fresh checks must emit results=[] and keep checkpoint intact."""
    import json

    state_path = tmp_path / "state.json"
    report_dir = tmp_path / "reports"
    state = StateManager(str(state_path))
    state.set_phase(Phase.POST_ACTIVATION)
    state.add_error("prior run error", Phase.POST_ACTIVATION.value)
    state.set_phase(Phase.FAILED)
    state._set_config("preflight_results", [{"check": "historical-only", "passed": True}])
    state._set_config("preflight_summary", {"passed": True, "critical_failures": 0, "total": 1})
    before_bytes = state_path.read_bytes()

    logger = Mock()
    args = SimpleNamespace(
        argocd_resume_only=False,
        verbose=False,
        dry_run=False,
        validate_only=True,
        decommission=False,
        restore_only=False,
        force=False,
        state_file=str(state_path),
        report_dir=str(report_dir),
    )

    def _failing_bind(*_args):
        raise exc_factory()

    def _failing_execute(_args, target_state, *_rest):
        with target_state.validate_only_guard():
            raise exc_factory()

    hooks = CliOperationHooks(
        bind_runtime_hub_identities=_failing_bind if failure_stage == "bind" else Mock(),
        run_argocd_resume_only=Mock(),
        execute_operation=_failing_execute,
        write_python_report=write_python_report,
        gitops_reporter_factory=Mock,
    )

    exit_code = run_operation_mode(
        args,
        state,
        Mock(),
        Mock(),
        logger,
        should_bind_state=True,
        should_record_state_errors=False,
        hooks=hooks,
        exit_success=0,
        exit_failure=1,
        exit_interrupt=130,
    )

    assert exit_code == expected_exit
    assert state_path.read_bytes() == before_bytes
    assert call("State saved to: %s", args.state_file) not in logger.info.call_args_list
    report = json.loads((report_dir / "preflight-report.json").read_text(encoding="utf-8"))
    assert report["status"] == "fail"
    assert report["results"] == []
