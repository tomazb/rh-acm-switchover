# SPDX-License-Identifier: MIT
"""#599: acm_observability_workloads turns two strict reads into one verdict for the caller's `until`."""

from __future__ import annotations

import json
from typing import Any

import pytest

from ansible_collections.tomazb.acm_switchover.plugins.module_utils.constants import OBSERVABILITY_NAMESPACE
from ansible_collections.tomazb.acm_switchover.tests.unit.plugins.modules.test_k8s_auth_env_module_refusal import (
    HUB,
    _import,
)

NAMES = {"deployments": "observability-observatorium-api", "statefulsets": "observability-thanos-compact"}


@pytest.fixture
def module():
    return _import("acm_observability_workloads")


KINDS = {"deployments": "Deployment", "statefulsets": "StatefulSet"}
LABELS = {"deployments": "observatorium-api", "statefulsets": "thanos-compact"}


def _workload(resource_name, desired, /, **status):
    """A workload with every one of its replicas updated and ready, except where ``status`` says otherwise."""
    counts = {key: desired for key in ("replicas", "updatedReplicas", "availableReplicas", "readyReplicas")}
    return {
        "apiVersion": "apps/v1",
        "kind": KINDS[resource_name],
        "metadata": {"name": NAMES[resource_name], "namespace": OBSERVABILITY_NAMESPACE, "generation": 3},
        "spec": {"replicas": desired},
        "status": {"observedGeneration": 3, **counts, **status},
    }


def _read(monkeypatch, module, deployment, statefulset):
    """Answer each strict read: a status text, a replica count of a ready workload, or an object."""
    outcomes = {"deployments": deployment, "statefulsets": statefulset}
    reads = []

    def strict_read(_client, *, resource_name, **request):
        reads.append((resource_name, request))
        outcome = outcomes[resource_name]
        if isinstance(outcome, str):
            return outcome, [], None
        return "ok", [outcome if isinstance(outcome, dict) else _workload(resource_name, outcome)], "7"

    monkeypatch.setattr(module, "strict_read", strict_read)
    return module.read_workloads(object()), reads


@pytest.mark.parametrize(
    ("deployment", "statefulset", "status", "missing", "unreadable", "replicas"),
    [
        (2, 0, "ok", [], [], {"observatorium-api": 2, "thanos-compact": 0}),
        ("not_found", 1, "not_found", ["observatorium-api"], [], {"thanos-compact": 1}),
        ("not_found", "not_found", "not_found", ["observatorium-api", "thanos-compact"], [], {}),
        # An error outranks a missing workload: the caller must stop, not retry.
        ("not_found", "error", "error", ["observatorium-api"], ["thanos-compact"], {}),
        ("error", "not_found", "error", ["thanos-compact"], ["observatorium-api"], {}),
        ("kind_not_served", 1, "error", [], ["observatorium-api"], {"thanos-compact": 1}),
        (2, "kind_not_served", "error", [], ["thanos-compact"], {"observatorium-api": 2}),
    ],
)
def test_one_pass_reads_both_and_gives_one_verdict(
    monkeypatch, module, deployment, statefulset, status, missing, unreadable, replicas
):
    result, reads = _read(monkeypatch, module, deployment, statefulset)

    assert (result["read_status"], result["missing"], result["unreadable"]) == (status, missing, unreadable)
    assert result["replicas"] == result["ready_replicas"] == replicas
    assert result["not_ready"] == [label for label, count in replicas.items() if count == 0]
    assert [resource for resource, _request in reads] == ["deployments", "statefulsets"]
    for resource, request in reads:
        assert request["read_mode"] == "get" and request["api_version"] == "apps/v1"
        assert (request["namespace"], request["name"]) == (OBSERVABILITY_NAMESPACE, NAMES[resource])


INVALID: dict[str, dict[str, Any]] = {
    "another-name": {"metadata": {"name": "other", "namespace": OBSERVABILITY_NAMESPACE}},
    "another-namespace": {},
    "no-name": {"metadata": {"namespace": OBSERVABILITY_NAMESPACE}},
    "no-metadata": {"metadata": None},
    "another-group": {"apiVersion": "secret.example.com/v1"},
    "another-version": {"apiVersion": "apps/v1beta1"},
    "another-kind": {"kind": "DaemonSet"},
    "no-spec": {"spec": None},
    "spec-is-text": {"spec": "secret-value"},
    "replicas-missing": {"spec": {}},
    "replicas-null": {"spec": {"replicas": None}},
    "replicas-text": {"spec": {"replicas": "secret-value"}},
    "replicas-number-as-text": {"spec": {"replicas": "2"}},
    "replicas-boolean": {"spec": {"replicas": True}},
    "replicas-negative": {"spec": {"replicas": -1}},
    "replicas-fraction": {"spec": {"replicas": 1.0}},
    "replicas-structure": {"spec": {"replicas": {"secret-value": 1}}},
}


@pytest.mark.parametrize("resource_name", KINDS)
@pytest.mark.parametrize("case", INVALID)
def test_an_invalid_reply_is_unreadable_and_nothing_of_it_is_returned(monkeypatch, module, case, resource_name):
    reply = {**_workload(resource_name, 1), **INVALID[case]}
    if case == "another-namespace":
        reply["metadata"] = {"name": NAMES[resource_name], "namespace": "other"}
    answers = {"deployments": 1, "statefulsets": 1, resource_name: reply}

    result, _reads = _read(monkeypatch, module, answers["deployments"], answers["statefulsets"])

    label = LABELS[resource_name]
    assert result["read_status"] == "error" and result["unreadable"] == [label]
    assert label not in {**result["replicas"], **result["ready_replicas"]}
    assert result["missing"] == result["not_ready"] == []
    assert "secret" not in json.dumps(result)


@pytest.mark.parametrize("field", ["apiVersion", "kind"])
def test_a_reply_without_its_type_is_accepted(monkeypatch, module, field):
    reply = _workload("deployments", 1)
    del reply[field]

    assert _read(monkeypatch, module, reply, 1)[0]["read_status"] == "ok"


@pytest.mark.parametrize(
    ("status", "api_ready", "compact_ready"),
    [
        ({}, True, True),
        ({"readyReplicas": 3}, True, True),
        ({"readyReplicas": 1}, False, False),
        ({"readyReplicas": 0}, False, False),
        ({"readyReplicas": None}, False, False),
        ({"readyReplicas": "2"}, False, False),
        ({"readyReplicas": True}, False, False),
        ({"observedGeneration": 2}, False, False),
        ({"observedGeneration": None}, False, False),
        # Only the restarted Deployment must have finished its rollout.
        ({"updatedReplicas": 1}, False, True),
        ({"availableReplicas": 1}, False, True),
        ({"replicas": 3}, False, True),
        ({"unavailableReplicas": 1}, False, True),
    ],
)
def test_ready_means_every_desired_replica_of_the_current_generation(
    monkeypatch, module, status, api_ready, compact_ready
):
    result, _reads = _read(
        monkeypatch, module, _workload("deployments", 2, **status), _workload("statefulsets", 2, **status)
    )

    ready = {"observatorium-api": api_ready, "thanos-compact": compact_ready}
    assert result["not_ready"] == [label for label, expected in ready.items() if not expected]
    assert all(isinstance(count, int) and not isinstance(count, bool) for count in result["ready_replicas"].values())


def test_a_reply_without_a_generation_is_not_ready(monkeypatch, module):
    reply = _workload("statefulsets", 1)
    del reply["metadata"]["generation"]

    assert _read(monkeypatch, module, 1, reply)[0]["not_ready"] == ["thanos-compact"]


@pytest.mark.parametrize("status", [None, "Ready", []])
def test_a_reply_without_a_usable_status_is_not_ready(monkeypatch, module, status):
    reply = {**_workload("statefulsets", 1), "status": status}

    result, _reads = _read(monkeypatch, module, 1, reply)

    assert result["read_status"] == "ok"
    assert result["not_ready"] == ["thanos-compact"] and result["ready_replicas"]["thanos-compact"] == 0


def test_a_client_that_cannot_be_built_is_a_failed_read_that_quotes_nothing(monkeypatch, module):
    class Module:
        params = dict(HUB)

        def exit_json(self, **kwargs):
            self.result = kwargs

    def get_api_client(**_kwargs):
        raise RuntimeError("token: secret-from-the-kubeconfig")

    monkeypatch.setattr(module, "get_api_client", get_api_client)
    fake = Module()
    module.run_module(fake)

    assert fake.result["read_status"] == "error"
    assert fake.result["unreadable"] == ["observatorium-api", "thanos-compact"]
    assert "secret" not in json.dumps(fake.result)
