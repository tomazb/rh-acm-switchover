# SPDX-License-Identifier: MIT
"""#629: the collection's detached-ManagedCluster gate module, driven through fakes only."""

from __future__ import annotations

import importlib
import json
from types import SimpleNamespace

import pytest
import urllib3
from kubernetes.client import ApiClient, Configuration
from kubernetes.dynamic import DynamicClient
from kubernetes.dynamic.resource import Resource

module = importlib.import_module(
    "ansible_collections.tomazb.acm_switchover.plugins.modules.acm_managed_cluster_detachment"
)

CONTEXT = "old-hub"
API_SERVER = "https://api.old.example:6443"
HUB = f"hub context '{CONTEXT}' (API server {API_SERVER})"
AVAILABLE = "ManagedClusterConditionAvailable"
CLIENT = object()


def _mc(name, available="Unknown", *, deleting=False, lease=None):
    item: dict = {"metadata": {"name": name, "uid": f"uid-{name}", "resourceVersion": "3"}}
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
NOT_FOUND: tuple = ("not_found", [], None)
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


def _evaluate(monkeypatch, reads, *, wait=False, clock=None, client=CLIENT, records=False, api_server=API_SERVER):
    monkeypatch.setattr(module, "strict_read", reads)
    clock = clock or _Clock()
    return module.evaluate(
        client,
        context=CONTEXT,
        api_server=api_server,
        wait=wait,
        poll_interval=15,
        teardown_records_present=records,
        sleep=clock.sleep if wait else _never_sleep,
        monotonic=clock.monotonic,
    )


# --------------------------------------------------------------------------- the gate


@pytest.mark.parametrize(
    "cluster, state, text",
    [
        (_mc("spoke-a", "True"), "connected_true", "Available=True, still connected to this hub: spoke-a"),
        (_mc("spoke-a", "False"), "connected_false", "Available=False, its agent still reports to this hub: spoke-a"),
        (
            _mc("spoke-a", None),
            "never_joined",
            "no ManagedClusterConditionAvailable condition, so this hub cannot show them detached",
        ),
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
    [ERROR, NOT_FOUND, _ok({"metadata": {"name": ""}}), _ok(_mc("a", "maybe")), _ok("not-a-mapping")],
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
    ],
    ids=["all-unknown", "local-cluster-true-ignored", "only-local-cluster", "already-deleting"],
)
def test_these_pass(monkeypatch, outcome):
    result = _evaluate(monkeypatch, _Reads(outcome))

    assert result["passed"] is True
    assert result["reason"] == ""
    assert result["message"] == ""


def test_an_unserved_kind_passes_only_with_a_managed_cluster_teardown_record(monkeypatch):
    # M5: without a record an unserved kind is no evidence that this hub's clusters are gone.
    refused = _evaluate(monkeypatch, _Reads(NOT_SERVED), records=False)
    passed = _evaluate(monkeypatch, _Reads(NOT_SERVED), records=True)

    assert refused["passed"] is False
    assert refused["reason"] == "managed_cluster_inventory_unverifiable"
    assert passed["passed"] is True
    assert passed["clusters"] == []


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


def test_the_hub_never_shows_userinfo_a_path_or_a_query(monkeypatch):
    result = _evaluate(
        monkeypatch, _Reads(_ok()), api_server="https://user:secret@api.old.example:6443/token-path/?token=abc#frag"
    )
    assert result["hub"]["api_server"] == API_SERVER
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


def test_a_read_that_ends_past_the_bound_still_counts_when_every_cluster_is_unknown(monkeypatch):
    clock = _Clock()
    start = clock.now
    reads = _Reads(
        _ok(_mc("spoke-a", "True", lease=30)),
        _ok(_mc("spoke-a", "True", lease=30)),
        _ok(_mc("spoke-a", lease=30)),
    )

    def slow_after_the_first(client, **kwargs):
        # The first read fixes the bound at 5 * 30 + 60 = 210 s. Each later read takes
        # 100 s, as on a slow API server, so the third one ends 15 + 100 + 15 + 100 = 230 s
        # in, past the bound, and its Unknown answer is the one the wait stands on.
        if reads.calls:
            clock.now += 100
        return reads(client, **kwargs)

    result = _evaluate(monkeypatch, slow_after_the_first, wait=True, clock=clock)

    assert result["passed"] is True
    assert result["waited"] is True
    assert result["wait_bound_seconds"] == 210
    assert clock.now - start == pytest.approx(230)
    assert len(reads.calls) == 3


def test_a_read_that_ends_past_the_bound_still_pending_is_the_last_one(monkeypatch):
    clock = _Clock()
    start = clock.now
    reads = _Reads(_ok(_mc("spoke-a", "True", lease=30)))

    def slow_third_read(client, **kwargs):
        # The bound is 5 * 30 + 60 = 210 s. The third read starts 30 s in and takes 200 s,
        # so it ends 230 s in, past the bound, still connected. No read starts after it.
        if len(reads.calls) == 2:
            clock.now += 200
        return reads(client, **kwargs)

    result = _evaluate(monkeypatch, slow_third_read, wait=True, clock=clock)

    assert result["passed"] is False
    assert result["reason"] == "managed_clusters_not_detached"
    assert clock.sleeps == [15, 15]
    assert clock.now - start == pytest.approx(230)
    assert len(reads.calls) == 3
    assert "They did not all become Available=Unknown within 210 s." in result["message"]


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


def test_the_bound_is_capped_at_1800_seconds_and_refuses_there(monkeypatch):
    clock = _Clock()
    result = _evaluate(monkeypatch, _Reads(_ok(_mc("spoke-a", "True", lease=3600))), wait=True, clock=clock)

    assert result["wait_bound_seconds"] == 1800
    assert sum(clock.sleeps) == pytest.approx(1800)
    assert "within 1800 s" in result["message"]


def test_the_bound_is_fixed_at_the_first_read(monkeypatch):
    clock = _Clock()
    reads = _Reads(_ok(_mc("spoke-a", "True", lease=30)), _ok(_mc("spoke-a", "True", lease=600)))

    result = _evaluate(monkeypatch, reads, wait=True, clock=clock)

    assert result["wait_bound_seconds"] == 210
    assert sum(clock.sleeps) == pytest.approx(210)
    assert "within 210 s" in result["message"]


@pytest.mark.parametrize(
    "outcome",
    [_ok(_mc("spoke-a", None)), _ok(_mc("spoke-a", "True"), _mc("spoke-b", None))],
    ids=["never-joined-alone", "never-joined-beside-true"],
)
def test_a_never_joined_cluster_refuses_at_once_without_waiting(monkeypatch, outcome):
    reads = _Reads(outcome)

    result = _evaluate(monkeypatch, reads, wait=True, clock=SimpleNamespace(sleep=_never_sleep, monotonic=lambda: 0))

    assert result["reason"] == "managed_clusters_not_detached"
    assert result["waited"] is False
    assert len(reads.calls) == 1
    assert "within" not in result["message"]


def test_a_blocker_that_cannot_detach_during_the_wait_stops_it_at_once(monkeypatch):
    clock = _Clock()
    reads = _Reads(
        _ok(_mc("spoke-a", "True")),
        _ok(_mc("spoke-a", "True"), _mc("spoke-new", None)),
        _ok(_mc("spoke-a")),
    )

    result = _evaluate(monkeypatch, reads, wait=True, clock=clock)

    assert result["reason"] == "managed_clusters_not_detached"
    assert clock.sleeps == [15]
    assert len(reads.calls) == 2
    assert {"name": "spoke-new", "state": "never_joined"} in result["clusters"]
    assert "within" not in result["message"]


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


# ---------------------------------------------------------------- the per-delete check


def _evaluate_one(monkeypatch, reads, name="spoke-a", client=CLIENT):
    monkeypatch.setattr(module, "strict_read", reads)
    return module.evaluate_one(client, name=name, context=CONTEXT, api_server=API_SERVER)


@pytest.mark.parametrize(
    "item, state",
    [(_mc("spoke-a"), "detached"), (_mc("spoke-a", "True", deleting=True), "deleting")],
    ids=["unknown", "deleting"],
)
def test_a_detached_named_cluster_passes(monkeypatch, item, state):
    reads = _Reads(_ok(item))

    result = _evaluate_one(monkeypatch, reads)

    assert result["passed"] is True
    assert result["state"] == state
    assert reads.calls == [
        {
            "read_mode": "get",
            "api_version": "cluster.open-cluster-management.io/v1",
            "kind": "ManagedCluster",
            "resource_name": "managedclusters",
            "name": "spoke-a",
            "request_timeout": None,
        }
    ]


@pytest.mark.parametrize(
    "item, state",
    [
        (_mc("spoke-a", "True"), "connected_true"),
        (_mc("spoke-a", "False"), "connected_false"),
        (_mc("spoke-a", None), "never_joined"),
        ({"metadata": {"name": "spoke-a"}, "status": {"conditions": "bad"}}, "unverifiable"),
    ],
    ids=["true", "false", "never-joined", "malformed"],
)
def test_a_named_cluster_that_is_not_detached_is_refused(monkeypatch, item, state):
    result = _evaluate_one(monkeypatch, _Reads(_ok(item)))

    assert result["passed"] is False
    assert result["reason"] == "managed_cluster_no_longer_detached"
    assert result["state"] == state
    assert result["cluster"] == "spoke-a"
    assert result["clusters"] == [{"name": "spoke-a", "state": state}]
    assert result["message"].startswith(f"Delete of ManagedCluster spoke-a refused on {HUB}")


def test_a_named_cluster_that_is_gone_passes_as_absent(monkeypatch):
    result = _evaluate_one(monkeypatch, _Reads(NOT_FOUND))
    assert result["passed"] is True
    assert result["state"] == "absent"


@pytest.mark.parametrize("outcome", [ERROR, NOT_SERVED, ("ok", [], "7")], ids=["error", "not-served", "empty"])
def test_a_named_read_that_cannot_be_judged_fails_without_the_refusal_reason(monkeypatch, outcome):
    result = _evaluate_one(monkeypatch, _Reads(outcome))

    assert result["passed"] is False
    assert result["reason"] == "unverifiable"
    assert "spoke-a" in result["message"]


# ------------------------------------------------------------------------------ run_module


class _Module:
    def __init__(self, **params):
        self.params = {
            "kubeconfig": "/tmp/kubeconfig",
            "context": CONTEXT,
            "request_timeout": None,
            "name": None,
            "wait": False,
            "report_only": False,
            "poll_interval": 15.0,
            "teardown_records_present": False,
            **params,
        }
        self.exited = None
        self.failed = None

    def exit_json(self, **kwargs):
        self.exited = kwargs

    def fail_json(self, **kwargs):
        self.failed = kwargs


class _Dynamic:
    """The DynamicClient surface the module reads its API server from."""

    def __init__(self, host="https://api.old.example:6443"):
        self.client = SimpleNamespace(configuration=SimpleNamespace(host=host))
        self.resources = SimpleNamespace(get=self._resolve)
        self.resolved = []

    def _resolve(self, **kwargs):
        self.resolved.append(kwargs)
        return SimpleNamespace(get=lambda **params: ("listed", params))


def _patch_client(monkeypatch, dynamic=None):
    built = []
    dynamic = dynamic or _Dynamic()

    def build(kubeconfig, context, request_timeout):
        built.append((kubeconfig, context, request_timeout))
        return dynamic

    monkeypatch.setattr(module, "build_dynamic_client", build)
    return built, dynamic


def _reads_through_any_client(*outcomes):
    reads = _Reads(*outcomes)

    def read(client, **kwargs):
        return reads(CLIENT, **kwargs)

    read.calls = reads.calls  # type: ignore[attr-defined]
    return read


@pytest.mark.parametrize("interval", [0, -1, float("nan"), float("inf"), float("-inf")])
def test_a_poll_interval_that_is_not_finite_and_positive_is_an_argument_error(interval):
    fake = _Module(poll_interval=interval)
    module.run_module(fake)
    assert fake.failed["reason"] == "invalid_argument"
    assert fake.failed["msg"] == "poll_interval must be a finite number greater than zero"
    assert fake.exited is None


@pytest.mark.parametrize(
    "params, text",
    [
        ({"name": "spoke-a", "wait": True}, "wait is not accepted with name"),
        ({"name": "  "}, "name may not be empty"),
        ({"request_timeout": float("nan")}, "request_timeout must be a positive number"),
        ({"report_only": True}, "report_only is accepted only with wait"),
        ({"name": "spoke-a", "report_only": True}, "report_only is accepted only with wait"),
        ({"name": "spoke-a", "wait": True, "report_only": True}, "wait is not accepted with name"),
    ],
    ids=[
        "name-with-wait",
        "blank-name",
        "nan-timeout",
        "report-only-gate",
        "report-only-per-delete",
        "report-only-per-delete-wait",
    ],
)
def test_other_invalid_arguments_fail_before_any_read(monkeypatch, params, text):
    built, _dynamic = _patch_client(monkeypatch)
    fake = _Module(**params)

    module.run_module(fake)

    assert fake.failed["reason"] == "invalid_argument"
    assert text in fake.failed["msg"]
    assert built == []


def test_the_client_is_built_from_the_kubeconfig_and_context_the_deletes_use(monkeypatch):
    built, dynamic = _patch_client(monkeypatch, _Dynamic(host="https://user:pw@api.old.example:6443/prefix"))
    monkeypatch.setattr(module, "strict_read", _reads_through_any_client(_ok(_mc("spoke-a"))))
    fake = _Module(request_timeout=12)

    module.run_module(fake)

    assert built == [("/tmp/kubeconfig", CONTEXT, 12)]
    assert fake.exited["hub"] == {"context": CONTEXT, "api_server": API_SERVER}
    assert fake.exited["hub_text"] == HUB


def test_the_strict_read_client_resolves_and_reads_through_the_dynamic_client():
    dynamic = _Dynamic()
    client = module.StrictReadClient(dynamic)

    resource = client.resource("ManagedCluster", "cluster.open-cluster-management.io/v1")

    assert client.client is dynamic
    assert dynamic.resolved == [{"kind": "ManagedCluster", "api_version": "cluster.open-cluster-management.io/v1"}]
    assert client.get(resource, limit=5) == ("listed", {"limit": 5})


@pytest.mark.parametrize("dynamic", [None, SimpleNamespace(), _Dynamic(host=None)], ids=["none", "bare", "no-host"])
def test_a_client_without_a_host_names_the_server_unknown(dynamic):
    assert module.client_api_server(dynamic) == "unknown"


def test_a_client_that_cannot_be_built_refuses_as_an_unverifiable_inventory(monkeypatch):
    def broken(*_args):
        raise RuntimeError("no config")

    monkeypatch.setattr(module, "build_dynamic_client", broken)
    fake = _Module()

    module.run_module(fake)

    assert fake.exited is None
    assert fake.failed["changed"] is False
    assert fake.failed["passed"] is False
    assert fake.failed["reason"] == "managed_cluster_inventory_unverifiable"
    assert "no config" not in fake.failed["msg"]


def test_a_pass_exits_unchanged(monkeypatch):
    _patch_client(monkeypatch)
    monkeypatch.setattr(module, "strict_read", _reads_through_any_client(_ok(_mc("spoke-a"))))
    fake = _Module()

    module.run_module(fake)

    assert fake.failed is None
    assert fake.exited["changed"] is False
    assert fake.exited["passed"] is True


def test_a_refusal_fails_the_task_with_the_structured_fields(monkeypatch):
    _patch_client(monkeypatch)
    monkeypatch.setattr(module, "strict_read", _reads_through_any_client(_ok(_mc("spoke-a", "True"))))
    fake = _Module()

    module.run_module(fake)

    assert fake.exited is None
    failed = fake.failed
    assert failed["changed"] is False
    assert failed["passed"] is False
    assert failed["reason"] == "managed_clusters_not_detached"
    assert failed["msg"] == failed["message"]
    assert failed["msg"].startswith(f"Decommission refused on {HUB}. Nothing was deleted.")
    assert failed["clusters"] == [{"name": "spoke-a", "state": "connected_true"}]
    assert failed["hub"] == {"context": CONTEXT, "api_server": API_SERVER}
    assert failed["counts"]["connected_true"] == 1


@pytest.mark.parametrize(
    "outcome, reason",
    [
        (_ok(_mc("spoke-a", None)), "managed_clusters_not_detached"),
        (ERROR, "managed_cluster_inventory_unverifiable"),
    ],
    ids=["not-detached", "unreadable"],
)
def test_a_report_only_wait_exits_unchanged_whatever_it_saw(monkeypatch, outcome, reason):
    _patch_client(monkeypatch)
    monkeypatch.setattr(module, "strict_read", _reads_through_any_client(outcome))
    fake = _Module(wait=True, report_only=True)

    module.run_module(fake)

    assert fake.failed is None
    assert fake.exited["changed"] is False
    assert fake.exited["passed"] is False
    assert fake.exited["reason"] == reason


def test_without_report_only_the_same_wait_fails_the_task(monkeypatch):
    _patch_client(monkeypatch)
    monkeypatch.setattr(module, "strict_read", _reads_through_any_client(_ok(_mc("spoke-a", None))))
    fake = _Module(wait=True)

    module.run_module(fake)

    assert fake.exited is None
    assert fake.failed["reason"] == "managed_clusters_not_detached"


def test_an_unserved_kind_without_records_fails_the_task(monkeypatch):
    _patch_client(monkeypatch)
    monkeypatch.setattr(module, "strict_read", _reads_through_any_client(NOT_SERVED))

    refused, passed = _Module(), _Module(teardown_records_present=True)
    module.run_module(refused)
    module.run_module(passed)

    assert refused.failed["reason"] == "managed_cluster_inventory_unverifiable"
    assert passed.exited["passed"] is True


def test_the_per_delete_refusal_fails_the_task_with_its_reason_and_state(monkeypatch):
    _patch_client(monkeypatch)
    read = _reads_through_any_client(_ok(_mc("spoke-a", "False")))
    monkeypatch.setattr(module, "strict_read", read)
    fake = _Module(name="spoke-a")

    module.run_module(fake)

    assert fake.exited is None
    assert fake.failed["reason"] == "managed_cluster_no_longer_detached"
    assert fake.failed["state"] == "connected_false"
    assert fake.failed["cluster"] == "spoke-a"
    assert read.calls[0]["read_mode"] == "get"


def test_the_module_has_no_credential_or_environment_options():
    import inspect

    assert set(module._argument_spec()) == {
        "kubeconfig",
        "context",
        "request_timeout",
        "name",
        "wait",
        "report_only",
        "poll_interval",
        "teardown_records_present",
    }
    assert "AUTH_ARG_SPEC" not in inspect.getsource(module)
    assert "get_api_client" not in inspect.getsource(module)


# ----------------------------------------------------------------------- R4: module hygiene


def test_the_kubeconfig_argument_is_never_logged():
    # A mapping passed by mistake is coerced to a string; no_log keeps it out of -vvv output.
    assert module._argument_spec()["kubeconfig"]["no_log"] is True


class _Boom(Exception):
    pass


def _main_with(monkeypatch, fake, error):
    monkeypatch.setattr(module, "AnsibleModule", lambda **_kwargs: fake)

    def explode(_module):
        raise error

    monkeypatch.setattr(module, "run_module", explode)
    module.main()
    return fake


def test_an_unexpected_error_in_the_gate_fails_sanitized_as_an_unverifiable_inventory(monkeypatch):
    fake = _main_with(monkeypatch, _Module(), _Boom("token=s3cret kubeconfig contents"))

    assert fake.exited is None
    assert fake.failed["changed"] is False
    assert fake.failed["passed"] is False
    assert fake.failed["reason"] == "managed_cluster_inventory_unverifiable"
    assert fake.failed["clusters"] == []
    assert "s3cret" not in repr(fake.failed)
    assert "Nothing was deleted" in fake.failed["msg"]


def test_an_unexpected_error_in_the_per_delete_check_fails_sanitized_with_its_own_reason(monkeypatch):
    fake = _main_with(monkeypatch, _Module(name="spoke-a"), _Boom("token=s3cret"))

    # Not ``unverifiable``: the decommission role counts that as a cluster left behind and
    # goes on, but an unexpected failure stops the ManagedCluster step, as in the CLI.
    assert fake.failed["reason"] == "unexpected_error"
    assert fake.failed["cluster"] == "spoke-a"
    assert "s3cret" not in repr(fake.failed)
    assert "It was not deleted" in fake.failed["msg"]


def test_an_unexpected_error_in_a_report_only_wait_exits_sanitized(monkeypatch):
    fake = _main_with(monkeypatch, _Module(wait=True, report_only=True), _Boom("token=s3cret"))

    assert fake.failed is None
    assert fake.exited["passed"] is False
    assert fake.exited["reason"] == "managed_cluster_inventory_unverifiable"
    assert "s3cret" not in repr(fake.exited)


def test_system_exit_from_the_module_is_not_swallowed(monkeypatch):
    with pytest.raises(SystemExit):
        _main_with(monkeypatch, _Module(), SystemExit(1))


# ---------------------------------------------------------------- R5: the request timeout


def test_the_per_delete_named_read_is_bounded_by_the_request_timeout(monkeypatch):
    _patch_client(monkeypatch)
    read = _reads_through_any_client(_ok(_mc("spoke-a")))
    monkeypatch.setattr(module, "strict_read", read)

    module.run_module(_Module(name="spoke-a", request_timeout=12))
    module.run_module(_Module(name="spoke-a"))

    assert [call["request_timeout"] for call in read.calls] == [(12, 12), (30, 30)], "a (connect, read) pair"


MANAGED_CLUSTERS_PATH = "/apis/cluster.open-cluster-management.io/v1"


class _StubDiscoverer:
    """Resolves only ManagedCluster, so the real DynamicClient needs no discovery requests."""

    def __init__(self, client, _cache_file):
        self.client = client

    def get(self, **_kwargs):
        return Resource(
            prefix="apis",
            group="cluster.open-cluster-management.io",
            api_version="v1",
            kind="ManagedCluster",
            namespaced=False,
            name="managedclusters",
            verbs=["get", "list", "delete"],
            client=self.client,
        )


def test_a_fractional_request_timeout_bounds_the_named_read_on_the_floor_client(monkeypatch):
    """A float reaches urllib3 as a bounded timeout, even on kubernetes 28.1.0.

    That client turns only an int or a two-item tuple into a ``urllib3.Timeout``; a float
    scalar becomes no timeout at all. The module sends a ``(connect, read)`` pair, so the
    named GET is bounded on every supported client.
    """
    api_client = ApiClient(Configuration(host=API_SERVER))
    bodies = {
        MANAGED_CLUSTERS_PATH: {
            "kind": "APIResourceList",
            "groupVersion": "cluster.open-cluster-management.io/v1",
            "resources": [{"name": "managedclusters", "kind": "ManagedCluster", "namespaced": False}],
        },
        f"{MANAGED_CLUSTERS_PATH}/managedclusters/spoke-a": {
            "apiVersion": "cluster.open-cluster-management.io/v1",
            "kind": "ManagedCluster",
            **_mc("spoke-a"),
        },
    }
    sent = []

    def request(method, url, **kwargs):
        path = url[len(API_SERVER) :].split("?", 1)[0]
        sent.append((method, path, kwargs.get("timeout")))
        return SimpleNamespace(status=200, reason="OK", data=json.dumps(bodies[path]).encode("utf-8"))

    monkeypatch.setattr(api_client.rest_client.pool_manager, "request", request)
    dynamic = DynamicClient(api_client, discoverer=_StubDiscoverer)
    _patch_client(monkeypatch, dynamic)
    fake = _Module(name="spoke-a", request_timeout=0.5)

    module.run_module(fake)

    assert fake.failed is None
    assert fake.exited["passed"] is True
    assert fake.exited["state"] == "detached"
    assert [(method, path) for method, path, _timeout in sent] == [
        ("GET", MANAGED_CLUSTERS_PATH),
        ("GET", f"{MANAGED_CLUSTERS_PATH}/managedclusters/spoke-a"),
    ]
    timeout = sent[-1][2]
    assert isinstance(timeout, urllib3.Timeout), "the named GET must not go out unbounded"
    assert (timeout.connect_timeout, timeout.read_timeout) == (0.5, 0.5)


def test_the_whole_inventory_read_keeps_the_strict_read_timeout(monkeypatch):
    built, _dynamic = _patch_client(monkeypatch)
    read = _reads_through_any_client(_ok(_mc("spoke-a")))
    monkeypatch.setattr(module, "strict_read", read)

    module.run_module(_Module(request_timeout=12))

    assert built[0][2] == 12, "the client and its discovery use the module's timeout"
    assert read.calls[0]["read_mode"] == "list"
    assert "request_timeout" not in read.calls[0], "the list pages keep the shared strict-read timeout"
