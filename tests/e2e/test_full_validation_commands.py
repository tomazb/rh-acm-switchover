"""Offline command and phase-result contracts for the full-validation suite."""

import json
import logging
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

import acm_switchover
import check_rbac
from tests.e2e import full_validation_helpers as helpers
from tests.e2e import test_e2e_full_validation as validation
from tests.e2e.full_validation_helpers import PhaseTracker, RunResult
from tests.test_scripts_integration import mock_oc_success  # noqa: F401

AMBIGUOUS = "  Found 2 unique hub(s) but could not determine clear primary/secondary roles.\n"
PENDING = "MultiClusterHub 'multiclusterhub' in unexpected phase: Pending"
PHASES = {
    1: (0, "test_phase1_shell_validation"),
    5: (4, "test_phase5_post_switchover_validation"),
    6: (4, "test_phase6_switchover_argocd_pause"),
    8: (7, "test_phase8_switchover_argocd_pause_resume"),
    9: (8, "test_phase9_reverse_to_original"),
    11: (9, "test_phase11_final_validation"),
}


@pytest.fixture
def suite(tmp_path, monkeypatch):
    suite = validation.TestFullValidation()
    suite._primary, suite._secondary = "primary-ok", "secondary-ok"
    suite._state_dir = suite._output_dir = tmp_path
    monkeypatch.setattr(PhaseTracker, "_results", {})
    return suite


def run_phase(suite, phase):
    previous, method = PHASES[phase]
    PhaseTracker.mark(f"phase{previous}", True)
    kwargs = {"tmp_path": suite._state_dir} if phase == 1 else {}
    getattr(suite, method)(require_cluster_contexts=None, **kwargs)


@pytest.fixture
def commands(suite, mocker):
    """Keep shell/cluster calls offline. Only the local state viewer runs as a subprocess."""
    for name in ("assert_hub_is_primary", "wait_and_assert_hub_is_primary", "wait_for_restore_settled"):
        mocker.patch.object(validation, name)
    mocker.patch.object(suite, "_cleanup_argocd_conflicts")
    mocker.patch.object(validation, "get_backup_schedule_phase", side_effect=["Enabled", ""])
    mocker.patch.object(validation, "get_argocd_apps", return_value=[{"metadata": {}}])
    mocker.patch.object(validation, "get_managed_cluster_count", return_value=1)
    real_run = helpers._safe_run

    def offline_run(cmd, **kwargs):
        tool = Path(cmd[1]).name
        if tool == "show_state.py":
            return real_run(cmd, **kwargs)
        if tool == "acm_switchover.py" and "--state-file" in cmd:
            if "--validate-only" not in cmd and "--argocd-resume-only" not in cmd:
                state = Path(cmd[cmd.index("--state-file") + 1])
                state.write_text(json.dumps({"current_phase": "completed"}))
        assert tool in {
            "acm_switchover.py",
            "discover-hub.sh",
            "preflight-check.sh",
            "postflight-check.sh",
            "check_rbac.py",
        }
        return RunResult(0, "", "", cmd)

    return mocker.patch.object(helpers, "_safe_run", side_effect=offline_run)


def inject(commands, tool, code, stdout="", *, context=None, stderr="injected probe failure"):
    previous = commands.side_effect

    def run(cmd, **kwargs):
        if Path(cmd[1]).name == tool and (context is None or context in cmd):
            return RunResult(code, stdout, stderr, cmd)
        return previous(cmd, **kwargs)

    commands.side_effect = run


@pytest.mark.parametrize("discovery_code", [0, 1])
def test_phase1_uses_shipped_parsers_and_displays_its_own_state(suite, mock_oc_success, monkeypatch, discovery_code):
    real_run = helpers._safe_run
    probes = []

    def run(cmd, **kwargs):
        tool = Path(cmd[1]).name
        probes.append(tool)
        if tool == "discover-hub.sh":
            assert cmd[cmd.index("--contexts") + 1] == "primary-ok,secondary-ok"
            return RunResult(discovery_code, AMBIGUOUS if discovery_code else "", "", cmd)
        if tool == "preflight-check.sh":
            kwargs["env"] = mock_oc_success
            result = real_run(cmd, **kwargs)
            result.assert_success()
            assert "Method:         passive" in result.stdout
            return result
        if tool == "show_state.py":
            result = real_run(cmd, **kwargs)
            result.assert_success()
            assert Path(cmd[-1]).parent == suite._state_dir
            assert "primary-ok" in result.stdout and "secondary-ok" in result.stdout
            assert "Not started: Switchover has not begun" in result.stdout
            return result
        with monkeypatch.context() as patch:
            patch.setattr(sys, "argv", cmd[1:])
            if tool == "acm_switchover.py":
                args = acm_switchover.parse_args()
                assert args.validate_only and not args.skip_gitops_check
                assert (args.primary_context, args.secondary_context, args.method) == (
                    "primary-ok",
                    "secondary-ok",
                    "passive",
                )
                assert Path(args.state_file).parent == suite._state_dir
                acm_switchover.validate_args(args, logging.getLogger(__name__))
                patch.setattr(acm_switchover, "_initialize_clients", lambda *args, **kwargs: (None, None))
                acm_switchover._prepare_runtime(args, logging.getLogger(__name__), args.state_file)
            else:
                assert tool == "check_rbac.py" and check_rbac.parse_args().context == "primary-ok"
        return RunResult(0, "", "", cmd)

    monkeypatch.setattr(helpers, "_safe_run", run)
    run_phase(suite, 1)
    assert set(probes) == {
        "discover-hub.sh",
        "preflight-check.sh",
        "acm_switchover.py",
        "check_rbac.py",
        "show_state.py",
    }
    assert PhaseTracker._results["phase1"] is True


@pytest.mark.parametrize(
    "tool", ["discover-hub.sh", "preflight-check.sh", "acm_switchover.py", "check_rbac.py", "show_state.py"]
)
@pytest.mark.parametrize("code", [2, -1], ids=["usage", "timeout"])
def test_phase1_required_probe_failure(suite, commands, tool, code):
    inject(commands, tool, code, AMBIGUOUS)
    with pytest.raises(AssertionError, match="injected probe failure"):
        run_phase(suite, 1)
    assert PhaseTracker._results == {"phase0": True, "phase1": False}


@pytest.mark.parametrize("detail", ["No Kubernetes CLI found", AMBIGUOUS.replace("2 unique", "1 unique")])
def test_phase1_discovery_tool_failure_or_missing_hub(suite, commands, detail):
    inject(commands, "discover-hub.sh", 1, detail)
    with pytest.raises(AssertionError, match="injected probe failure"):
        run_phase(suite, 1)
    assert PhaseTracker._results["phase1"] is False


def test_timed_out_discovery_with_partial_advisory_output(suite, monkeypatch):
    def timeout(cmd, **kwargs):
        raise subprocess.TimeoutExpired(cmd, kwargs["timeout"], output=AMBIGUOUS.encode())

    monkeypatch.setattr(subprocess, "run", timeout)
    with pytest.raises(AssertionError, match=r"discover-hub failed \(return code -1\)"):
        run_phase(suite, 1)
    assert PhaseTracker._results == {"phase0": True, "phase1": False}


def test_phase1_requires_a_checkpoint_to_display(suite, commands):
    with pytest.raises(AssertionError, match="State file not found"):
        run_phase(suite, 1)
    assert PhaseTracker._results["phase1"] is False


@pytest.mark.parametrize("phase", [5, 6, 8, 9])
@pytest.mark.parametrize("code", [0, -1], ids=["display", "timeout"])
def test_later_viewers_inspect_the_switchover_checkpoint(suite, commands, phase, code):
    if phase == 5:
        Path(suite._state_file("phase4-no-argocd")).write_text(json.dumps({"current_phase": "completed"}))
    if code:
        inject(commands, "show_state.py", code)
        with pytest.raises(AssertionError, match="injected probe failure"):
            run_phase(suite, phase)
    else:
        run_phase(suite, phase)
    assert PhaseTracker._results[f"phase{phase}"] is (code == 0)


def postflight_summary(*failures):
    """Generate the real colored report without calling a cluster CLI."""
    script = """
        source "$1/constants.sh"
        source "$1/lib-common.sh"
        shift
        for reason do check_fail "$reason"; done
        print_summary postflight
    """
    result = subprocess.run(
        ["bash", "-c", script, "bash", str(helpers.SCRIPTS_DIR), *failures], capture_output=True, text=True, check=False
    )
    assert result.returncode == 1
    return result.stdout


@pytest.mark.parametrize(
    "phase,code,failures,advisory",
    [
        (5, 1, [PENDING], False),
        (9, 1, [PENDING], True),
        (9, 1, [PENDING, "No BackupSchedule found on new hub"], False),
        (9, 1, ["MultiClusterHub 'multiclusterhub' in unexpected phase: Failed"], False),
        (9, 2, [PENDING], False),
        (9, -1, [PENDING], False),
        (9, 1, [], False),
        (11, 1, [PENDING], False),
    ],
)
def test_postflight_only_allows_the_phase9_pending_mch(suite, commands, phase, code, failures, advisory):
    report = postflight_summary(*failures) if failures else f"✗ {PENDING}\n"
    inject(commands, "postflight-check.sh", code, report, stderr="" if advisory else "injected probe failure")
    if advisory:
        run_phase(suite, phase)
    else:
        with pytest.raises(AssertionError, match="injected probe failure"):
            run_phase(suite, phase)
    assert PhaseTracker._results[f"phase{phase}"] is advisory


@pytest.mark.parametrize("context", ["primary-ok", "secondary-ok"])
@pytest.mark.parametrize("code", [1, -1])
def test_final_rbac_failure_on_either_hub(suite, commands, context, code):
    inject(commands, "check_rbac.py", code, context=context)
    with pytest.raises(AssertionError, match="injected probe failure"):
        run_phase(suite, 11)
    assert PhaseTracker._results == {"phase9": True, "phase11": False}


def test_final_checks_can_pass_after_a_skipped_soak(suite, commands):
    run_phase(suite, 11)
    assert PhaseTracker._results == {"phase9": True, "phase11": True}


@pytest.mark.parametrize(
    "probe,code",
    [("postflight-check.sh", 0), ("postflight-check.sh", 2), ("postflight-check.sh", -1), ("--argocd-resume-only", 1)],
)
def test_soak_records_cycle_and_phase_outcome(suite, commands, monkeypatch, probe, code):
    PhaseTracker.mark("phase9", True)
    cycles = 0
    run = commands.side_effect

    def command(cmd, **kwargs):
        nonlocal cycles
        if Path(cmd[1]).name == "acm_switchover.py" and "--argocd-resume-only" not in cmd:
            cycles += 1
        if Path(cmd[1]).name == "postflight-check.sh":
            assert cycles == 5 and cmd[cmd.index("--new-hub-context") + 1] == suite._secondary
        if cycles == 5 and (probe == Path(cmd[1]).name or probe in cmd):
            return RunResult(code, "", "cycle probe diagnostic", cmd)
        return run(cmd, **kwargs)

    commands.side_effect = command
    options = {"--e2e-argocd-mode": "pause", "--e2e-run-hours": 1, "--e2e-cooldown": 1}
    request = SimpleNamespace(config=SimpleNamespace(getoption=options.get))
    monkeypatch.setattr(
        validation, "time", SimpleNamespace(time=lambda: 3600 if cycles >= 5 else 0, sleep=lambda _: None)
    )
    if code:
        with pytest.raises(AssertionError, match="cycle probe diagnostic"):
            suite.test_phase10_soak(request, None)
    else:
        suite.test_phase10_soak(request, None)
    entries = [json.loads(line) for line in (suite._output_dir / "soak_results.jsonl").read_text().splitlines()]
    assert [entry["success"] for entry in entries] == [True] * 4 + [code == 0]
    assert entries[-1]["returncode"] == 0
    assert entries[-1]["postflight_returncode" if probe == "postflight-check.sh" else "resume_returncode"] == code
    assert PhaseTracker._results == {"phase9": True, "phase10": code == 0}
