"""Parity contract: the thanos-object-storage Secret preflight check (#432).

Python's ObservabilityPrereqValidator and the collection's
roles/preflight/tasks/validate_observability_secret.yml share no code. This test runs the
Python validator on a mock client and renders the collection task file with Ansible's own
templar over the same cases, feeding it the fact the strict-read seam publishes. Both must
agree on pass or fail, criticality and message, and both must record nothing when the
secondary hub has no observability namespace. The skip flag changes neither (decision 1A).
"""

from pathlib import Path
from unittest.mock import Mock

import pytest
import yaml
from ansible.parsing.dataloader import DataLoader
from ansible.template import Templar
from kubernetes.client.rest import ApiException

from ansible_collections.tomazb.acm_switchover.plugins.module_utils import constants as col_constants
from modules.preflight.namespace_validators import ObservabilityPrereqValidator
from modules.preflight.reporter import ValidationReporter

try:  # ansible-core 2.19+ templates only strings marked as trusted.
    from ansible.template import trust_as_template
except ImportError:  # pragma: no cover - ansible-core < 2.19

    def trust_as_template(value):
        return value


TASK_FILE = (
    Path(__file__).resolve().parents[2]
    / "ansible_collections/tomazb/acm_switchover/roles/preflight/tasks/validate_observability_secret.yml"
)
PYTHON_CHECK = "Observability object storage secret"
RESULT_ID = "preflight-observability-object-storage-secret"
RECORD_TASK = "Record the secondary hub Observability object-storage Secret check"
WITH_NAMESPACE = ["open-cluster-management", "open-cluster-management-backup", col_constants.OBSERVABILITY_NAMESPACE]
WITHOUT_NAMESPACE = WITH_NAMESPACE[:2]


def _tasks():
    return yaml.safe_load(TASK_FILE.read_text(encoding="utf-8"))


def _read_task():
    (task,) = [t for t in _tasks() if str(t.get("ansible.builtin.include_tasks", "")).endswith("strict_read.yml")]
    return task


def _render_collection(namespaces, read_fact, skip_flag):
    """Evaluate the read and record tasks' conditions, then the record task; return its result or None."""
    variables = {
        "acm_secondary_namespace_names": namespaces,
        "acm_switchover_features": {"skip_observability_checks": skip_flag},
        "acm_switchover_validation_results": [],
        "_acm_preflight_observability_secret_read": read_fact,
    }
    (record,) = [t for t in _tasks() if t.get("name") == RECORD_TASK]

    def truth(task):
        templar = Templar(loader=DataLoader(), variables=variables)
        when = task.get("when", [])
        conditions = when if isinstance(when, list) else [when]
        return all(templar.template(trust_as_template("{{ (%s) | bool }}" % c)) is True for c in conditions)

    reads, records = truth(_read_task()), truth(record)
    assert reads == records, "the read and its record task must share one applicability condition"
    if not records:
        return None
    for name, expression in (record.get("vars") or {}).items():
        templar = Templar(loader=DataLoader(), variables=variables)
        variables[name] = templar.template(trust_as_template(expression)) if isinstance(expression, str) else expression
    templar = Templar(loader=DataLoader(), variables=variables)
    rendered = templar.template(
        trust_as_template(record["ansible.builtin.set_fact"]["acm_switchover_validation_results"])
    )
    (result,) = list(rendered)
    return dict(result)


def _python_result(namespace_present, secret):
    reporter = ValidationReporter()
    client = Mock()
    client.namespace_exists.return_value = namespace_present
    if isinstance(secret, Exception):
        client.secret_exists.side_effect = secret
    else:
        client.secret_exists.return_value = secret
    ObservabilityPrereqValidator(reporter).run(client)
    results = [r for r in reporter.results if r["check"] == PYTHON_CHECK]
    assert len(results) <= 1
    return results[0] if results else None


CASES = [
    pytest.param(True, True, {"read_status": "ok", "resources": [], "resource_version": "7"}, id="present"),
    pytest.param(True, False, {"read_status": "not_found", "resources": [], "resource_version": None}, id="absent"),
    pytest.param(
        True,
        ApiException(status=403, reason="Forbidden"),
        {"read_status": "error", "resources": [], "resource_version": None},
        id="unreadable",
    ),
    pytest.param(False, None, {}, id="namespace-absent"),
]


@pytest.mark.parametrize("skip_flag", [False, True], ids=["flag-off", "flag-on"])
@pytest.mark.parametrize(("namespace_present", "secret", "read_fact"), CASES)
def test_both_form_factors_reach_the_same_secret_result(namespace_present, secret, read_fact, skip_flag):
    python = _python_result(namespace_present, secret)
    collection = _render_collection(WITH_NAMESPACE if namespace_present else WITHOUT_NAMESPACE, read_fact, skip_flag)

    if python is None:
        assert collection is None
        return
    assert collection is not None
    assert collection["id"] == RESULT_ID
    assert (collection["status"] == "pass") is python["passed"]
    assert (collection["severity"] == "critical") is python["critical"] is True
    assert collection["message"] == python["message"]


@pytest.mark.parametrize(
    ("read_fact", "detail"),
    [
        ({"read_status": "kind_not_served", "resources": [], "resource_version": None}, "kind_not_served"),
        ({"read_status": None}, "error"),
        ({"resources": []}, "error"),
        ({}, "error"),
        ({"read_status": "OK"}, "error"),
        ({"read_status": ["ok"]}, "error"),
        ("ok", "error"),
    ],
    ids=[
        "kind-not-served",
        "status-none",
        "status-missing",
        "never-read",
        "unknown-status",
        "list-valued-status",
        "not-a-mapping",
    ],
)
def test_a_read_that_proves_neither_is_an_error(read_fact, detail):
    result = _render_collection(WITH_NAMESPACE, read_fact, False)
    assert result["status"] == "error"
    assert result["severity"] == "critical"
    assert result["message"] == "thanos-object-storage could not be read on secondary hub"
    assert result["details"]["read_status"] == detail


@pytest.mark.parametrize(
    ("read_status", "status", "action"),
    [
        ("ok", "pass", None),
        (
            "not_found",
            "fail",
            "Create the thanos-object-storage Secret in the open-cluster-management-observability namespace "
            "on the secondary hub and re-run preflight",
        ),
        (
            "error",
            "error",
            "Check secondary hub API access and that the run identity may get Secrets in the "
            "open-cluster-management-observability namespace, then re-run preflight",
        ),
    ],
)
def test_collection_result_details_and_recommended_action(read_status, status, action):
    result = _render_collection(WITH_NAMESPACE, {"read_status": read_status, "resources": []}, False)
    assert result["status"] == status
    assert result["details"] == {
        "namespace": col_constants.OBSERVABILITY_NAMESPACE,
        "secret": col_constants.THANOS_OBJECT_STORAGE_SECRET,
        "read_status": read_status,
    }
    assert result["recommended_action"] == action


def test_the_read_names_the_shared_secret_and_withholds_its_content():
    task = _read_task()
    read = task["vars"]["_acm_read"]
    assert read["namespace"] == col_constants.OBSERVABILITY_NAMESPACE
    assert read["name"] == col_constants.THANOS_OBJECT_STORAGE_SECRET
    assert read["return_resources"] is False
    assert task["vars"]["_acm_read_fact"] == "_acm_preflight_observability_secret_read"
