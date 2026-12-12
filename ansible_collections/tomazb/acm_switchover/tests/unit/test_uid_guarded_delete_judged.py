# SPDX-License-Identifier: MIT
"""#629 H2: a ManagedCluster DELETE is bound to the read that judged it detached.

``acm_uid_guarded_delete`` with ``require_detached_managed_cluster`` judges its own read
of the ManagedCluster after the UID check (also in check mode) and sends the judged
``resourceVersion`` with the UID. On a conflict it re-reads, re-proves the UID and
re-judges, at most three DELETE attempts in total, and then fails closed.
"""

from __future__ import annotations

import copy
import importlib
from types import SimpleNamespace
from typing import Any

import pytest
from kubernetes.client.exceptions import ApiException

from ansible_collections.tomazb.acm_switchover.plugins.module_utils.uid_guarded_delete import (
    REASON_PRECONDITION_FAILED,
    REASON_UID_MISMATCH,
    REASON_UNVERIFIABLE,
    STAGE_ADMISSION,
    STAGE_COMPLETED,
    STAGE_WOULD_DELETE,
    GuardedDeleteError,
    run_guarded_delete,
)

module = importlib.import_module("ansible_collections.tomazb.acm_switchover.plugins.modules.acm_uid_guarded_delete")

AVAILABLE = "ManagedClusterConditionAvailable"
HUB_TEXT = "hub context 'old-hub' (API server https://api.old.example:6443)"


def _mc(available="Unknown", *, resource_version="3", uid="uid-b"):
    item: dict = {"metadata": {"name": "spoke-b", "uid": uid}}
    if resource_version is not None:
        item["metadata"]["resourceVersion"] = resource_version
    if available is not None:
        item["status"] = {"conditions": [{"type": AVAILABLE, "status": available}]}
    return item


class ServerResource:
    """One stored ManagedCluster; the DELETE enforces its preconditions as the API server does.

    ``race`` runs just before each DELETE lands and may replace the stored object, as a
    concurrent writer would between the judged read and the DELETE.
    """

    namespaced = False

    def __init__(self, stored, race=None):
        self.stored = copy.deepcopy(stored)
        self.race = race or (lambda resource, attempt: None)
        self.deletes: list[dict] = []
        self.calls: list[str] = []
        self.client = SimpleNamespace(
            client=SimpleNamespace(configuration=SimpleNamespace(host="https://u:p@api.old.example:6443/x"))
        )

    def get(self, name: str, namespace: str | None = None):
        self.calls.append("get")
        if self.stored is None:
            raise ApiException(status=404)
        return copy.deepcopy(self.stored)

    def delete(self, name: str, namespace: str | None = None, body: Any = None):
        self.calls.append("delete")
        self.deletes.append(copy.deepcopy(body["preconditions"]))
        self.race(self, len(self.deletes))
        if self.stored is None:
            raise ApiException(status=404)
        preconditions = body["preconditions"]
        metadata = self.stored["metadata"]
        if preconditions["uid"] != metadata["uid"] or (
            "resourceVersion" in preconditions and preconditions["resourceVersion"] != metadata.get("resourceVersion")
        ):
            raise ApiException(status=409)
        self.stored = None
        return {}


def _replace(attempts, replacement):
    def race(resource, attempt):
        if attempt in attempts:
            resource.stored = copy.deepcopy(replacement(attempt))

    return race


def _admit():
    return module.detached_managed_cluster_admission("spoke-b", "old-hub", "https://api.old.example:6443")


def _run(resource, *, check_mode=False, admit=None):
    return run_guarded_delete(
        resource,
        name="spoke-b",
        namespace=None,
        expected_uid="uid-b",
        check_mode=check_mode,
        wait_timeout=30,
        wait_sleep=0.01,
        monotonic=iter([0.0, 1.0, 2.0, 3.0]).__next__,
        sleep=lambda _s: None,
        admit=admit if admit is not None else _admit(),
    )


def test_an_unchanged_unknown_cluster_is_deleted_with_both_preconditions():
    resource = ServerResource(_mc())

    result = _run(resource)

    assert resource.deletes == [{"uid": "uid-b", "resourceVersion": "3"}]
    assert result["changed"] is True
    assert result["stage"] == STAGE_COMPLETED
    assert result["resource_version"] == "3"


def test_a_conflict_whose_re_read_shows_true_refuses_without_a_second_delete():
    resource = ServerResource(_mc(), race=_replace({1}, lambda _a: _mc("True", resource_version="4")))

    with pytest.raises(GuardedDeleteError) as excinfo:
        _run(resource)

    assert resource.deletes == [{"uid": "uid-b", "resourceVersion": "3"}]
    assert excinfo.value.reason == "managed_cluster_no_longer_detached"
    assert excinfo.value.stage == STAGE_ADMISSION
    assert excinfo.value.changed is False
    assert excinfo.value.details["state"] == "connected_true"
    assert resource.stored is not None, "left intact"


def test_a_conflict_whose_re_read_is_still_unknown_retries_with_the_new_version():
    resource = ServerResource(_mc(), race=_replace({1}, lambda _a: _mc(resource_version="4")))

    result = _run(resource)

    assert resource.deletes == [
        {"uid": "uid-b", "resourceVersion": "3"},
        {"uid": "uid-b", "resourceVersion": "4"},
    ]
    assert result["changed"] is True
    assert result["resource_version"] == "4"


def test_repeated_conflicts_fail_closed_after_three_attempts():
    resource = ServerResource(
        _mc(), race=_replace({1, 2, 3, 4}, lambda attempt: _mc(resource_version=str(3 + attempt)))
    )

    with pytest.raises(GuardedDeleteError) as excinfo:
        _run(resource)

    assert [body["resourceVersion"] for body in resource.deletes] == ["3", "4", "5"]
    assert excinfo.value.reason == REASON_PRECONDITION_FAILED
    assert excinfo.value.changed is False
    assert "changed between the check and the delete on each of 3 attempts" in excinfo.value.message
    assert resource.stored is not None, "left intact"
    assert resource.calls[-2:] == ["delete", "get"], "the third conflict is read again before it is reported"


# R6: the third conflict is read again once, only to say why, and sends no fourth DELETE.
def _changed_twice_then(third):
    def replacement(attempt):
        return third if attempt == 3 else _mc(resource_version=str(3 + attempt))

    return _replace({1, 2, 3}, replacement)


def test_a_third_conflict_whose_re_read_has_a_new_uid_is_not_the_proved_object():
    resource = ServerResource(_mc(), race=_changed_twice_then(_mc(resource_version="9", uid="uid-new")))

    with pytest.raises(GuardedDeleteError) as excinfo:
        _run(resource)

    assert [body["resourceVersion"] for body in resource.deletes] == ["3", "4", "5"]
    assert excinfo.value.reason == REASON_UID_MISMATCH
    assert "not the one that was proved" in excinfo.value.message
    assert resource.stored["metadata"]["uid"] == "uid-new", "left intact"


def test_a_third_conflict_whose_re_read_shows_true_is_refused_as_no_longer_detached():
    resource = ServerResource(_mc(), race=_changed_twice_then(_mc("True", resource_version="9")))

    with pytest.raises(GuardedDeleteError) as excinfo:
        _run(resource)

    assert [body["resourceVersion"] for body in resource.deletes] == ["3", "4", "5"]
    assert excinfo.value.reason == "managed_cluster_no_longer_detached"
    assert excinfo.value.details["state"] == "connected_true"
    assert resource.stored is not None, "left intact"


def test_a_third_conflict_whose_re_read_finds_it_gone_is_proved_absent():
    resource = ServerResource(_mc(), race=_replace({1, 2, 3}, lambda attempt: _mc(resource_version=str(3 + attempt))))
    original_get = resource.get

    def get_after_the_third_conflict_finds_nothing(name, namespace=None):
        if len(resource.deletes) == 3:
            resource.stored = None
        return original_get(name, namespace)

    resource.get = get_after_the_third_conflict_finds_nothing  # type: ignore[method-assign]

    result = _run(resource)

    assert len(resource.deletes) == 3
    assert result["changed"] is False
    assert result["reason"] == "not_found"


def test_a_third_conflict_whose_re_read_finds_it_gone_still_refuses_a_new_uid_at_the_absence_proof():
    """The third conflict's 404 is not the proof either: the independent proof read decides."""
    resource = ServerResource(_mc(), race=_replace({1, 2, 3}, lambda attempt: _mc(resource_version=str(3 + attempt))))
    original_get = resource.get
    # After the third conflict: the re-read finds nothing, then the proof read finds a new UID.
    after_the_third_conflict = iter([None, _mc(resource_version="9", uid="uid-new")])

    def get_after_the_third_conflict(name, namespace=None):
        if len(resource.deletes) == 3:
            resource.stored = next(after_the_third_conflict)
        return original_get(name, namespace)

    resource.get = get_after_the_third_conflict  # type: ignore[method-assign]

    with pytest.raises(GuardedDeleteError) as excinfo:
        _run(resource)

    assert [body["resourceVersion"] for body in resource.deletes] == ["3", "4", "5"]
    assert resource.calls == ["get", "delete", "get", "delete", "get", "delete", "get", "get"], "no fourth DELETE"
    assert excinfo.value.reason == REASON_UID_MISMATCH
    assert excinfo.value.stage == STAGE_COMPLETED
    assert excinfo.value.changed is False
    assert resource.stored["metadata"]["uid"] == "uid-new", "the replacement is left intact"


def test_a_conflict_whose_re_read_has_a_new_uid_is_not_the_proved_object():
    resource = ServerResource(_mc(), race=_replace({1}, lambda _a: _mc(resource_version="9", uid="uid-new")))

    with pytest.raises(GuardedDeleteError) as excinfo:
        _run(resource)

    assert len(resource.deletes) == 1
    assert excinfo.value.reason == REASON_UID_MISMATCH
    assert resource.stored["metadata"]["uid"] == "uid-new"


def test_a_conflict_whose_re_read_finds_it_gone_is_proved_absent():
    resource = ServerResource(_mc(), race=_replace({1}, lambda _a: _mc(resource_version="4")))
    original_get = resource.get

    def get_after_the_conflict_finds_nothing(name, namespace=None):
        if resource.deletes:
            resource.stored = None
        return original_get(name, namespace)

    resource.get = get_after_the_conflict_finds_nothing  # type: ignore[method-assign]

    result = _run(resource)

    assert len(resource.deletes) == 1
    assert result["changed"] is False
    assert result["reason"] == "not_found"


def test_a_conflict_whose_re_read_finds_it_gone_still_refuses_a_new_uid_at_the_absence_proof():
    """The 404 on the re-read is not the proof: the proof read that finds a new UID refuses."""
    resource = ServerResource(_mc(), race=_replace({1}, lambda _a: _mc(resource_version="4")))
    original_get = resource.get
    after_the_conflict = [None, _mc(resource_version="9", uid="uid-new")]

    def get_after_the_conflict(name, namespace=None):
        if resource.deletes:
            resource.stored = after_the_conflict.pop(0) if len(after_the_conflict) > 1 else after_the_conflict[0]
        return original_get(name, namespace)

    resource.get = get_after_the_conflict  # type: ignore[method-assign]

    with pytest.raises(GuardedDeleteError) as excinfo:
        _run(resource)

    assert resource.calls == ["get", "delete", "get", "get"], "no DELETE after the conflict"
    assert excinfo.value.reason == REASON_UID_MISMATCH
    assert excinfo.value.stage == STAGE_COMPLETED
    assert excinfo.value.changed is False
    assert resource.stored["metadata"]["uid"] == "uid-new", "the replacement is left intact"


@pytest.mark.parametrize(
    "item, state",
    [
        (_mc("True"), "connected_true"),
        (_mc("False"), "connected_false"),
        (_mc(None), "never_joined"),
        ({"metadata": {"name": "spoke-b", "uid": "uid-b", "resourceVersion": "3"}, "status": []}, "unverifiable"),
        (
            {
                "metadata": {
                    "name": "spoke-b",
                    "uid": "uid-b",
                    "resourceVersion": "3",
                    "deletionTimestamp": "not-a-time",
                },
                "status": {"conditions": [{"type": AVAILABLE, "status": "Unknown"}]},
            },
            "unverifiable",
        ),
    ],
    ids=["true", "false", "never-joined", "malformed-status", "bad-deletion-timestamp"],
)
@pytest.mark.parametrize("check_mode", [False, True], ids=["run", "check-mode"])
def test_a_first_read_that_is_not_detached_is_refused_before_any_delete(item, state, check_mode):
    resource = ServerResource(item)

    with pytest.raises(GuardedDeleteError) as excinfo:
        _run(resource, check_mode=check_mode)

    assert resource.deletes == []
    assert excinfo.value.reason == "managed_cluster_no_longer_detached"
    assert excinfo.value.details == {
        "state": state,
        "cluster": "spoke-b",
        "hub": {"context": "old-hub", "api_server": "https://api.old.example:6443"},
    }
    assert excinfo.value.message.startswith(f"Delete of ManagedCluster spoke-b refused on {HUB_TEXT}")


def test_check_mode_predicts_the_judged_delete():
    resource = ServerResource(_mc())

    result = _run(resource, check_mode=True)

    assert resource.deletes == []
    assert result["stage"] == STAGE_WOULD_DELETE
    assert result["would_change"] is True
    assert result["resource_version"] == "3"


@pytest.mark.parametrize("check_mode", [False, True], ids=["run", "check-mode"])
def test_a_read_without_a_resource_version_is_never_deleted(check_mode):
    resource = ServerResource(_mc(resource_version=None))

    with pytest.raises(GuardedDeleteError) as excinfo:
        _run(resource, check_mode=check_mode)

    assert resource.deletes == []
    assert excinfo.value.reason == REASON_UNVERIFIABLE


def test_without_an_admission_check_only_the_uid_is_sent():
    resource = ServerResource(_mc("True"))

    result = run_guarded_delete(
        resource,
        name="spoke-b",
        namespace=None,
        expected_uid="uid-b",
        check_mode=False,
        wait_timeout=30,
        wait_sleep=0.01,
        monotonic=iter([0.0, 1.0, 2.0]).__next__,
        sleep=lambda _s: None,
    )

    assert resource.deletes == [{"uid": "uid-b"}]
    assert result["changed"] is True


# --------------------------------------------------------------------------- the module


def _module_params(**overrides) -> dict:
    params = {
        "kubeconfig": "/tmp/kc",
        "context": "old-hub",
        "api_version": "cluster.open-cluster-management.io/v1",
        "kind": "ManagedCluster",
        "resource_name": "managedclusters",
        "namespace": None,
        "name": "spoke-b",
        "expected_uid": "uid-b",
        "request_timeout": None,
        "wait_timeout": 30,
        "wait_sleep": 0.01,
        "require_detached_managed_cluster": True,
    }
    params.update(overrides)
    return params


class _Captured:
    def __init__(self, params, check_mode=False):
        self.params = params
        self.check_mode = check_mode
        self.exited: dict | None = None
        self.failed: dict | None = None

    def exit_json(self, **kwargs):
        self.exited = kwargs

    def fail_json(self, **kwargs):
        self.failed = kwargs


def test_the_option_defaults_off():
    spec = module._argument_spec()["require_detached_managed_cluster"]
    assert spec == {"type": "bool", "default": False}


def test_the_option_is_valid_only_for_a_managed_cluster(monkeypatch):
    monkeypatch.setattr(module, "_resolve_resource", lambda *a, **k: pytest.fail("must not resolve"))
    fake = _Captured(_module_params(kind="MultiClusterObservability"))

    module.run_module(fake)  # type: ignore[arg-type]

    assert fake.failed is not None
    assert fake.failed["reason"] == REASON_UNVERIFIABLE
    assert "valid only with kind ManagedCluster" in fake.failed["msg"]


@pytest.mark.parametrize("check_mode", [False, True], ids=["run", "check-mode"])
def test_the_module_refuses_a_connected_cluster_with_its_reason_state_and_hub(monkeypatch, check_mode):
    resource = ServerResource(_mc("True"))
    monkeypatch.setattr(module, "_resolve_resource", lambda *a, **k: resource)
    fake = _Captured(_module_params(), check_mode=check_mode)

    module.run_module(fake)  # type: ignore[arg-type]

    assert resource.deletes == []
    assert fake.exited is None
    assert fake.failed is not None
    assert fake.failed["reason"] == "managed_cluster_no_longer_detached"
    assert fake.failed["state"] == "connected_true"
    assert fake.failed["cluster"] == "spoke-b"
    assert fake.failed["hub"] == {"context": "old-hub", "api_server": "https://api.old.example:6443"}
    assert fake.failed["changed"] is False
    assert HUB_TEXT in fake.failed["msg"]
    assert "u:p" not in fake.failed["msg"]


def test_the_module_sends_the_judged_resource_version(monkeypatch):
    resource = ServerResource(_mc())
    monkeypatch.setattr(module, "_resolve_resource", lambda *a, **k: resource)
    fake = _Captured(_module_params())

    module.run_module(fake)  # type: ignore[arg-type]

    assert fake.failed is None
    assert resource.deletes == [{"uid": "uid-b", "resourceVersion": "3"}]


def test_without_the_option_the_module_does_not_judge(monkeypatch):
    resource = ServerResource(_mc("True"))
    monkeypatch.setattr(module, "_resolve_resource", lambda *a, **k: resource)
    fake = _Captured(_module_params(require_detached_managed_cluster=False))

    module.run_module(fake)  # type: ignore[arg-type]

    assert fake.failed is None
    assert resource.deletes == [{"uid": "uid-b"}]
