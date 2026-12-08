# SPDX-License-Identifier: MIT
"""#629: the collection's detached-ManagedCluster gate module, driven through fakes only."""

from __future__ import annotations

import importlib
import sys
from types import ModuleType

import pytest


def _import_module_under_test():
    """Import the module without exposing Galaxy collections to the unit lane.

    The same stubbing as ``tests/unit/test_pod_owner_classify.py``: ``get_api_client`` is
    patched per test, and ``strict_read`` is replaced with scripted reads.
    """

    def package(name):
        stub = ModuleType(name)
        stub.__path__ = []
        return stub

    args_common = ModuleType("ansible_collections.kubernetes.core.plugins.module_utils.args_common")
    setattr(args_common, "AUTH_ARG_SPEC", {})
    client = ModuleType("ansible_collections.kubernetes.core.plugins.module_utils.k8s.client")

    def unavailable_get_api_client(**_kwargs):
        raise AssertionError("unit test must patch get_api_client before use")

    setattr(client, "get_api_client", unavailable_get_api_client)
    stubs = {
        "ansible_collections.kubernetes": package("ansible_collections.kubernetes"),
        "ansible_collections.kubernetes.core": package("ansible_collections.kubernetes.core"),
        "ansible_collections.kubernetes.core.plugins": package("ansible_collections.kubernetes.core.plugins"),
        "ansible_collections.kubernetes.core.plugins.module_utils": package(
            "ansible_collections.kubernetes.core.plugins.module_utils"
        ),
        "ansible_collections.kubernetes.core.plugins.module_utils.args_common": args_common,
        "ansible_collections.kubernetes.core.plugins.module_utils.k8s": package(
            "ansible_collections.kubernetes.core.plugins.module_utils.k8s"
        ),
        "ansible_collections.kubernetes.core.plugins.module_utils.k8s.client": client,
    }
    previous = {name: sys.modules.get(name) for name in stubs}
    sys.modules.update(stubs)
    try:
        return importlib.import_module(
            "ansible_collections.tomazb.acm_switchover.plugins.modules.acm_managed_cluster_detachment"
        )
    finally:
        for name, stub in previous.items():
            if stub is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = stub


module = _import_module_under_test()

CONTEXT = "old-hub"
API_SERVER = "https://api.old.example:6443"
HUB = f"hub context '{CONTEXT}' (API server {API_SERVER})"
AVAILABLE = "ManagedClusterConditionAvailable"
CLIENT = object()


def _mc(name, available="Unknown", *, deleting=False, lease=None):
    item: dict = {"metadata": {"name": name, "uid": f"uid-{name}"}}
    if deleting:
        item["metadata"]["deletionTimestamp"] = "2026-12-08T10:00:00Z"
    if lease is not None:
        item["spec"] = {"leaseDurationSeconds": lease}
    if available is not None:
        item["status"] = {"conditions": [{"type": AVAILABLE, "status": available}]}
    return item


def _ok(*items):
    return ("ok", list(items), "7")


ERROR: tuple = ("error", [], None)
NOT_SERVED: tuple = ("kind_not_served", [], None)


class _Reads:
    """Scripted strict reads; the last one repeats."""

    def __init__(self, *outcomes):
        self.outcomes = list(outcomes)
        self.calls = []

    def __call__(self, client, **kwargs):
        assert client is CLIENT
        self.calls.append(kwargs)
        return self.outcomes.pop(0) if len(self.outcomes) > 1 else self.outcomes[0]


class _Clock:
    def __init__(self):
        self.now = 1000.0
        self.sleeps = []

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


def _never_sleep(_seconds):
    raise AssertionError("this path must never wait")


def _evaluate(monkeypatch, reads, *, wait=False, clock=None, client=CLIENT):
    monkeypatch.setattr(module, "strict_read", reads)
    clock = clock or _Clock()
    return module.evaluate(
        client,
        context=CONTEXT,
        api_server=API_SERVER,
        wait=wait,
        poll_interval=15,
        sleep=clock.sleep if wait else _never_sleep,
        monotonic=clock.monotonic,
    )


@pytest.mark.parametrize(
    "cluster, state, text",
    [
        (_mc("spoke-a", "True"), "connected_true", "Available=True, still connected to this hub: spoke-a"),
        (_mc("spoke-a", "False"), "connected_false", "Available=False, its agent still reports to this hub: spoke-a"),
        (_mc("spoke-a", None), "never_joined", "no Available condition, never joined this hub"),
    ],
    ids=["available-true", "available-false", "no-condition"],
)
def test_a_cluster_that_is_not_unknown_refuses(monkeypatch, cluster, state, text):
    reads = _Reads(_ok(_mc("local-cluster", "True"), _mc("spoke-ok"), cluster))

    result = _evaluate(monkeypatch, reads)

    assert len(reads.calls) == 1
    assert result["passed"] is False
    assert result["reason"] == "managed_clusters_not_detached"
    assert result["clusters"] == [{"name": "spoke-a", "state": state}, {"name": "spoke-ok", "state": "detached"}]
    assert result["message"].startswith(f"Decommission refused on {HUB}. Nothing was deleted.")
    assert text in result["message"]
    assert "Step 14.3" in result["message"]
    assert result["waited"] is False


@pytest.mark.parametrize(
    "outcome",
    [ERROR, ("not_found", [], None), _ok({"metadata": {"name": ""}}), _ok(_mc("a", "maybe")), _ok("not-a-mapping")],
    ids=["error", "not-found", "nameless", "unknown-status", "non-mapping"],
)
def test_an_unreadable_or_malformed_inventory_refuses(monkeypatch, outcome):
    result = _evaluate(monkeypatch, _Reads(outcome))

    assert result["passed"] is False
    assert result["reason"] == "managed_cluster_inventory_unverifiable"
    assert result["clusters"] == []
    assert f"Decommission refused on {HUB}. Nothing was deleted." in result["message"]


def test_no_api_client_is_an_unverifiable_inventory(monkeypatch):
    reads = _Reads(_ok())
    result = _evaluate(monkeypatch, reads, client=None)

    assert result["reason"] == "managed_cluster_inventory_unverifiable"
    assert reads.calls == []


def test_the_read_is_a_strict_list_of_managed_clusters(monkeypatch):
    reads = _Reads(_ok())
    _evaluate(monkeypatch, reads)
    assert reads.calls == [
        {
            "read_mode": "list",
            "api_version": "cluster.open-cluster-management.io/v1",
            "kind": "ManagedCluster",
            "resource_name": "managedclusters",
        }
    ]


@pytest.mark.parametrize(
    "outcome",
    [
        _ok(_mc("spoke-a"), _mc("spoke-b")),
        _ok(_mc("local-cluster", "True"), _mc("spoke-a")),
        _ok(_mc("local-cluster", "True")),
        _ok(_mc("spoke-a", "True", deleting=True), _mc("spoke-b")),
        NOT_SERVED,
    ],
    ids=["all-unknown", "local-cluster-true-ignored", "only-local-cluster", "already-deleting", "kind-not-served"],
)
def test_these_pass(monkeypatch, outcome):
    result = _evaluate(monkeypatch, _Reads(outcome))

    assert result["passed"] is True
    assert result["reason"] == ""
    assert result["message"] == ""


def test_the_result_names_the_hub_and_the_counts(monkeypatch):
    result = _evaluate(monkeypatch, _Reads(_ok(_mc("spoke-a"), _mc("spoke-b", "True", deleting=True))))

    assert result["hub"] == {"context": CONTEXT, "api_server": API_SERVER}
    assert result["hub_text"] == HUB
    assert result["counts"] == {
        "detached": 1,
        "deleting": 1,
        "connected_true": 0,
        "connected_false": 0,
        "never_joined": 0,
    }
    assert result["counts_text"] == (
        "2 ManagedCluster(s) judged (local-cluster excluded): 1 Available=Unknown, 1 already deleting"
    )


def test_the_hub_never_shows_userinfo_or_a_query(monkeypatch):
    monkeypatch.setattr(module, "strict_read", _Reads(_ok()))
    result = module.evaluate(
        CLIENT,
        context=CONTEXT,
        api_server="https://user:secret@api.old.example:6443/?token=abc#frag",
        wait=False,
        poll_interval=15,
        sleep=_never_sleep,
    )
    assert result["hub"]["api_server"] == API_SERVER + "/"
    assert "secret" not in result["hub_text"] and "token" not in result["hub_text"]


# ------------------------------------------------------------------------------- the wait


def test_a_cluster_that_turns_unknown_during_the_wait_passes(monkeypatch):
    clock = _Clock()
    reads = _Reads(_ok(_mc("spoke-a", "True")), _ok(_mc("spoke-a", "True")), _ok(_mc("spoke-a")))

    result = _evaluate(monkeypatch, reads, wait=True, clock=clock)

    assert result["passed"] is True
    assert result["waited"] is True
    assert clock.sleeps == [15, 15]
    assert len(result["progress"]) == 2


def test_one_that_never_does_is_refused_at_the_lease_bound(monkeypatch):
    clock = _Clock()
    reads = _Reads(_ok(_mc("spoke-a", "True", lease=30), _mc("spoke-b", "False", lease=90)))

    result = _evaluate(monkeypatch, reads, wait=True, clock=clock)

    bound = 5 * 90 + 60
    assert result["passed"] is False
    assert result["reason"] == "managed_clusters_not_detached"
    assert result["wait_bound_seconds"] == bound
    assert sum(clock.sleeps) == pytest.approx(bound)
    assert max(clock.sleeps) == 15
    assert f"They did not all become Available=Unknown within {bound} s." in result["message"]


@pytest.mark.parametrize("lease", [0, -5, "60s", True, None])
def test_a_missing_zero_or_non_integer_lease_counts_as_sixty(monkeypatch, lease):
    clock = _Clock()
    result = _evaluate(monkeypatch, _Reads(_ok(_mc("spoke-a", "True", lease=lease))), wait=True, clock=clock)
    assert result["wait_bound_seconds"] == 360
    assert sum(clock.sleeps) == pytest.approx(360)


def test_an_unreadable_read_during_the_wait_refuses_at_once(monkeypatch):
    clock = _Clock()
    reads = _Reads(_ok(_mc("spoke-a", "True")), ERROR)

    result = _evaluate(monkeypatch, reads, wait=True, clock=clock)

    assert result["reason"] == "managed_cluster_inventory_unverifiable"
    assert clock.sleeps == [15]


def test_without_the_wait_it_reads_once_and_refuses(monkeypatch):
    reads = _Reads(_ok(_mc("spoke-a", "True")), _ok(_mc("spoke-a")))

    result = _evaluate(monkeypatch, reads, wait=False)

    assert result["passed"] is False
    assert len(reads.calls) == 1
    assert result["waited"] is False


def test_an_unreadable_first_read_never_waits(monkeypatch):
    result = _evaluate(monkeypatch, _Reads(ERROR), wait=True, clock=_Clock())
    assert result["waited"] is False


# ---------------------------------------------------------------------- the API server name

KUBECONFIG = """
apiVersion: v1
kind: Config
clusters:
- {name: old, cluster: {server: 'https://api.old.example:6443'}}
- {name: new, cluster: {server: 'https://api.new.example:6443'}}
contexts:
- {name: old-hub, context: {cluster: old, user: admin}}
- {name: new-hub, context: {cluster: new, user: admin}}
current-context: new-hub
users:
- {name: admin, user: {token: not-shown}}
"""


def test_the_api_server_comes_from_the_named_context(tmp_path):
    path = tmp_path / "kubeconfig"
    path.write_text(KUBECONFIG)
    assert module.hub_api_server(str(path), "old-hub") == "https://api.old.example:6443"
    assert module.hub_api_server(str(path), None) == "https://api.new.example:6443"


@pytest.mark.parametrize("context", ["missing-context"])
def test_an_unknown_context_names_no_server(tmp_path, context):
    path = tmp_path / "kubeconfig"
    path.write_text(KUBECONFIG)
    assert module.hub_api_server(str(path), context) is None


def test_no_or_unreadable_kubeconfig_names_no_server(tmp_path):
    assert module.hub_api_server(None, "old-hub") is None
    assert module.hub_api_server("", "old-hub") is None
    assert module.hub_api_server(str(tmp_path / "absent"), "old-hub") is None


# ------------------------------------------------------------------------------ run_module


class _Module:
    def __init__(self, **params):
        self.params = {"wait": False, "poll_interval": 15.0, "kubeconfig": None, "context": CONTEXT, **params}
        self.exited = None
        self.failed = None

    def exit_json(self, **kwargs):
        self.exited = kwargs

    def fail_json(self, **kwargs):
        self.failed = kwargs


@pytest.mark.parametrize("interval", [0, -1])
def test_a_non_positive_poll_interval_fails(interval):
    fake = _Module(poll_interval=interval)
    module.run_module(fake)
    assert fake.failed["msg"] == "poll_interval must be greater than zero"
    assert fake.exited is None


def test_a_client_that_cannot_be_built_is_an_unverifiable_inventory(monkeypatch):
    def broken(**_params):
        raise RuntimeError("no config")

    monkeypatch.setattr(module, "get_api_client", broken)
    fake = _Module()

    module.run_module(fake)

    assert fake.exited["changed"] is False
    assert fake.exited["passed"] is False
    assert fake.exited["reason"] == "managed_cluster_inventory_unverifiable"


def test_run_module_never_reports_a_change(monkeypatch):
    monkeypatch.setattr(module, "get_api_client", lambda **_params: CLIENT)
    monkeypatch.setattr(module, "strict_read", _Reads(_ok(_mc("spoke-a"))))
    fake = _Module()

    module.run_module(fake)

    assert fake.exited["changed"] is False
    assert fake.exited["passed"] is True
