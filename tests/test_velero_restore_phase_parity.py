"""Parity contract: the Velero Restore phase sets of the activation completion wait (#423).

The shared fixture records the reviewed upstream ``restore_types.go`` and the class each phase
gets. Python and the collection each keep their own pending set and their own Completed-only
child check; these tests fail when either copy drifts from the fixture.
"""

import json
from pathlib import Path

import pytest

from ansible_collections.tomazb.acm_switchover.plugins.module_utils import migration_activation as col_activation
from ansible_collections.tomazb.acm_switchover.plugins.module_utils import migration_child_evidence as col_child
from ansible_collections.tomazb.acm_switchover.plugins.module_utils import migration_evidence as col_evidence
from lib import migration_child_evidence as py_child
from lib import migration_evidence as py_evidence
from modules import activation as py_activation

FIXTURE = Path(__file__).resolve().parent / "fixtures/velero_restore_phases.json"
CLASSES = {"pending", "completed", "refused"}
FORMS = [
    pytest.param(py_child, py_evidence, id="python"),
    pytest.param(col_child, col_evidence, id="collection"),
]


def _phases():
    return json.loads(FIXTURE.read_text(encoding="utf-8"))["phases"]


def _child(phase):
    return {
        "metadata": {
            "name": "restore-child",
            "namespace": "open-cluster-management-backup",
            "uid": "child-uid",
            "ownerReferences": [
                {
                    "apiVersion": "cluster.open-cluster-management.io/v1beta1",
                    "kind": "Restore",
                    "name": "restore-acm",
                    "uid": "acm-uid",
                    "controller": True,
                }
            ],
        },
        "spec": {"backupName": "acm-managed-clusters-schedule-20261208000000"},
        "status": {"phase": phase},
    }


def test_fixture_records_ten_upstream_phases_once():
    fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))
    phases = [entry["phase"] for entry in fixture["phases"]]
    assert len(phases) == 10 and len(set(phases)) == 10
    assert {entry["class"] for entry in fixture["phases"]} == CLASSES
    assert [entry["phase"] for entry in fixture["phases"] if entry["class"] == "completed"] == ["Completed"]
    assert fixture["source"]["tag"] == "v1.18.4"


@pytest.mark.parametrize("owner", [py_activation, col_activation], ids=["python", "collection"])
def test_pending_set_is_the_unset_phase_plus_every_non_terminal_phase(owner):
    pending = tuple(entry["phase"] for entry in _phases() if entry["class"] == "pending")
    assert owner._VELERO_PENDING_PHASES == ("",) + pending


@pytest.mark.parametrize(("child", "evidence"), FORMS)
@pytest.mark.parametrize("entry", _phases(), ids=lambda entry: entry["phase"])
def test_only_completed_is_proof(child, evidence, entry):
    def record():
        return child._child_entry(
            _child(entry["phase"]), "open-cluster-management-backup", "restore-acm", "acm-uid", None
        )

    if entry["class"] == "completed":
        assert record()["phase"] == "Completed"
    else:
        with pytest.raises(evidence.MigrationEvidenceError) as raised:
            record()
        assert raised.value.code == "velero_restore_not_completed"
