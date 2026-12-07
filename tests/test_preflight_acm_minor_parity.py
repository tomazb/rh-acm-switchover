"""Parity contract (#418): every surface refuses the same ACM minors at preflight.

The Python CLI (lib/acm_minor_contract.acm_minor_contract, used by preflight's
VersionValidator and by PrimaryPreparation's entry gate) and the collection
(module_utils/migration_activation.acm_minor_contract, used by
roles/preflight/tasks/validate_versions.yml and roles/common/tasks/require_controller_contract.yml)
share no code. Both look the minor up in
their own copy of ACM_MINOR_CONTRACTS, already held equal by
tests/test_migration_evidence_parity.py. Here the two must accept and refuse the same
versions with the same message, and the advisory Bash check in scripts/preflight-check.sh
must accept the same minors from scripts/constants.sh ACM_CONTRACT_MINORS. When the table
changes (for example #422), constants.sh must change with it or this test fails.
"""

import subprocess
from pathlib import Path

import pytest

import lib.migration_evidence as py_evidence
from ansible_collections.tomazb.acm_switchover.plugins.module_utils import migration_activation as col_activation
from ansible_collections.tomazb.acm_switchover.plugins.module_utils import migration_evidence as col_evidence
from lib.acm_minor_contract import acm_minor_contract as py_decide
from lib.strict_read import StrictReadOutcome

SCRIPTS_DIR = Path(__file__).resolve().parent.parent / "scripts"

VERSIONS = [
    "2.11.3",
    "2.12.0",
    "2.13.7",
    "2.14.2",
    "2.15.1",
    "2.16.0-rc1",
    "2.16.0+build.1",
    "2.17.0",
    " 2.17.0 ",
    "2.17",
    "02.014.1",
    "2.18.0",
    "3.0.0",
    "5.0.1",
    " 5.0.1 ",
    "5.0.0-rc1",
    "5.0",
    "5.1.0",
    "",
    "unknown",
    "2",
    "v2.14.2",
    "2.14.x",
    "2.14.2-",
]


def _bash(command, *args):
    constants = SCRIPTS_DIR / "constants.sh"
    lib_common = SCRIPTS_DIR / "lib-common.sh"
    proc = subprocess.run(
        ["bash", "-c", f"source '{constants}' && source '{lib_common}' && {command}", "parity", *args],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        timeout=30,
        check=True,
    )
    return proc.stdout


def _mchs(*versions):
    return [{"metadata": {"name": f"hub-{i}"}, "status": {"currentVersion": v}} for i, v in enumerate(versions)]


def _python(version):
    decision = py_decide(StrictReadOutcome.from_items(_mchs(version)))
    return decision["supported"], decision["message"]


def _collection(version):
    decision = col_activation.acm_minor_contract({"read_status": "ok", "resources": _mchs(version)})
    return decision["supported"], decision["message"]


def _bash_accepts(versions):
    out = _bash('for v in "$@"; do if acm_version_has_contract "$v"; then echo yes; else echo no; fi; done', *versions)
    return [line == "yes" for line in out.splitlines()]


def test_every_surface_accepts_the_same_minors():
    bash_minors = _bash('echo "$ACM_CONTRACT_MINORS"').split()
    assert bash_minors == list(py_evidence.ACM_MINOR_CONTRACTS) == list(col_evidence.ACM_MINOR_CONTRACTS)


@pytest.mark.parametrize("version", VERSIONS)
def test_python_and_collection_decide_identically(version):
    assert _python(version) == _collection(version)


@pytest.mark.parametrize("versions", [(), ("2.14.2", "2.14.2"), ("2.14.2", "5.0.1")], ids=["none", "two", "mixed"])
def test_python_and_collection_refuse_a_non_unique_inventory_identically(versions):
    python = py_decide(StrictReadOutcome.from_items(_mchs(*versions)))
    collection = col_activation.acm_minor_contract({"read_status": "ok", "resources": _mchs(*versions)})
    assert python == collection
    assert python["code"] == "multiclusterhub_not_unique" and python["supported"] is False


def test_python_and_collection_refuse_an_unreadable_inventory_with_the_same_code():
    python = py_decide(StrictReadOutcome.error("read_failed"))
    collection = col_activation.acm_minor_contract({"read_status": "error", "resources": []})
    assert python["code"] == collection["code"] == "multiclusterhub_unreadable"
    assert python["supported"] is collection["supported"] is False


@pytest.mark.parametrize("version", VERSIONS)
def test_python_and_collection_return_the_same_decision(version):
    python = py_decide(StrictReadOutcome.from_items(_mchs(version)))
    collection = col_activation.acm_minor_contract({"read_status": "ok", "resources": _mchs(version)})
    assert python == collection


def test_the_bash_advisory_agrees_with_python():
    assert _bash_accepts(VERSIONS) == [_python(version)[0] for version in VERSIONS]


def test_the_vectors_cover_both_outcomes():
    outcomes = {_python(version)[0] for version in VERSIONS}
    assert outcomes == {True, False}
