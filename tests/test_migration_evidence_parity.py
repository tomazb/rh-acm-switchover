"""Parity contract: R4-04 migration-evidence pure model (plan Tasks 2, 9 and 10).

lib/migration_evidence.py, lib/migration_child_evidence.py,
lib/migration_journal.py, lib/migration_post_activation.py and
lib/migration_cleanup.py share no runtime
code with their collection mirrors in module_utils, so equality is proven here,
executably: every shared vector is fed to both form factors and must produce the
same result or the same error code.
"""

import importlib.util
import json
from pathlib import Path

import pytest

import lib.migration_child_evidence as py_child
import lib.migration_cleanup as py_cleanup
import lib.migration_evidence as py_evidence
import lib.migration_journal as py_journal
import lib.migration_post_activation as py_post
from ansible_collections.tomazb.acm_switchover.plugins.module_utils import migration_child_evidence as col_child
from ansible_collections.tomazb.acm_switchover.plugins.module_utils import migration_cleanup as col_cleanup
from ansible_collections.tomazb.acm_switchover.plugins.module_utils import migration_evidence as col_evidence
from ansible_collections.tomazb.acm_switchover.plugins.module_utils import migration_journal as col_journal
from ansible_collections.tomazb.acm_switchover.plugins.module_utils import migration_post_activation as col_post

FIXTURE_PATH = Path(__file__).parent / "fixtures" / "r4_04_migration_evidence_vectors.json"
GENERATOR_PATH = Path(__file__).parent / "fixtures" / "r4_04_migration_evidence_vectors_gen.py"
FIXTURE = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
CASES = FIXTURE["cases"]
PYTHON = (py_evidence, py_child, py_journal, py_post, py_cleanup)
COLLECTION = (col_evidence, col_child, col_journal, col_post, col_cleanup)


def _public_functions(module):
    return {
        name
        for name, value in vars(module).items()
        if callable(value)
        and not name.startswith("_")
        and getattr(value, "__module__", None) == module.__name__
        and not isinstance(value, type)
    }


def _run(form_factor, case):
    base = form_factor[0]
    (function,) = [
        vars(module)[case["function"]] for module in form_factor if case["function"] in _public_functions(module)
    ]
    try:
        result = function(**case["input"])
    except base.MigrationEvidenceError as exc:
        return {"error_code": exc.code}
    if isinstance(result, tuple):
        result = list(result)
    return {"result": result}


def test_fixture_format_is_pinned():
    assert FIXTURE["fixture_format"] == 1


def test_fixture_is_the_generator_output():
    spec = importlib.util.spec_from_file_location("r4_04_migration_evidence_vectors_gen", GENERATOR_PATH)
    generator = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(generator)
    assert FIXTURE_PATH.read_bytes() == generator.build().encode("utf-8")


@pytest.mark.parametrize("module", [py_evidence, col_evidence], ids=["python", "collection"])
def test_fixture_lane_table_is_the_pinned_contract_matrix(module):
    assert set(FIXTURE["lanes"]) == set(module.PINNED_CONTROLLER_SHAS) == set(module.ACM_MINOR_CONTRACTS)
    for minor, lane in FIXTURE["lanes"].items():
        assert lane["controller_sha"] == module.PINNED_CONTROLLER_SHAS[minor]
        assert lane["controller_contract"] == module.controller_contract_for_acm_minor(minor)


def test_every_lane_of_a_contract_runs_the_same_vectors():
    # 2026-12-01 amendment criterion 46: 5.0 runs every active_2_17 vector, 2.14-2.16 every legacy one.
    members = {}
    for minor, lane in FIXTURE["lanes"].items():
        members.setdefault(lane["controller_contract"], set()).add(minor)
    assert members == {"legacy_2_12_2_16": {"2.14", "2.15", "2.16"}, "active_2_17": {"2.17", "5.0"}}
    for case in CASES:
        if case["id"].startswith("contract-") and not case["id"].startswith("contract-unknown-"):
            continue  # one case per lane by construction
        lanes = set(case["lanes"])
        for contract_lanes in members.values():
            assert not (lanes & contract_lanes) or contract_lanes <= lanes, case["id"]


def test_shared_constants_are_equal():
    assert py_evidence.ACM_MINOR_CONTRACTS == col_evidence.ACM_MINOR_CONTRACTS
    assert py_evidence.PINNED_CONTROLLER_SHAS == col_evidence.PINNED_CONTROLLER_SHAS
    assert py_evidence.SCHEDULE_TOKENS == col_evidence.SCHEDULE_TOKENS
    assert py_child.STATUS_NAME_FIELDS == col_child.STATUS_NAME_FIELDS
    assert py_child.VELERO_RESTORE_LISTS == col_child.VELERO_RESTORE_LISTS
    assert py_child.FROZEN_CATEGORIES == col_child.FROZEN_CATEGORIES
    assert py_child.PASSIVE_PATCH_CATEGORIES == col_child.PASSIVE_PATCH_CATEGORIES


def test_child_and_journal_modules_raise_the_base_error_class():
    assert py_child.MigrationEvidenceError is py_evidence.MigrationEvidenceError
    assert col_child.MigrationEvidenceError is col_evidence.MigrationEvidenceError
    assert py_journal.MigrationEvidenceError is py_evidence.MigrationEvidenceError
    assert col_journal.MigrationEvidenceError is col_evidence.MigrationEvidenceError
    assert py_post.MigrationEvidenceError is py_evidence.MigrationEvidenceError
    assert col_post.MigrationEvidenceError is col_evidence.MigrationEvidenceError
    assert py_cleanup.MigrationEvidenceError is py_evidence.MigrationEvidenceError
    assert col_cleanup.MigrationEvidenceError is col_evidence.MigrationEvidenceError


@pytest.mark.parametrize("form_factor", [PYTHON, COLLECTION], ids=["python", "collection"])
def test_every_public_function_has_vectors(form_factor):
    names = [_public_functions(module) for module in form_factor]
    assert sum(len(module_names) for module_names in names) == len(set().union(*names))
    assert set().union(*names) == {case["function"] for case in CASES}


@pytest.mark.parametrize("case", CASES, ids=[case["id"] for case in CASES])
def test_case_is_well_formed(case):
    assert set(case) == {"id", "lanes", "source_refs", "function", "input", "expect", "r4_stricter"}
    assert set(case["lanes"]) <= set(FIXTURE["lanes"])
    assert isinstance(case["r4_stricter"], bool)
    assert len(case["expect"]) == 1 and set(case["expect"]) <= {"result", "error_code"}
    for ref in case["source_refs"]:
        assert ref.split(":", 1)[0] in case["lanes"]


@pytest.mark.parametrize("case", CASES, ids=[case["id"] for case in CASES])
def test_both_modules_agree_with_the_vector(case):
    python_outcome = _run(PYTHON, case)
    collection_outcome = _run(COLLECTION, case)
    assert python_outcome == case["expect"]
    assert collection_outcome == python_outcome
