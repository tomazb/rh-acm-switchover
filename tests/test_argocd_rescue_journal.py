"""Phase-failure Argo CD rescue under a migration journal (PR C decisions amendment section 2.2).

With a journal present (valid or invalid) the rescue never rewinds to a pre-freeze phase:
it durably records a re-pause marker through RunRecord before any resume mutation, keeps
the retry positioned at the failed phase, and a retry re-pauses before any phase work.
"""

import copy
import json
import logging
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest

import acm_switchover
import lib.utils as utils_module
from lib import argocd as argocd_lib
from lib.argocd_register import ArgocdPauseRegister, PauseSummary
from lib.constants import STEP_PAUSE_ARGOCD_APPS
from lib.run_record import RunRecord
from lib.strict_read import StrictReadOutcome
from lib.utils import Phase, StateManager
from lib.workflow import FailedStateConfig, handle_failed_state

VECTORS = Path(__file__).parent / "fixtures" / "r4_04_migration_evidence_vectors.json"
JOURNAL = next(
    case["input"]["previous"]
    for case in json.loads(VECTORS.read_text(encoding="utf-8"))["cases"]
    if case["id"] == "transition-pre-to-completed"
)
PAUSED = [
    {
        "hub": "primary",
        "namespace": "argocd",
        "name": "app1",
        "original_sync_policy": {"automated": {}},
        "pause_applied": True,
    },
    {
        "hub": "secondary",
        "namespace": "argocd",
        "name": "app2",
        "original_sync_policy": {"automated": {}},
        "pause_applied": True,
    },
]
LOGGER = logging.getLogger("test")


def _clients():
    primary = Mock(name="primary-client", context="hub-a", dry_run=False)
    primary.get_cluster_identity.return_value = {"context": "hub-a", "cluster_uid": "uid-primary"}
    secondary = Mock(name="secondary-client", context="hub-b", dry_run=False)
    secondary.get_cluster_identity.return_value = {"context": "hub-b", "cluster_uid": "uid-secondary"}
    return primary, secondary


def _failed_state(tmp_path, *, phase=Phase.ACTIVATION, journal=JOURNAL, restore_only=False):
    """A real state file that failed in `phase`, with Argo CD paused and a journal slot present."""
    path = tmp_path / "state.json"
    state = StateManager(str(path))
    state.ensure_contexts(None if restore_only else "hub-a", "hub-b")
    identities = {"secondary": {"context": "hub-b", "cluster_uid": "uid-secondary"}}
    if not restore_only:
        identities["primary"] = {"context": "hub-a", "cluster_uid": "uid-primary"}
    state.ensure_hub_identities(identities)
    if journal is not None:
        state.state["config"]["migration_backups"] = copy.deepcopy(journal)
    state._set_config("argocd_run_id", "run-1")
    state._set_config("argocd_paused_apps", PAUSED if not restore_only else PAUSED[1:])
    state.mark_step_completed(STEP_PAUSE_ARGOCD_APPS)
    state.set_phase(phase)
    state.add_error(f"{phase.value} failed", phase.value)
    state.set_phase(Phase.FAILED)
    return path, state


def _args(**overrides):
    values = {"argocd_resume_on_failure": True, "restore_only": False, "force": False, "dry_run": False}
    values.update(overrides)
    return SimpleNamespace(**values)


def _on_disk(path):
    return json.loads(path.read_text())


def _marker(path):
    return _on_disk(path)["config"].get("argocd_repause_required")


RESUMED = argocd_lib.ResumeSummary(restored=2, already_resumed=0, failed=0)
# Restore completion recorded, post-activation completion not.
NO_POST_ACTIVATION = next(
    case["input"]["candidate"]
    for case in json.loads(VECTORS.read_text(encoding="utf-8"))["cases"]
    if case["id"] == "journal-completed-full-restore-2.17"
)


class TestRescueUnderJournal:
    @pytest.mark.parametrize("phase", [Phase.ACTIVATION, Phase.POST_ACTIVATION, Phase.FINALIZATION])
    def test_marker_is_durable_before_resume_and_the_failed_phase_is_kept(self, tmp_path, phase):
        path, state = _failed_state(tmp_path, phase=phase)
        seen = {}

        def resume(_self, _primary, _secondary):
            seen["marker"] = _marker(path)
            return RESUMED

        with patch.object(ArgocdPauseRegister, "resume", autospec=True, side_effect=resume):
            acm_switchover._attempt_argocd_resume_on_failure(_args(), state, *_clients(), LOGGER)

        assert seen["marker"]["failed_phase"] == phase.value
        stored = _on_disk(path)
        assert stored["config"]["argocd_repause_required"]["failed_phase"] == phase.value
        assert stored["config"]["migration_backups"] == JOURNAL
        assert stored["current_phase"] == Phase.FAILED.value
        assert stored["errors"][-1]["phase"] == phase.value
        assert STEP_PAUSE_ARGOCD_APPS in [step["name"] for step in stored["completed_steps"]]

    def test_an_invalid_journal_is_still_a_journal(self, tmp_path):
        path, state = _failed_state(tmp_path, journal={"schema_version": 99})
        with patch.object(ArgocdPauseRegister, "resume", return_value=RESUMED):
            acm_switchover._attempt_argocd_resume_on_failure(_args(), state, *_clients(), LOGGER)
        stored = _on_disk(path)
        assert stored["config"]["argocd_repause_required"]["failed_phase"] == Phase.ACTIVATION.value
        assert stored["errors"][-1]["phase"] == Phase.ACTIVATION.value

    def test_restore_only_keeps_the_failed_phase_instead_of_preflight(self, tmp_path):
        path, state = _failed_state(tmp_path, phase=Phase.POST_ACTIVATION, restore_only=True)
        _, secondary = _clients()
        with patch.object(ArgocdPauseRegister, "resume", return_value=RESUMED):
            acm_switchover._attempt_argocd_resume_on_failure(_args(restore_only=True), state, None, secondary, LOGGER)
        stored = _on_disk(path)
        assert stored["config"]["argocd_repause_required"]["failed_phase"] == Phase.POST_ACTIVATION.value
        assert stored["errors"][-1]["phase"] == Phase.POST_ACTIVATION.value
        assert STEP_PAUSE_ARGOCD_APPS in [step["name"] for step in stored["completed_steps"]]

    def test_a_marker_write_failure_issues_no_resume(self, tmp_path, caplog):
        path, state = _failed_state(tmp_path)
        with patch.object(RunRecord, "record_argocd_repause_required", side_effect=OSError("EIO")), patch.object(
            ArgocdPauseRegister, "resume"
        ) as resume:
            acm_switchover._attempt_argocd_resume_on_failure(_args(), state, *_clients(), LOGGER)
        resume.assert_not_called()
        stored = _on_disk(path)
        assert stored["errors"][-1]["phase"] == Phase.ACTIVATION.value
        assert "re-pause marker" in stored["errors"][-1]["error"]
        assert any(record.levelno == logging.ERROR and "re-pause marker" in record.message for record in caplog.records)

    @pytest.mark.parametrize(
        "outcome",
        [
            pytest.param(argocd_lib.ResumeSummary(restored=1, failed=1, remaining_in_register=1), id="partial"),
            pytest.param(RuntimeError("apiserver down"), id="raised"),
        ],
    )
    def test_a_failed_resume_keeps_the_marker_and_is_visible(self, tmp_path, caplog, outcome):
        path, state = _failed_state(tmp_path)
        kwargs = {"side_effect": outcome} if isinstance(outcome, Exception) else {"return_value": outcome}
        with patch.object(ArgocdPauseRegister, "resume", **kwargs):
            acm_switchover._attempt_argocd_resume_on_failure(_args(), state, *_clients(), LOGGER)
        stored = _on_disk(path)
        assert stored["config"]["argocd_repause_required"]["failed_phase"] == Phase.ACTIVATION.value
        assert stored["errors"][-1]["phase"] == Phase.ACTIVATION.value
        assert "resume-on-failure" in stored["errors"][-1]["error"]
        assert any(record.levelno == logging.ERROR for record in caplog.records)

    def test_an_interrupted_resume_leaves_the_marker(self, tmp_path):
        path, state = _failed_state(tmp_path)
        with patch.object(ArgocdPauseRegister, "resume", side_effect=KeyboardInterrupt):
            with pytest.raises(KeyboardInterrupt):
                acm_switchover._attempt_argocd_resume_on_failure(_args(), state, *_clients(), LOGGER)
        assert _marker(path)["failed_phase"] == Phase.ACTIVATION.value

    def test_dry_run_records_nothing(self, tmp_path, caplog):
        caplog.set_level(logging.INFO)
        path, state = _failed_state(tmp_path)
        before = path.read_bytes()
        with patch.object(ArgocdPauseRegister, "resume") as resume:
            acm_switchover._attempt_argocd_resume_on_failure(_args(dry_run=True), state, *_clients(), LOGGER)
        resume.assert_not_called()
        assert path.read_bytes() == before
        assert any("[DRY-RUN]" in record.message for record in caplog.records)

    def test_journal_free_rescue_still_rewinds(self, tmp_path):
        path, state = _failed_state(tmp_path, journal=None)
        with patch.object(ArgocdPauseRegister, "resume", return_value=RESUMED):
            acm_switchover._attempt_argocd_resume_on_failure(_args(), state, *_clients(), LOGGER)
        stored = _on_disk(path)
        assert "argocd_repause_required" not in stored["config"]
        assert stored["errors"][-1]["phase"] == Phase.PRIMARY_PREP.value
        assert STEP_PAUSE_ARGOCD_APPS not in [step["name"] for step in stored["completed_steps"]]


def _retry(
    tmp_path,
    *,
    restore_only=False,
    dry_run=False,
    pause=None,
    clear_error=None,
    phase=Phase.ACTIVATION,
    journal=JOURNAL,
    rescued=False,
    on_pause=None,
    real_phases=(),
    secondary_version=None,
    retry_resume=None,
    resume_on_failure=True,
):
    """Rescue a failed `phase`, then retry the same flow with every phase handler mocked.

    With rescued=True the state file from an earlier call is retried again without a new rescue.
    Handlers named in real_phases run for real; secondary_version is the destination
    MultiClusterHub's currentVersion they read. retry_resume stubs the retry's own
    resume-on-failure, which runs when a real phase fails and resume_on_failure is on.
    """
    primary, secondary = _clients()
    if secondary_version is not None:
        secondary.list_custom_resources_strict.return_value = StrictReadOutcome.from_items(
            [{"metadata": {"name": "multiclusterhub"}, "status": {"currentVersion": secondary_version}}]
        )
    path = tmp_path / "state.json"
    if not rescued:
        path, state = _failed_state(tmp_path, phase=phase, journal=journal, restore_only=restore_only)
        with patch.object(ArgocdPauseRegister, "resume", return_value=RESUMED):
            acm_switchover._attempt_argocd_resume_on_failure(
                _args(restore_only=restore_only), state, None if restore_only else primary, secondary, LOGGER
            )
    order = []
    handlers = {}
    phases = {
        "preflight": Phase.PREFLIGHT,
        "primary_prep": Phase.PRIMARY_PREP,
        "activation": Phase.ACTIVATION,
        "post_activation": Phase.POST_ACTIVATION,
        "finalization": Phase.FINALIZATION,
        "restore_only_argocd": Phase.PREFLIGHT,
    }
    for name, phase in phases.items():

        def run(_args, run_state, *_rest, _name=name, _phase=phase):
            order.append(_name)
            run_state.set_phase(_phase)
            return True

        handlers[name] = Mock(name=name, side_effect=run)

    def pause_hubs(_self, hubs):
        order.append(("pause", [role for _, role in hubs]))
        if on_pause is not None:
            on_pause()
        return pause if pause is not None else PauseSummary(newly_paused=len(hubs), run_id="run-2")

    args = SimpleNamespace(
        argocd_resume_on_failure=resume_on_failure,
        argocd_manage=True,
        restore_only=restore_only,
        force=False,
        dry_run=dry_run,
        validate_only=False,
        state_file=str(path),
        method="passive",
        old_hub_action="secondary",
    )
    targets = {
        "preflight": "acm_switchover._run_phase_preflight",
        "primary_prep": "acm_switchover._run_phase_primary_prep",
        "activation": "acm_switchover._run_phase_activation",
        "post_activation": "acm_switchover._run_phase_post_activation",
        "finalization": "acm_switchover._run_phase_finalization",
        "restore_only_argocd": "acm_switchover._run_restore_only_argocd_pause",
    }
    patches = [patch.object(ArgocdPauseRegister, "pause_hubs", autospec=True, side_effect=pause_hubs)]
    patches += [patch(target, handlers[name]) for name, target in targets.items() if name not in real_phases]
    if retry_resume is not None:
        patches.append(patch.object(ArgocdPauseRegister, "resume", return_value=retry_resume))
    if clear_error is not None:
        patches.append(patch.object(RunRecord, "clear_argocd_repause_required", side_effect=clear_error))
    for item in patches:
        item.start()
    try:
        state = StateManager(str(path))
        if restore_only:
            result = acm_switchover._run_restore_only_impl(args, state, secondary, LOGGER)
        else:
            result = acm_switchover._run_switchover_impl(args, state, primary, secondary, LOGGER)
    finally:
        for item in reversed(patches):
            item.stop()
    return path, state, result, order, (primary, secondary)


class TestRetryRepausesBeforePhaseWork:
    def test_switchover_retry_repauses_both_hubs_first_and_clears_the_marker(self, tmp_path):
        path, state, result, order, _ = _retry(tmp_path)
        assert result is True
        assert order[0] == ("pause", ["primary", "secondary"])
        assert order[1:] == ["activation", "post_activation", "finalization"]
        stored = _on_disk(path)
        assert stored["config"].get("argocd_repause_required") is None
        assert stored["config"]["migration_backups"] == JOURNAL

    def test_restore_only_retry_repauses_the_secondary_hub_only(self, tmp_path):
        path, state, result, order, _ = _retry(tmp_path, restore_only=True)
        assert result is True
        assert order[0] == ("pause", ["secondary"])
        assert "restore_only_argocd" not in order and "preflight" not in order
        assert _on_disk(path)["config"].get("argocd_repause_required") is None

    @pytest.mark.parametrize(
        "pause",
        [
            pytest.param(PauseSummary(failed=1, run_id="run-2"), id="failed"),
            pytest.param(PauseSummary(blocked=1, run_id="run-2"), id="blocked"),
        ],
    )
    def test_a_failed_repause_blocks_the_retry_visibly(self, tmp_path, pause):
        path, state, result, order, _ = _retry(tmp_path, pause=pause)
        assert result is False
        assert order == [("pause", ["primary", "secondary"])]
        stored = _on_disk(path)
        assert stored["config"]["argocd_repause_required"]["failed_phase"] == Phase.ACTIVATION.value
        assert stored["current_phase"] == Phase.FAILED.value
        assert stored["errors"][-1]["phase"] == Phase.ACTIVATION.value
        assert "re-pause" in stored["errors"][-1]["error"]

    def test_a_failed_marker_clearing_blocks_and_keeps_the_marker(self, tmp_path):
        path, state, result, order, _ = _retry(tmp_path, clear_error=OSError("EIO"))
        assert result is False
        assert order == [("pause", ["primary", "secondary"])]
        stored = _on_disk(path)
        assert stored["config"]["argocd_repause_required"]["failed_phase"] == Phase.ACTIVATION.value
        assert stored["errors"][-1]["phase"] == Phase.ACTIVATION.value

    def test_a_clear_replaced_on_disk_without_directory_durability_restores_the_marker(self, tmp_path):
        """A-28/D-42: the cleared file is visible, its directory fsync fails; nothing is silently discharged."""
        original_clear = RunRecord.clear_argocd_repause_required
        original_fsync = utils_module._fsync_directory
        fault = {"armed": False, "seen": None}

        def clear(run_record):
            fault["armed"] = True
            original_clear(run_record)

        def fsync_directory(path):
            if fault["armed"]:
                fault["armed"] = False
                # The replacement already landed: the marker is gone from the visible file.
                fault["seen"] = _marker(tmp_path / "state.json")
                raise OSError("EIO")
            original_fsync(path)

        with (
            patch.object(RunRecord, "clear_argocd_repause_required", autospec=True, side_effect=clear),
            patch("lib.utils._fsync_directory", side_effect=fsync_directory),
        ):
            path, state, result, order, _ = _retry(tmp_path)

        assert fault["seen"] is None
        assert result is False
        assert order == [("pause", ["primary", "secondary"])]
        stored = _on_disk(path)
        assert stored["config"]["argocd_repause_required"]["failed_phase"] == Phase.ACTIVATION.value
        assert "marker could not be cleared" in stored["errors"][-1]["error"]
        assert stored["errors"][-1]["phase"] == Phase.ACTIVATION.value

    def test_dry_run_retry_reports_and_writes_no_marker_change(self, tmp_path, caplog):
        caplog.set_level(logging.INFO)
        path, state, result, order, _ = _retry(tmp_path, dry_run=True)
        assert ("pause", ["primary", "secondary"]) not in order
        assert _on_disk(path)["config"]["argocd_repause_required"]["failed_phase"] == Phase.ACTIVATION.value
        assert any("[DRY-RUN]" in record.message and "re-pause" in record.message for record in caplog.records)


class TestFinalizationRetryWithAnIncompleteJournal:
    """D-41 composed: a finalization rescue's marker, then a retry over a journal lacking post-activation.

    Like the collection's finalization role, the retry re-pauses first and then refuses the journal,
    so Argo CD stays paused while the operator follows the refusal guidance.
    """

    def test_the_retry_repauses_then_refuses_the_journal(self, tmp_path):
        path = tmp_path / "state.json"
        marker_at_pause = []
        _, _, result, order, clients = _retry(
            tmp_path,
            phase=Phase.FINALIZATION,
            journal=NO_POST_ACTIVATION,
            on_pause=lambda: marker_at_pause.append(_marker(path)),
        )
        stored = _on_disk(path)

        assert result is False
        # The primary-prep pause register re-pauses both hubs, and nothing runs after the refusal.
        assert order == [("pause", ["primary", "secondary"])]
        # The marker was still recorded while the re-pause ran; it is cleared only after it succeeded.
        assert marker_at_pause == [{**marker_at_pause[0], "failed_phase": Phase.FINALIZATION.value}]
        assert stored["config"].get("argocd_repause_required") is None
        # The refusal still follows: no cluster call, no journal or evidence write, no phase work.
        assert "post_activation_not_completed" in stored["errors"][-1]["error"]
        assert stored["errors"][-1]["phase"] == Phase.FINALIZATION.value
        for client in clients:
            assert [name for name, *_ in client.mock_calls if name != "get_cluster_identity"] == []
        assert stored["config"]["migration_backups"] == NO_POST_ACTIVATION

        # The operator follows the refusal's guidance; Argo CD is already paused for that run.
        stored["current_phase"] = Phase.POST_ACTIVATION.value
        path.write_text(json.dumps(stored), encoding="utf-8")
        _, _, result, order, _ = _retry(tmp_path, rescued=True)

        assert result is True
        assert order == ["post_activation", "finalization"]

    def test_a_failed_repause_fails_visibly_and_keeps_the_marker(self, tmp_path):
        path, _, result, order, _ = _retry(
            tmp_path,
            phase=Phase.FINALIZATION,
            journal=NO_POST_ACTIVATION,
            pause=PauseSummary(failed=1, run_id="run-2"),
        )
        stored = _on_disk(path)

        assert result is False
        assert order == [("pause", ["primary", "secondary"])]
        assert stored["config"]["argocd_repause_required"]["failed_phase"] == Phase.FINALIZATION.value
        assert "re-pause" in stored["errors"][-1]["error"]
        assert stored["config"]["migration_backups"] == NO_POST_ACTIVATION


# Restore cleanup already terminal: before #422 such a pass read no MultiClusterHub at all.
CLEANUP_COMPLETED = next(
    case["input"]["candidate"]
    for case in json.loads(VECTORS.read_text(encoding="utf-8"))["cases"]
    if case["id"] == "journal-cleanup-completed"
)


class TestFinalizationRetryOnAChangedLane:
    @pytest.mark.parametrize("resume_on_failure", [True, False], ids=["resume-on-failure", "no-resume-on-failure"])
    def test_the_retry_repauses_then_refuses_the_changed_lane(self, tmp_path, resume_on_failure):
        """#422 (amendment 2026-12-01 section 4.2 rule 2): a finalization retry over a journal frozen
        on ACM 2.14, on a destination since upgraded to 2.15, re-pauses Argo CD first and then refuses
        before any other cluster call or write, although the journaled cleanup is already terminal.

        The refused retry is a phase failure. With resume-on-failure on, the rescue resumes Argo CD
        and records a new re-pause marker (PR C section 2.2); with it off, Argo CD stays paused and the
        marker stays cleared. Which of the two the plan's Review Focus 3 wants is an open owner ruling;
        these cases pin today's behaviour."""
        with patch.object(ArgocdPauseRegister, "resume", return_value=RESUMED) as resume:
            path, _, result, order, (primary, secondary) = _retry(
                tmp_path,
                phase=Phase.FINALIZATION,
                journal=CLEANUP_COMPLETED,
                real_phases=("finalization",),
                secondary_version="2.15.1",
                resume_on_failure=resume_on_failure,
            )
        stored = _on_disk(path)

        assert result is False
        # The re-pause ran first; no other phase ran.
        assert order == [("pause", ["primary", "secondary"])]
        refusals = [error for error in stored["errors"] if "(controller_lane_changed)" in error["error"]]
        assert refusals and refusals[-1]["phase"] == Phase.FINALIZATION.value
        # The destination MultiClusterHub read is the only cluster call after the re-pause.
        assert [name for name, *_ in primary.mock_calls if name != "get_cluster_identity"] == []
        assert [name for name, *_ in secondary.mock_calls if name != "get_cluster_identity"] == [
            "list_custom_resources_strict"
        ]
        assert stored["config"]["migration_backups"] == CLEANUP_COMPLETED
        if resume_on_failure:
            resume.assert_called_once()
            assert stored["config"]["argocd_repause_required"]["failed_phase"] == Phase.FINALIZATION.value
        else:
            resume.assert_not_called()
            assert stored["config"].get("argocd_repause_required") is None  # cleared by the re-pause


def test_the_marker_positions_the_retry_when_the_last_error_lost_the_phase(tmp_path):
    path, state = _failed_state(tmp_path)
    with patch.object(ArgocdPauseRegister, "resume", return_value=RESUMED):
        acm_switchover._attempt_argocd_resume_on_failure(_args(), state, *_clients(), LOGGER)
    state.add_error("an outer catch recorded this", Phase.FAILED.value)
    config = FailedStateConfig(resumable_phases=(Phase.ACTIVATION,), operation_noun="switchover")
    handle_failed_state(SimpleNamespace(force=False, validate_only=False), state, LOGGER, config)
    assert state.get_current_phase() == Phase.ACTIVATION


# --- the re-pause marker reader: both form factors refuse the same corrupted markers ---

# Each form factor names the post-activation phase its own way; the marker stores that name.
_RESCUE_PHASE_NAMES = [
    (Phase.ACTIVATION.value, "activation"),
    (Phase.POST_ACTIVATION.value, "post_activation"),
    (Phase.FINALIZATION.value, "finalization"),
]
_RECORDED_AT = "2026-10-14T12:00:00+00:00"
_CORRUPTED_MARKERS = [
    pytest.param(lambda phase: "activation", id="not-a-mapping"),
    pytest.param(lambda phase: [phase, _RECORDED_AT], id="list"),
    pytest.param(lambda phase: {}, id="empty"),
    pytest.param(lambda phase: {"failed_phase": phase}, id="no-recorded-at"),
    pytest.param(lambda phase: {"recorded_at": _RECORDED_AT}, id="no-failed-phase"),
    pytest.param(lambda phase: {"failed_phase": phase, "recorded_at": ""}, id="empty-recorded-at"),
    pytest.param(lambda phase: {"failed_phase": phase, "recorded_at": 7}, id="numeric-recorded-at"),
    pytest.param(lambda phase: {"failed_phase": phase, "recorded_at": _RECORDED_AT, "extra": 1}, id="extra-field"),
    pytest.param(lambda phase: {"failed_phase": "", "recorded_at": _RECORDED_AT}, id="empty-phase"),
    pytest.param(lambda phase: {"failed_phase": None, "recorded_at": _RECORDED_AT}, id="null-phase"),
    pytest.param(lambda phase: {"failed_phase": "preflight", "recorded_at": _RECORDED_AT}, id="pre-freeze-phase"),
    pytest.param(lambda phase: {"failed_phase": "primary_prep", "recorded_at": _RECORDED_AT}, id="primary-prep"),
    pytest.param(lambda phase: {"failed_phase": "completed", "recorded_at": _RECORDED_AT}, id="terminal-phase"),
    pytest.param(lambda phase: {"failed_phase": "bogus", "recorded_at": _RECORDED_AT}, id="unknown-phase"),
    pytest.param(lambda phase: {"failed_phase": phase + " ", "recorded_at": _RECORDED_AT}, id="padded-phase"),
    # Unhashable phases must be classified, never reach a set membership test as a TypeError.
    pytest.param(lambda phase: {"failed_phase": [], "recorded_at": _RECORDED_AT}, id="empty-list-phase"),
    pytest.param(lambda phase: {"failed_phase": [phase], "recorded_at": _RECORDED_AT}, id="list-phase"),
    pytest.param(lambda phase: {"failed_phase": {}, "recorded_at": _RECORDED_AT}, id="empty-object-phase"),
    pytest.param(lambda phase: {"failed_phase": {"phase": phase}, "recorded_at": _RECORDED_AT}, id="object-phase"),
    pytest.param(lambda phase: {"failed_phase": 7, "recorded_at": _RECORDED_AT}, id="numeric-phase"),
    pytest.param(lambda phase: {"failed_phase": phase, "recorded_at": None}, id="null-recorded-at"),
    pytest.param(lambda phase: {"failed_phase": phase, "recorded_at": [_RECORDED_AT]}, id="list-recorded-at"),
    pytest.param(lambda phase: {"failed_phase": phase, "recorded_at": {"at": _RECORDED_AT}}, id="object-recorded-at"),
    pytest.param(lambda phase: {"failed_phase": phase, "recorded_at": True}, id="boolean-recorded-at"),
]


def _python_marker_reader(tmp_path, marker):
    state = StateManager(str(tmp_path / "state.json"))
    state.state["config"]["argocd_repause_required"] = marker
    return RunRecord(state).argocd_repause_required


def _collection_marker_reader(marker):
    from ansible_collections.tomazb.acm_switchover.plugins.module_utils import checkpoint as collection_checkpoint

    return lambda: collection_checkpoint.argocd_repause_required(
        {"operational_data": {"argocd_repause_required": marker}}
    )


@pytest.mark.parametrize(("python_phase", "collection_phase"), _RESCUE_PHASE_NAMES)
def test_both_form_factors_read_a_valid_repause_marker(tmp_path, python_phase, collection_phase):
    python_marker = {"failed_phase": python_phase, "recorded_at": _RECORDED_AT}
    collection_marker = {"failed_phase": collection_phase, "recorded_at": _RECORDED_AT}
    assert _python_marker_reader(tmp_path, python_marker)() == python_phase
    assert _collection_marker_reader(collection_marker)() == collection_phase


@pytest.mark.parametrize("build", _CORRUPTED_MARKERS)
@pytest.mark.parametrize(("python_phase", "collection_phase"), _RESCUE_PHASE_NAMES)
def test_both_form_factors_refuse_the_same_corrupted_repause_marker(tmp_path, build, python_phase, collection_phase):
    """A corrupted marker is never read as discharged, nor as a phase to resume from: the
    Python reader raises StateStructureError and the collection reader ValueError."""
    from lib.run_record import StateStructureError

    with pytest.raises(StateStructureError, match="argocd_repause_required is malformed"):
        _python_marker_reader(tmp_path, build(python_phase))()
    with pytest.raises(ValueError, match="marker is malformed"):
        _collection_marker_reader(build(collection_phase))()


@pytest.mark.parametrize(
    ("python_phase", "collection_phase"),
    [(Phase.POST_ACTIVATION.value, "post_activation")],
)
def test_each_form_factor_refuses_the_other_form_factors_phase_name(tmp_path, python_phase, collection_phase):
    from lib.run_record import StateStructureError

    with pytest.raises(StateStructureError):
        _python_marker_reader(tmp_path, {"failed_phase": collection_phase, "recorded_at": _RECORDED_AT})()
    with pytest.raises(ValueError, match="marker is malformed"):
        _collection_marker_reader({"failed_phase": python_phase, "recorded_at": _RECORDED_AT})()
