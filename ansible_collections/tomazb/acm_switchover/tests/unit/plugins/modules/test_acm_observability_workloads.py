# SPDX-License-Identifier: MIT
"""#599: acm_observability_workloads turns two strict reads into one verdict for the caller's `until`."""

from __future__ import annotations

import json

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


def _serve(monkeypatch, module, deployment, statefulset):
    """Answer each strict read; an int stands for an existing workload with that many replicas."""
    outcomes = {"deployments": deployment, "statefulsets": statefulset}
    reads = []

    def strict_read(_client, *, resource_name, **request):
        reads.append((resource_name, request))
        outcome = outcomes[resource_name]
        if isinstance(outcome, str):
            return outcome, [], None
        return "ok", [{"spec": {} if outcome is None else {"replicas": outcome}}], "7"

    monkeypatch.setattr(module, "strict_read", strict_read)
    return reads


@pytest.mark.parametrize(
    ("deployment", "statefulset", "status", "missing", "unreadable", "replicas"),
    [
        (2, 0, "ok", [], [], {"observatorium-api": 2, "thanos-compact": 0}),
        (None, 1, "ok", [], [], {"observatorium-api": 0, "thanos-compact": 1}),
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
    reads = _serve(monkeypatch, module, deployment, statefulset)

    result = module.read_workloads(object())

    assert result == {"read_status": status, "missing": missing, "unreadable": unreadable, "replicas": replicas}
    assert [resource for resource, _request in reads] == ["deployments", "statefulsets"]
    for resource, request in reads:
        assert request["read_mode"] == "get" and request["api_version"] == "apps/v1"
        assert (request["namespace"], request["name"]) == (OBSERVABILITY_NAMESPACE, NAMES[resource])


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
