# SPDX-License-Identifier: MIT
"""#629 Q1: a sanitized failure never carries the exception it replaced.

ansible-core's ``fail_json`` called without ``exception=`` formats the exception that is
being handled into the result when error tracebacks are enabled (an operator debugging
with ``ANSIBLE_DISPLAY_TRACEBACK=error``). The two modules #629 touches therefore call
``fail_json`` only after leaving the handler. These tests drive the real ``AnsibleModule``
with error traceback capture on and an exception carrying a marker, and require the marker
to appear nowhere in what the module prints.
"""

from __future__ import annotations

import importlib
import json

import pytest
from ansible.module_utils import basic

_traceback = pytest.importorskip(
    "ansible.module_utils._internal._traceback",
    reason="this ansible-core formats only traceback frames, never the exception message",
)

from ansible_collections.tomazb.acm_switchover.plugins.module_utils.uid_guarded_delete import (  # noqa: E402
    STAGE_DELETING,
    GuardedDeleteError,
)

detachment = importlib.import_module(
    "ansible_collections.tomazb.acm_switchover.plugins.modules.acm_managed_cluster_detachment"
)
guarded_delete = importlib.import_module(
    "ansible_collections.tomazb.acm_switchover.plugins.modules.acm_uid_guarded_delete"
)

# Built at import so no source line a traceback could quote contains the value itself.
MARKER = "-".join(("leaked", "exception", "marker", "5c1e"))

DETACHMENT_ARGS = {"kubeconfig": "/nonexistent/kubeconfig", "context": "old-hub"}
GUARDED_DELETE_ARGS = {
    "kubeconfig": "/nonexistent/kubeconfig",
    "context": "old-hub",
    "api_version": "cluster.open-cluster-management.io/v1",
    "kind": "ManagedCluster",
    "resource_name": "managedclusters",
    "name": "spoke-a",
    "expected_uid": "uid-a",
}


class _Boom(Exception):
    pass


def _raise_marker(*_args, **_kwargs):
    raise _Boom(MARKER)


def _run(monkeypatch, capsys, target, args) -> tuple[dict, str]:
    """Run ``target.main()`` on the real AnsibleModule with error tracebacks enabled."""
    module_args = {**args, "_ansible_tracebacks_for": ["error"]}
    monkeypatch.setattr(basic, "_ANSIBLE_ARGS", json.dumps({"ANSIBLE_MODULE_ARGS": module_args}).encode("utf-8"))
    if hasattr(basic, "_ANSIBLE_PROFILE"):
        monkeypatch.setattr(basic, "_ANSIBLE_PROFILE", "legacy")
    monkeypatch.setattr(basic, "_PARSED_MODULE_ARGS", None)
    monkeypatch.setattr(_traceback, "_module_tracebacks_enabled_events", None)
    # The module process resolves capture from its own args. A controller import in the same
    # test process (any runtime test that loads ansible.utils.display) replaces that resolver
    # with the controller's, which would silently turn capture off here.
    monkeypatch.setattr(_traceback, "_is_traceback_enabled", _traceback._is_module_traceback_enabled)
    with pytest.raises(SystemExit):
        target.main()
    captured = capsys.readouterr()
    return json.loads(captured.out), captured.out + captured.err


def _assert_sanitized(result: dict, printed: str) -> None:
    assert result["failed"] is True
    # Capture is on: the result still carries a traceback, of the call stack only.
    assert "exception" in result
    assert MARKER not in printed


def test_the_harness_would_show_a_leak(monkeypatch, capsys):
    """Control: fail_json inside the handler does carry the marker, so the tests below are not vacuous."""

    def run_module(module):
        try:
            _raise_marker()
        except _Boom:
            module.fail_json(msg="sanitized")

    monkeypatch.setattr(detachment, "run_module", run_module)

    _result, printed = _run(monkeypatch, capsys, detachment, DETACHMENT_ARGS)

    assert MARKER in printed


def test_the_detachment_boundary_never_carries_the_exception(monkeypatch, capsys):
    monkeypatch.setattr(detachment, "run_module", _raise_marker)

    result, printed = _run(monkeypatch, capsys, detachment, DETACHMENT_ARGS)

    _assert_sanitized(result, printed)
    assert result["reason"] == "managed_cluster_inventory_unverifiable"
    assert "Nothing was deleted" in result["msg"]


def test_the_report_only_wait_boundary_exits_without_the_exception(monkeypatch, capsys):
    """The integrated pre-wait decides nothing, so its crash boundary reports and exits."""
    monkeypatch.setattr(detachment, "run_module", _raise_marker)

    result, printed = _run(monkeypatch, capsys, detachment, {**DETACHMENT_ARGS, "wait": True, "report_only": True})

    assert result.get("failed") is not True
    assert result["passed"] is False
    assert result["reason"] == "managed_cluster_inventory_unverifiable"
    assert "decides nothing" in result["msg"]
    assert MARKER not in printed


def test_the_per_delete_detachment_boundary_never_carries_the_exception(monkeypatch, capsys):
    monkeypatch.setattr(detachment, "run_module", _raise_marker)

    result, printed = _run(monkeypatch, capsys, detachment, {**DETACHMENT_ARGS, "name": "spoke-a"})

    _assert_sanitized(result, printed)
    assert result["reason"] == "unexpected_error"
    assert result["cluster"] == "spoke-a"


def test_the_guarded_delete_boundary_never_carries_the_exception(monkeypatch, capsys):
    monkeypatch.setattr(guarded_delete, "run_module", _raise_marker)

    result, printed = _run(monkeypatch, capsys, guarded_delete, GUARDED_DELETE_ARGS)

    _assert_sanitized(result, printed)
    assert result["reason"] == "unverifiable"
    assert result["msg"] == "The guarded delete failed before it could verify anything. Nothing was deleted."


def test_a_guarded_delete_resolve_failure_never_carries_the_exception(monkeypatch, capsys):
    monkeypatch.setattr(guarded_delete, "_resolve_resource", _raise_marker)

    result, printed = _run(monkeypatch, capsys, guarded_delete, GUARDED_DELETE_ARGS)

    _assert_sanitized(result, printed)
    assert result["reason"] == "unverifiable"
    assert "is unverifiable. Refusing to treat it as absent." in result["msg"]


def test_a_guarded_delete_refusal_never_carries_the_error_it_was_raised_from(monkeypatch, capsys):
    """A refusal raised while handling an API error would otherwise format that error too."""

    def refuse(*_args, **_kwargs):
        try:
            _raise_marker()
        except _Boom as exc:
            raise GuardedDeleteError("unverifiable", "Cannot verify spoke-a.", STAGE_DELETING) from exc

    monkeypatch.setattr(guarded_delete, "_resolve_resource", lambda *_args: object())
    monkeypatch.setattr(guarded_delete, "validate_namespace_scope", lambda *_args: None)
    monkeypatch.setattr(guarded_delete, "run_guarded_delete", refuse)

    result, printed = _run(monkeypatch, capsys, guarded_delete, GUARDED_DELETE_ARGS)

    _assert_sanitized(result, printed)
    assert result["msg"] == "Cannot verify spoke-a."
    assert result["stage"] == STAGE_DELETING
