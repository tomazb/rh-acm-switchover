"""Exercise the manual runners in disposable directories with fake switchovers."""

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
SOAK = "run_12h_soak_test.sh"
ONE_OFF = "test_fixed_script.sh"
FIFTEEN = "run_15_switchover_test.sh"


def write_command(path, body):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/bash\nset -eu\n" + body + "\n")
    path.chmod(0o700)


def switchover_directions(tmp_path):
    directions = []
    for line in (tmp_path / "switchover-args").read_text().splitlines():
        args = line.split()
        directions.append((args[args.index("--primary-context") + 1], args[args.index("--secondary-context") + 1]))
    return directions


@pytest.fixture
def run_runner(tmp_path):
    write_command(tmp_path / "bin/sleep", "exit 0")
    write_command(tmp_path / "scripts/discover-hub.sh", "exit 0")
    for tool in ("oc", "kubectl"):
        write_command(tmp_path / "bin" / tool, "touch unexpected-cluster-call; exit 99")

    def run(name, *args):
        script = shutil.copy2(REPO / name, tmp_path)
        result = subprocess.run(
            [script, *args],
            cwd=tmp_path,
            env={
                "HOME": str(tmp_path),
                "PATH": f"{tmp_path / 'bin'}{os.pathsep}{os.defpath}",
                "KUBECONFIG": str(tmp_path / "unused-kubeconfig"),
                "SHIPPED_SCRIPTS": str(REPO / "scripts"),
            },
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert not (tmp_path / "unexpected-cluster-call").exists()
        return result

    return run


@pytest.mark.parametrize("runner", [SOAK, ONE_OFF])
@pytest.mark.parametrize("first_exit", [0, 17])
def test_cleanup_and_exit_after_two_cycles(tmp_path, run_runner, runner, first_exit):
    state = tmp_path / ".state"
    state.mkdir()
    for name in ("mgmt1__mgmt2", "mgmt2__mgmt1", "other__hub"):
        (state / f"switchover-{name}.json").write_text("previous run")
    # Expire the twelve-hour timer after two real iterations of the shell loop.
    write_command(
        tmp_path / "bin/date",
        """
if [[ ${1:-} != +%s ]]; then exec /bin/date "$@"; fi
if [[ -f e2e-soak-test-12h/cycle_2.log ]]; then echo 43200; else echo 0; fi
""",
    )
    write_command(
        tmp_path / ".venv/bin/python",
        f"""
for state in .state/switchover-mgmt1__mgmt2.json .state/switchover-mgmt2__mgmt1.json; do
    [[ ! -e "$state" ]]
    echo new > "$state"
done
if [[ -f switchover-args ]]; then status=0; else status={first_exit}; fi
echo "$*" >> switchover-args
echo "PHASE 1: PRE-FLIGHT"
echo "SWITCHOVER COMPLETED SUCCESSFULLY!"
exit "$status"
""",
    )

    result = run_runner(runner)

    assert switchover_directions(tmp_path) == [("mgmt1", "mgmt2"), ("mgmt2", "mgmt1")]
    assert (state / "switchover-other__hub.json").read_text() == "previous run"
    assert result.returncode == (1 if first_exit else 0), result.stdout
    if runner == ONE_OFF:
        assert f"Successful: {1 if first_exit else 2}" in result.stdout
        assert f"Failed: {1 if first_exit else 0}" in result.stdout
    else:
        assert f"Cycle 1 {'FAILED' if first_exit else 'PASSED'}" in result.stdout
        assert "Cycle 2 PASSED" in result.stdout


def test_one_off_stops_before_switchover_if_state_cleanup_fails(tmp_path, run_runner):
    (tmp_path / ".state/switchover-mgmt2__mgmt1.json").mkdir(parents=True)
    write_command(tmp_path / ".venv/bin/python", 'touch attempted; echo "SWITCHOVER COMPLETED SUCCESSFULLY!"')

    result = run_runner(ONE_OFF)

    assert result.returncode != 0
    assert not (tmp_path / "attempted").exists()


def test_postflight_checks_each_destination_and_accepts_advisories(tmp_path, run_runner):
    write_command(tmp_path / ".venv/bin/python", 'echo "$*" >> switchover-args')
    write_command(
        tmp_path / "scripts/postflight-check.sh",
        """
echo "$*" >> postflight-args
# --help ends the shipped parser after it checks the preceding runner arguments.
"$SHIPPED_SCRIPTS/postflight-check.sh" "$@" --help > /dev/null
source "$SHIPPED_SCRIPTS/constants.sh"
source "$SHIPPED_SCRIPTS/lib-common.sh"
check_warn "Fixture health advisory"
print_summary postflight
""",
    )

    result = run_runner(FIFTEEN)

    output = tmp_path / "e2e-15-switchover"
    summary = json.loads((output / "summary.json").read_text())
    assert result.returncode == 0, result.stdout
    assert (summary["passed"], summary["failed"], summary["cycle_results"]) == (15, 0, ["pass"] * 15)
    directions = switchover_directions(tmp_path)
    calls = (tmp_path / "postflight-args").read_text().splitlines()
    assert len(directions) == len(calls) == 15
    assert len(set(directions)) == 2
    for cycle, ((old_hub, new_hub), call) in enumerate(zip(directions, calls), 1):
        args = call.split()
        assert sorted(zip(args[::2], args[1::2], strict=True)) == [
            ("--new-hub-context", new_hub),
            ("--old-hub-context", old_hub),
        ]
        assert "Fixture health advisory" in (output / f"cycle_{cycle:02d}_postflight.log").read_text()


@pytest.mark.parametrize(
    ("postflight", "diagnostic", "passes"),
    [
        (
            'exec "$SHIPPED_SCRIPTS/postflight-check.sh" "$@" --fixture-invalid --help',
            "Unknown option: --fixture-invalid",
            0,
        ),
        (
            'if [[ ! -e checked ]]; then touch checked; exit 0; fi\necho "critical check failed"; exit 1',
            "critical check failed",
            1,
        ),
        ("exec ./missing-postflight-helper", "missing-postflight-helper", 0),
    ],
    ids=["rejected-argument", "critical-check", "missing-command"],
)
def test_required_postflight_failure_stops_and_records_one_failed_cycle(
    tmp_path, run_runner, postflight, diagnostic, passes
):
    write_command(tmp_path / ".venv/bin/python", "exit 0")
    write_command(tmp_path / "scripts/postflight-check.sh", postflight)

    result = run_runner(FIFTEEN, "--stop-on-failure")

    output = tmp_path / "e2e-15-switchover"
    summary = json.loads((output / "summary.json").read_text())
    assert result.returncode == 1, result.stdout
    attempted = passes + 1
    assert (summary["passed"], summary["failed"], summary["cycle_results"]) == (passes, 1, ["pass"] * passes + ["fail"])
    assert len(summary["cycle_durations_seconds"]) == attempted
    assert summary["success_rate"] == 100 * passes / attempted
    assert f"{summary['success_rate']:.1f}%" in result.stdout
    assert f"Cycle {attempted} PASSED" not in result.stdout
    assert diagnostic in (output / f"cycle_{attempted:02d}_postflight.log").read_text()


@pytest.mark.parametrize("skip", [False, True])
def test_failed_switchover_is_counted_even_if_postflight_passes_or_is_skipped(tmp_path, run_runner, skip):
    write_command(tmp_path / ".venv/bin/python", "if [[ ! -e attempted ]]; then touch attempted; exit 17; fi")
    write_command(tmp_path / "scripts/postflight-check.sh", "touch postflight-ran")

    result = run_runner(FIFTEEN, *(["--skip-postflight"] if skip else []))

    summary = json.loads((tmp_path / "e2e-15-switchover/summary.json").read_text())
    assert result.returncode == 1, result.stdout
    assert (summary["passed"], summary["failed"], summary["cycle_results"]) == (14, 1, ["fail"] + ["pass"] * 14)
    assert (tmp_path / "postflight-ran").exists() == (not skip)
