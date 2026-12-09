"""#635: ``--skip-observability-checks`` on a resumed run (owner decision, 2026-12-08).

Preflight folds the flag into the recorded hub facts and a resume past preflight does not
re-run it, so each later phase applies the flag itself:

* added on a resume, it is honoured from the resumed phase on, and each affected phase says so;
* the integrated decommission keeps the Observability decision recorded at the start of the run;
* dropped on a resume of a run that started with it while Observability was detected, the resume
  is refused before the first phase runs, because preflight never validated the Observability
  permissions for that run.
"""

import json
import logging
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

from acm_switchover import _run_phase_finalization, _run_phase_post_activation, _run_phase_primary_prep
from lib.constants import MANAGED_CLUSTER_EXPECTATION_DERIVED_FROM_PREFLIGHT
from lib.run_record import HubFacts, RunRecord
from lib.utils import Phase, StateManager
from lib.workflow import run_phase_flow

ADDED = "--skip-observability-checks was added on this resume"
REFUSED = "Resume refused: this run started with --skip-observability-checks"
LOGGER = "test.observability_skip_on_resume"


def _state(tmp_path, *, primary=(True, True), secondary=(True, True)):
    """A run whose preflight recorded (detected, effective) Observability per hub."""
    state = StateManager(str(tmp_path / "state.json"))
    record = RunRecord(state)
    record.record_hub_facts(
        HubFacts(
            primary_version="2.14.0",
            primary_observability_detected=primary[0],
            primary_has_observability=primary[1],
            secondary_version="2.14.0",
            secondary_observability_detected=secondary[0],
            secondary_has_observability=secondary[1],
            has_observability=primary[1] or secondary[1],
        )
    )
    record.record_managed_cluster_expectation(
        names=["cluster-a"], count=1, mode=MANAGED_CLUSTER_EXPECTATION_DERIVED_FROM_PREFLIGHT
    )
    return state


def _args(*, flag, old_hub_action="secondary", dry_run=False):
    return SimpleNamespace(
        skip_observability_checks=flag,
        old_hub_action=old_hub_action,
        restore_only=False,
        dry_run=dry_run,
        argocd_manage=False,
        manage_auto_import_strategy=False,
        min_managed_clusters=None,
    )


def _messages(caplog, text):
    return [record.getMessage() for record in caplog.records if text in record.getMessage()]


def _primary_prep(args, state):
    with patch("acm_switchover.PrimaryPreparation") as phase_class:
        phase_class.return_value.prepare.return_value = True
        assert _run_phase_primary_prep(args, state, Mock(), Mock(), logging.getLogger(LOGGER)) is True
    return phase_class.call_args.args[3]


def _post_activation(args, state):
    with patch("acm_switchover.PostActivationVerification") as phase_class:
        phase_class.return_value.verify.return_value = True
        assert _run_phase_post_activation(args, state, None, Mock(), logging.getLogger(LOGGER)) is True
    return phase_class.call_args.args[2]


def _finalization(args, state):
    with patch("acm_switchover.Finalization") as phase_class:
        phase_class.return_value.finalize.return_value = True
        assert _run_phase_finalization(args, state, Mock(), Mock(), logging.getLogger(LOGGER)) is True
    return phase_class.call_args.kwargs["primary_has_observability"]


# --- adding the flag on a resume ------------------------------------------------------------


@pytest.mark.parametrize(
    ("run_phase", "says"),
    [
        (_primary_prep, "primary preparation skips the Thanos compactor scale-down"),
        (_post_activation, "post-activation verification skips the Observability checks"),
        (_finalization, "finalization skips the old hub's MultiClusterObservability deletion"),
    ],
    ids=["primary-prep", "post-activation", "finalization"],
)
def test_a_flag_added_on_a_resume_skips_the_phase_observability_work_and_says_so_once(
    tmp_path, caplog, run_phase, says
):
    state = _state(tmp_path)
    caplog.set_level(logging.INFO, logger=LOGGER)

    assert run_phase(_args(flag=True), state) is False

    (message,) = _messages(caplog, ADDED)
    assert says in message
    # The recorded decision is applied per phase, never rewritten.
    assert RunRecord(state).hub_facts().primary_has_observability is True
    assert RunRecord(state).hub_facts().secondary_has_observability is True


@pytest.mark.parametrize("run_phase", [_primary_prep, _post_activation, _finalization], ids=["prep", "post", "final"])
@pytest.mark.parametrize(
    ("facts", "flag", "expected"),
    [
        ((True, True), False, True),  # started and resumed without the flag
        ((True, False), True, False),  # started and resumed with the flag
        ((False, False), True, False),  # nothing detected; the flag changes nothing
        ((False, False), False, False),
    ],
    ids=["unchanged-without", "unchanged-with", "undetected-with", "undetected-without"],
)
def test_an_unchanged_flag_keeps_the_recorded_decision_and_says_nothing(
    tmp_path, caplog, run_phase, facts, flag, expected
):
    state = _state(tmp_path, primary=facts, secondary=facts)
    caplog.set_level(logging.INFO, logger=LOGGER)

    assert run_phase(_args(flag=flag), state) is expected
    assert _messages(caplog, ADDED) == []


def test_the_integrated_decommission_keeps_the_observability_decision_recorded_at_the_start(tmp_path, caplog):
    """The added flag does not change what the integrated decommission tears down on the old hub."""
    state = _state(tmp_path)
    caplog.set_level(logging.INFO, logger=LOGGER)

    assert _finalization(_args(flag=True, old_hub_action="decommission"), state) is True

    (message,) = _messages(caplog, ADDED)
    assert "the integrated decommission keeps the Observability decision recorded at the start of the run" in message
    assert "still tears down MultiClusterObservability on the old hub" in message


def test_the_integrated_decommission_without_recorded_observability_says_nothing(tmp_path, caplog):
    state = _state(tmp_path, primary=(False, False))
    caplog.set_level(logging.INFO, logger=LOGGER)

    assert _finalization(_args(flag=True, old_hub_action="decommission"), state) is False
    assert _messages(caplog, ADDED) == []


def test_restore_only_finalization_has_no_old_hub_and_says_nothing(tmp_path, caplog):
    state = _state(tmp_path, primary=(False, False))
    args = _args(flag=True, old_hub_action="none")
    args.restore_only = True
    caplog.set_level(logging.INFO, logger=LOGGER)

    assert _finalization(args, state) is False
    assert _messages(caplog, ADDED) == []


# --- dropping the flag on a resume ----------------------------------------------------------


def _resume(state, phase, *, flag, dry_run=False):
    # Only move the phase when needed: set_phase rewrites the file (and its timestamp), and the
    # dry-run test compares the bytes from before the resume with the bytes after it.
    if state.get_current_phase() != phase:
        state.set_phase(phase)
    handler = Mock(return_value=True)
    failed = []

    def fail_phase(_state, message, _logger):
        failed.append(message)
        return False

    result = run_phase_flow(
        SimpleNamespace(dry_run=dry_run, skip_observability_checks=flag),
        state,
        None,
        Mock(),
        logging.getLogger(LOGGER),
        ((handler, (phase,), phase),),
        "switchover",
        fail_phase,
        Mock(),
        Mock(),
        backup_continuity_guard=lambda *a, **k: True,
    )
    return result, handler, failed


RESUMED_PHASES = [Phase.PRIMARY_PREP, Phase.ACTIVATION, Phase.POST_ACTIVATION, Phase.FINALIZATION]


@pytest.mark.parametrize("phase", RESUMED_PHASES, ids=lambda phase: phase.value)
@pytest.mark.parametrize(
    ("primary", "secondary", "hubs"),
    [
        ((True, False), (True, False), "primary and secondary hubs"),
        ((True, False), (False, False), "primary hub"),
        ((False, False), (True, False), "secondary hub"),
    ],
    ids=["both", "primary", "secondary"],
)
def test_dropping_the_flag_on_a_resume_is_refused_before_the_first_phase(tmp_path, phase, primary, secondary, hubs):
    state = _state(tmp_path, primary=primary, secondary=secondary)

    result, handler, failed = _resume(state, phase, flag=False)

    assert result is False
    handler.assert_not_called()
    (message,) = failed
    assert message.startswith(REFUSED)
    assert f"Observability was detected on the {hubs}" in message
    assert "preflight did not validate the Observability permissions" in message
    assert "Resume with --skip-observability-checks to keep the recorded decision" in message
    # Past activation a reset would discard the migration transaction: the reset is offered as
    # the pre-activation alternative only, with what it discards.
    assert (
        "A new run (--reset-state) makes preflight validate Observability, but it discards this run's state, "
        "including a recorded migration journal, so use it only before activation." in message
    )
    assert f"State file: {state.state_file}." in message
    # The recorded decision is kept for the resume that follows the guidance.
    assert RunRecord(state).hub_facts().primary_has_observability is False


def test_a_dry_run_refusal_writes_nothing(tmp_path, caplog):
    state = _state(tmp_path, primary=(True, False), secondary=(True, False))
    state.set_phase(Phase.POST_ACTIVATION)
    before = (tmp_path / "state.json").read_bytes()
    caplog.set_level(logging.INFO, logger=LOGGER)

    result, handler, failed = _resume(
        StateManager(str(tmp_path / "state.json")), Phase.POST_ACTIVATION, flag=False, dry_run=True
    )

    assert result is False
    handler.assert_not_called()
    assert failed == []
    assert len(_messages(caplog, REFUSED)) == 1
    assert (tmp_path / "state.json").read_bytes() == before


def test_following_the_refusal_guidance_resumes(tmp_path):
    state = _state(tmp_path, primary=(True, False), secondary=(True, False))

    result, handler, failed = _resume(state, Phase.POST_ACTIVATION, flag=True)

    assert result is True and failed == []
    handler.assert_called_once()


@pytest.mark.parametrize(
    ("primary", "secondary", "phase"),
    [
        ((True, True), (True, True), Phase.POST_ACTIVATION),  # started without the flag
        ((False, False), (False, False), Phase.POST_ACTIVATION),  # nothing detected
        ((True, False), (True, False), Phase.PREFLIGHT),  # preflight re-runs and decides afresh
    ],
    ids=["started-without", "undetected", "resumed-at-preflight"],
)
def test_a_resume_without_a_dropped_flag_is_not_refused(tmp_path, primary, secondary, phase):
    state = _state(tmp_path, primary=primary, secondary=secondary)

    result, handler, failed = _resume(state, phase, flag=False)

    assert result is True and failed == []
    handler.assert_called_once()


def test_a_state_without_raw_detection_is_not_refused(tmp_path):
    """Nothing proves the flag was set at the start, so the recorded decision applies as is."""
    state_file = tmp_path / "state.json"
    _state(tmp_path, primary=(True, False), secondary=(True, False))
    raw = json.loads(state_file.read_text(encoding="utf-8"))
    for key in ("primary_observability_detected", "secondary_observability_detected"):
        del raw["config"][key]
    state_file.write_text(json.dumps(raw), encoding="utf-8")

    result, handler, failed = _resume(StateManager(str(state_file)), Phase.POST_ACTIVATION, flag=False)

    assert result is True and failed == []
    handler.assert_called_once()
