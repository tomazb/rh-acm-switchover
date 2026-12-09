from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from pathlib import PurePath
from typing import Any, Callable, Optional

from lib import path_safety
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
from lib.exceptions import DecommissionRefused, SwitchoverError
from lib.report_artifacts import SOURCE as PYTHON_REPORT_SOURCE
from lib.report_artifacts import build_operation_report, write_json_report_artifact
from lib.run_record import MigrationJournalResetRefused, RunSummary
from lib.utils import CANONICAL_PHASE_NAMES, Phase, StateIdentityMismatch, StateManager
from lib.workflow import completed_backup_assessment

# Fallback for state entries recorded before completion-time phases existed.
# Matched by prefix so e.g. verify_backup_schedule_enabled still resolves.
_PHASE_BY_STEP_PREFIX = {
    "preflight": "preflight",
    "pause_argocd": "primary_prep",
    "pause_backup": "primary_prep",
    "disable_auto_import": "primary_prep",
    "scale_down": "primary_prep",
    "verify_passive_sync": "activation",
    "activate_managed_clusters": "activation",
    "create_full_restore": "activation",
    "wait_restore_completion": "activation",
    "clear_destination_disable_auto_import": "activation",
    "apply_immediate_import": "activation",
    "verify_clusters_connected": "post_activation",
    "verify_klusterlet": "post_activation",
    "verify_auto_import_cleanup": "post_activation",
    "scale_up_observability": "post_activation",
    "restart_observatorium_api": "post_activation",
    "verify_observability_pods": "post_activation",
    "verify_metrics_collection": "post_activation",
    "enable_backup_schedule": "finalization",
    "verify_backup_schedule": "finalization",
    "fix_backup_collision": "finalization",
    "verify_new_backups": "finalization",
    "verify_backup_integrity": "finalization",
    "verify_mch_health": "finalization",
    "handle_old_hub": "finalization",
    "verify_old_hub_state": "finalization",
    "disable_observability_on_secondary": "finalization",
    "reset_auto_import_strategy": "finalization",
}

_REPORT_PHASE_VALUES = frozenset(CANONICAL_PHASE_NAMES.values())
_PHASE_VALUE_TO_REPORT_NAME = {phase.value: name for phase, name in CANONICAL_PHASE_NAMES.items()}


def fallback_phase_for_step(step_name: str) -> Optional[str]:
    """Resolve a step name to its report phase via the static prefix map."""
    return next(
        (value for prefix, value in _PHASE_BY_STEP_PREFIX.items() if step_name.startswith(prefix)),
        None,
    )


_REPORT_TYPE_BY_FILENAME = {
    REPORT_FILENAME_PREFLIGHT: REPORT_TYPE_PREFLIGHT,
    REPORT_FILENAME_DECOMMISSION: REPORT_TYPE_DECOMMISSION,
    REPORT_FILENAME_RESTORE_ONLY: REPORT_TYPE_RESTORE,
    REPORT_FILENAME_SWITCHOVER: REPORT_TYPE_SWITCHOVER,
}


def report_target(args: Any) -> tuple[str, str]:
    """Return report type and filename for the current Python CLI operation."""
    filename = path_safety.selected_report_filename(args)
    if filename is None:
        raise ValueError("Current CLI operation does not produce a report artifact.")
    return _REPORT_TYPE_BY_FILENAME[filename], filename


def _resolve_valid_state_path(value: object) -> Optional[str]:
    """Return a non-empty string path for str or PurePath values."""
    if isinstance(value, str):
        return value or None
    if isinstance(value, PurePath):
        resolved = os.fspath(value)
        return resolved or None
    return None


def phase_report_from_state(state_snapshot: dict) -> dict[str, dict[str, Any]]:
    """Build a compact phase map from durable state.

    Takes the raw snapshot rather than a RunSummary because the failed-phase
    branch below still needs the unfiltered errors list; the completed-step
    walk reads the typed view.
    """
    phases: dict[str, dict[str, Any]] = {}

    if not isinstance(state_snapshot, dict):
        return phases

    summary = RunSummary.from_snapshot(state_snapshot)

    # RunSummary.from_snapshot drops non-dict step entries exactly like the
    # per-entry isinstance skip this loop used to do
    # (tests/test_cli_outcomes.py::test_phase_report_from_state_ignores_malformed_snapshot_entries).
    for step in summary.completed_steps:
        phase = step.phase if step.phase in _REPORT_PHASE_VALUES else fallback_phase_for_step(step.name)
        if not phase:
            continue
        phases.setdefault(phase, {"phase": phase, "status": "pass", "steps": []})["steps"].append(step.name)

    if summary.current_phase == Phase.FAILED.value:
        # Raw errors list on purpose: summary.errors omits non-dict entries, so
        # its last element can differ from the snapshot's last element when a
        # malformed entry trails the list. Keep the historical "last recorded
        # entry, dict or not" semantics.
        errors = state_snapshot.get("errors", [])
        if not isinstance(errors, list):
            errors = []

        last_error = errors[-1] if errors else None
        failed_phase_value = last_error.get("phase") if isinstance(last_error, dict) else None
        failed_phase = _PHASE_VALUE_TO_REPORT_NAME.get(failed_phase_value)
        if failed_phase:
            phases.setdefault(failed_phase, {"phase": failed_phase, "steps": []})["status"] = "fail"

    return phases


def write_python_report(
    args: Any,
    state: Optional[StateManager],
    status: str,
    logger: logging.Logger,
    *,
    refusal_message: Optional[str] = None,
    redact_identity_inputs: bool = False,
) -> None:
    """Write a Python CLI report artifact when --report-dir is set."""
    report_dir = getattr(args, "report_dir", None)
    if not report_dir or state is None:
        return

    try:
        if path_safety.selected_report_filename(args) is None:
            return
        report_type, filename = report_target(args)
        destination = os.path.join(report_dir, filename)
        protected_path = _resolve_valid_state_path(getattr(state, "state_file", None)) or _resolve_valid_state_path(
            getattr(args, "state_file", None)
        )
        if protected_path is None:
            raise ValueError("Cannot safely write report artifact without a valid state file path to protect.")
        if path_safety.report_destination_conflicts_with_state_file(destination, protected_path):
            raise ValueError(path_safety.REPORT_STATE_CONFLICT_MESSAGE)
        state_snapshot = state.capture_state_snapshot()
        report = build_operation_report(
            report_type=report_type,
            status=status,
            source=PYTHON_REPORT_SOURCE,
            args=args,
            state_snapshot=state_snapshot,
            phases=phase_report_from_state(state_snapshot),
            refusal_message=refusal_message,
            redact_identity_inputs=redact_identity_inputs,
        )
        written_path = write_json_report_artifact(report, destination, protected_path=protected_path)
        logger.info("Wrote report artifact: %s", written_path)
    except Exception as exc:
        logger.error("Failed to write report artifact: %s", exc)


@dataclass(frozen=True)
class CliOperationHooks:
    bind_runtime_hub_identities: Callable[..., None]
    run_argocd_resume_only: Callable[..., bool]
    execute_operation: Callable[..., bool]
    write_python_report: Callable[..., None]
    gitops_reporter_factory: Callable[[], Any]


def run_setup_mode(
    args: Any,
    logger: logging.Logger,
    *,
    run_setup: Callable[[Any, logging.Logger], bool],
    exit_success: int,
    exit_failure: int,
    exit_interrupt: int,
) -> int:
    """Run setup mode and return the final process exit code."""
    try:
        success = run_setup(args, logger)
    except KeyboardInterrupt:
        logger.warning("\n\nSetup interrupted by user")
        return exit_interrupt
    except Exception as exc:
        logger.error("\n✗ Setup failed: %s", exc, exc_info=getattr(args, "verbose", False))
        return exit_failure

    if success:
        logger.info("\n✓ Setup completed successfully!")
        return exit_success

    logger.error("\n✗ Setup failed!")
    return exit_failure


def _report_interrupted_state(args: Any, state: StateManager, logger: logging.Logger) -> None:
    """Say "State saved" only after the pending state is durably written (R4-04 PR A).

    The SIGINT handler already flushed; this is a no-op unless that write failed or was
    interrupted, and it retries the pending state once.
    """
    state_file = getattr(args, "state_file", None)
    try:
        state.save_state()
    except Exception as exc:
        logger.error(
            "State file %s could not be durably saved (%s); its on-disk content is indeterminate. "
            "Re-run the same command to resume; resume re-validates the state file.",
            state_file,
            exc,
        )
    else:
        logger.info("State saved to: %s", state_file)
        logger.info("Re-run the same command to resume from last successful step")


@dataclass(frozen=True)
class OperationOutcome:
    """The exit code from the prepared CLI operation."""

    exit_code: int


def run_operation_mode(*args: Any, **kwargs: Any) -> int:
    """Run the prepared non-setup operation path and return the final exit code."""
    return run_operation_outcome(*args, **kwargs).exit_code


def run_operation_outcome(
    args: Any,
    state: StateManager,
    primary: Any,
    secondary: Any,
    logger: logging.Logger,
    *,
    should_bind_state: bool,
    should_record_state_errors: bool,
    hooks: CliOperationHooks,
    exit_success: int,
    exit_failure: int,
    exit_interrupt: int,
) -> OperationOutcome:
    """Run the prepared non-setup operation path and return its outcome."""
    exit_code = exit_failure
    completed_assessment = completed_backup_assessment(args, state)
    refusal_report_message: Optional[str] = None
    redact_refusal_identity = False
    try:
        if getattr(args, "validate_only", False) and isinstance(state, StateManager):
            state.clear_ephemeral_preflight_results()
        if should_bind_state:
            hooks.bind_runtime_hub_identities(args, state, primary, secondary)
        if getattr(args, "argocd_resume_only", False):
            success = hooks.run_argocd_resume_only(args, state, primary, secondary, logger)
        else:
            success = hooks.execute_operation(args, state, primary, secondary, logger)
    except KeyboardInterrupt:
        logger.warning("\n\nOperation interrupted by user")
        if (
            not completed_assessment
            and not getattr(args, "dry_run", False)
            and not getattr(args, "validate_only", False)
        ):
            _report_interrupted_state(args, state, logger)
        exit_code = exit_interrupt
    except MigrationJournalResetRefused as exc:
        # A --force reset would discard the migration journal. Nothing was changed, and
        # this is a refusal, not a run error: never record it into the state file.
        logger.error("\n✗ %s", exc)
        exit_code = exit_failure
    except StateIdentityMismatch as exc:
        # The binding guard refused this state file; never write into it.
        # The finally block still emits a report from a read-only snapshot,
        # which is deliberate: it aids diagnosis without mutating the file.
        logger.error("\n✗ %s", exc)
        if getattr(exc, "sanitize_refusal_report", False):
            refusal_report_message = str(exc)
            redact_refusal_identity = True
        exit_code = exit_failure
    except DecommissionRefused as exc:
        # #629: the refusal reaches the decommission report, which names the hub. It is
        # never recorded into the state file: standalone decommission records no errors.
        logger.error("\n✗ %s", exc)
        refusal_report_message = str(exc)
        exit_code = exit_failure
    except SwitchoverError as exc:
        logger.error("\n✗ %s", exc)
        if should_record_state_errors and not completed_assessment and not getattr(args, "validate_only", False):
            state.add_error(str(exc))
        exit_code = exit_failure
    except Exception as exc:
        logger.error("\n✗ Unexpected error: %s", exc, exc_info=getattr(args, "verbose", False))
        if should_record_state_errors and not completed_assessment and not getattr(args, "validate_only", False):
            state.add_error(str(exc))
        exit_code = exit_failure
    else:
        if success:
            if getattr(args, "argocd_resume_only", False):
                logger.info("\n✓ Argo CD resume completed successfully!")
            else:
                logger.info("\n✓ Operation completed successfully!")
            exit_code = exit_success
        else:
            if getattr(args, "argocd_resume_only", False):
                logger.error("\n✗ Argo CD resume failed or had nothing to restore.")
            else:
                logger.error("\n✗ Operation failed!")
            exit_code = exit_failure
    finally:
        report_status = "pass" if exit_code == exit_success else "fail"
        if refusal_report_message is None:
            hooks.write_python_report(args, state, report_status, logger)
        else:
            hooks.write_python_report(
                args,
                state,
                report_status,
                logger,
                refusal_message=refusal_report_message,
                redact_identity_inputs=redact_refusal_identity,
            )
        hooks.gitops_reporter_factory().print_report()

    return OperationOutcome(exit_code)
