"""Parity contract: one Velero Backup in-flight phase set per form factor (#429).

The shared fixture records the reviewed upstream ``backup_types.go`` and the class each
phase gets. Python, the collection and the Bash validators each keep their own copy of the
in-flight set; these tests fail when any copy drifts from the fixture.
"""

import json
import subprocess
from pathlib import Path

from ansible_collections.tomazb.acm_switchover.plugins.module_utils import constants as collection_constants
from lib import constants as python_constants

ROOT = Path(__file__).resolve().parent.parent
FIXTURE = ROOT / "tests/fixtures/velero_backup_phases.json"
CLASSES = {"in_flight", "completed", "refused"}


def phase_fixture():
    return json.loads(FIXTURE.read_text())


def in_flight_from_fixture():
    return tuple(entry["phase"] for entry in phase_fixture()["phases"] if entry["class"] == "in_flight")


def _bash(command, *args):
    constants = ROOT / "scripts/constants.sh"
    lib_common = ROOT / "scripts/lib-common.sh"
    proc = subprocess.run(
        ["bash", "-c", f"source '{constants}' && source '{lib_common}' && {command}", "parity", *args],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        check=False,
    )
    return proc


def test_fixture_records_thirteen_upstream_phases_once():
    fixture = phase_fixture()
    phases = [entry["phase"] for entry in fixture["phases"]]
    classes = {entry["phase"]: entry["class"] for entry in fixture["phases"]}
    assert len(phases) == 13 and len(set(phases)) == 13
    assert set(classes.values()) == CLASSES
    assert [phase for phase, kind in classes.items() if kind == "completed"] == ["Completed"]
    assert all(classes[phase] == "in_flight" for phase in fixture["absent_before"]["phases"])
    assert fixture["source"]["tag"] == "v1.18.4"


def test_python_and_collection_in_flight_constants_match_fixture():
    assert python_constants.VELERO_BACKUP_IN_FLIGHT_PHASES == in_flight_from_fixture()
    assert collection_constants.VELERO_BACKUP_IN_FLIGHT_PHASES == in_flight_from_fixture()


def test_bash_in_flight_list_matches_fixture():
    proc = _bash('printf "%s" "${VELERO_BACKUP_IN_FLIGHT_PHASES:-}"')
    assert proc.returncode == 0, proc.stderr
    assert tuple(proc.stdout.split()) == in_flight_from_fixture()
