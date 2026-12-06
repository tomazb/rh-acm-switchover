"""Parity contract: one Velero Backup in-flight phase set per form factor (#429).

The shared fixture records the reviewed upstream ``backup_types.go`` and the class each
phase gets. Python, the collection and the Bash validators each keep their own copy of the
in-flight set; these tests fail when any copy drifts from the fixture.
"""

import copy
import json
import subprocess
from datetime import datetime
from pathlib import Path

import pytest

from ansible_collections.tomazb.acm_switchover.plugins.module_utils import backup_continuity as collection_owner
from ansible_collections.tomazb.acm_switchover.plugins.module_utils import constants as collection_constants
from lib import constants as python_constants
from modules import backup_continuity as python_owner

ROOT = Path(__file__).resolve().parent.parent
FIXTURE = ROOT / "tests/fixtures/velero_backup_phases.json"
VECTORS = ROOT / "tests/fixtures/backup_continuity_compatibility.json"
ABSENT = object()  # the Backup has a status but no phase key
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


def _classified_phases():
    upstream = [(entry["phase"], entry["class"]) for entry in phase_fixture()["phases"]]
    # An invented phase, an empty phase and a missing phase are never in flight (#429 decision 5A).
    return upstream + [("Paused", "refused"), ("", "refused"), (ABSENT, "refused")]


@pytest.mark.parametrize("owner", [python_owner, collection_owner], ids=["python", "collection"])
@pytest.mark.parametrize(
    "phase,kind", _classified_phases(), ids=lambda value: value if isinstance(value, str) else "absent"
)
def test_validate_backup_classifies_every_upstream_phase(owner, phase, kind):
    case = next(vector for vector in json.loads(VECTORS.read_text()) if vector["id"] == "plugin-operations-pending")
    backup = copy.deepcopy(case["backup"])
    if phase is ABSENT:
        del backup["status"]["phase"]
    else:
        backup["status"]["phase"] = phase
    observed = datetime.fromisoformat(case["observed_at"].replace("Z", "+00:00"))
    boundary = owner.resolve_enable_boundary(case["inputs"], observed_at=observed)
    if kind == "refused":
        with pytest.raises(owner.BackupContinuityError) as refused:
            owner.validate_backup(backup, enabled_at=boundary, observed_at=observed)
        assert refused.value.reason == "backup_not_completed"
    else:
        assert owner.validate_backup(backup, enabled_at=boundary, observed_at=observed)["phase"] == phase


def test_bash_phase_helper_classifies_every_phase():
    cases = [(entry["phase"], entry["class"]) for entry in phase_fixture()["phases"]]
    cases += [("Paused", "refused"), ("", "refused")]
    proc = _bash(
        'for p in "$@"; do if velero_backup_phase_in_flight "$p"; then echo yes; else echo no; fi; done',
        *[phase for phase, _ in cases],
    )
    assert proc.stderr == ""
    assert proc.stdout.splitlines() == ["yes" if kind == "in_flight" else "no" for _, kind in cases]


@pytest.mark.parametrize(
    "listing,expected",
    [
        ("a\\tQueued\\nb\\tCompleted\\nc\\t\\nd\\tReadyToStart\\ne\\tFailedValidation\\n", "a d"),
        ("", ""),
    ],
    ids=["mixed", "empty"],
)
def test_bash_lister_reports_only_in_flight_names(tmp_path, listing, expected):
    args_file = tmp_path / "args"
    cli = tmp_path / "fake-cli"
    cli.write_text(f"#!/bin/bash\nprintf '%s\\n' \"$@\" > '{args_file}'\nprintf '{listing}'\n")
    cli.chmod(0o755)
    proc = _bash(f"set -euo pipefail; CLUSTER_CLI_BIN='{cli}'; list_in_flight_velero_backups primary")
    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.strip() == expected
    assert args_file.read_text().splitlines() == [
        "--context=primary",
        "get",
        "backup.velero.io",
        "-n",
        "open-cluster-management-backup",
        "-o",
        'jsonpath={range .items[*]}{.metadata.name}{"\\t"}{.status.phase}{"\\n"}{end}',
    ]


def test_bash_lister_fails_when_the_cli_fails(tmp_path):
    cli = tmp_path / "fake-cli"
    cli.write_text("#!/bin/bash\necho 'list refused' >&2\nexit 1\n")
    cli.chmod(0o755)
    proc = _bash(f"set -euo pipefail; CLUSTER_CLI_BIN='{cli}'; list_in_flight_velero_backups primary")
    assert proc.returncode != 0
    assert "list refused" in proc.stderr
