# SPDX-License-Identifier: MIT
"""Runtime tests for the shipped acm_uid_guarded_delete module.

These drive the module through a real ``ansible-playbook`` run against a real HTTP API
that evaluates the UID precondition server-side. The unit tests prove the state machine
in isolation; these prove the module Ansible actually loads sends the precondition and
honours the answer.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

from ansible_collections.tomazb.acm_switchover.plugins.plugin_utils.protected_inputs import (
    REFUSAL_CONFIRMATION,
    REFUSAL_RESERVED_INPUT,
    REFUSAL_RESULT_KEY,
)
from ansible_collections.tomazb.acm_switchover.tests.conftest import _ansible_env
from ansible_collections.tomazb.acm_switchover.tests.integration.argocd_fake_api import (
    write_kubeconfig,
)
from ansible_collections.tomazb.acm_switchover.tests.integration.uid_guarded_delete_fake_api import (
    GROUP,
    KIND,
    PLURAL,
    VERSION,
    FakeGuardedDeleteAPI,
    mco_object,
)


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[5]


_FIXTURE_PLAYBOOK = Path(__file__).parent / "playbooks" / "run_uid_guarded_delete.yml"


def _run(
    tmp_path: Path,
    api: FakeGuardedDeleteAPI,
    *,
    expected_uid: str,
    check_mode: bool = False,
    playbook: Path | None = None,
    collection_root: Path | None = None,
    extra_vars: dict | None = None,
    extra_args: tuple[str, ...] = (),
):
    repo_root = _repo_root()
    kubeconfig = tmp_path / "guarded.kubeconfig"
    write_kubeconfig(kubeconfig, context="guarded", server=api.url, token="fixture-token")

    vars_file = tmp_path / "guarded-vars.yml"
    vars_file.write_text(
        yaml.safe_dump(
            {
                "guarded_kubeconfig": str(kubeconfig),
                "guarded_context": "guarded",
                "guarded_api_version": f"{GROUP}/{VERSION}",
                "guarded_kind": KIND,
                "guarded_resource_name": PLURAL,
                "guarded_name": "observability",
                "guarded_expected_uid": expected_uid,
                "guarded_result_path": str(tmp_path / "guarded-result.json"),
                **(extra_vars or {}),
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )

    command = [
        "ansible-playbook",
        str(playbook or _FIXTURE_PLAYBOOK),
        "-i",
        "localhost,",
        "-e",
        f"@{vars_file}",
        *extra_args,
    ]
    if check_mode:
        command.append("--check")
    completed = subprocess.run(
        command,
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=False,
        env=_ansible_env(collection_root or repo_root, tmp_path),
        timeout=120,
    )
    result_path = tmp_path / "guarded-result.json"
    if not result_path.exists():
        raise AssertionError(f"no module outcome captured\nstdout:\n{completed.stdout}\nstderr:\n{completed.stderr}")
    return json.loads(result_path.read_text()), completed


def test_the_invoking_fixture_task_declares_no_log():
    """The fixture must invoke the module the way the contract requires it to be
    invoked. Its task arguments carry a kubeconfig path, and a fixture that renders
    them through the callback is not exercising the shipped invocation at all -- it is
    exercising a variant nobody is allowed to run.
    """
    playbook = yaml.safe_load(_FIXTURE_PLAYBOOK.read_text(encoding="utf-8"))
    task = next(task for task in playbook[0]["tasks"] if "tomazb.acm_switchover.acm_uid_guarded_delete" in task)
    assert task.get("no_log") is True


def test_the_proved_object_is_deleted_and_reported_changed(tmp_path):
    api = FakeGuardedDeleteAPI(mco_object("uid-1"))
    try:
        result, _completed = _run(tmp_path, api, expected_uid="uid-1")
        assert result.get("failed") is not True, result
        assert result["changed"] is True
        assert result["stage"] == "completed"
        assert api.obj is None, "the object must actually be gone"
        assert len(api.delete_calls) == 1
    finally:
        api.close()


def test_a_replacement_is_refused_server_side_and_survives(tmp_path):
    """The live object carries a different UID. The API server rejects the
    precondition, and the module must not retry without it."""
    api = FakeGuardedDeleteAPI(mco_object("uid-REPLACEMENT"))
    try:
        result, _completed = _run(tmp_path, api, expected_uid="uid-1")
        assert result["failed"] is True
        assert result["reason"] == "uid_mismatch"
        assert api.obj is not None, "the replacement must be left intact"
        assert api.delete_calls == [], "the mismatch is caught before any delete is issued"
    finally:
        api.close()


def test_a_replacement_swapped_in_between_read_and_delete_is_refused_by_the_server(tmp_path):
    """The race the precondition exists for: the read proves uid-1, then the object is
    replaced before the delete lands. Only a server-side precondition can catch this,
    which is why the fake API evaluates it rather than trusting the client."""

    def _swap(api_self):
        api_self.obj = mco_object("uid-REPLACEMENT", resource_version="9")

    api = FakeGuardedDeleteAPI(mco_object("uid-1"), on_delete=_swap)
    try:
        result, _completed = _run(tmp_path, api, expected_uid="uid-1")
        assert result["failed"] is True
        assert result["reason"] == "uid_mismatch"
        assert api.obj is not None and api.obj["metadata"]["uid"] == "uid-REPLACEMENT"
        assert len(api.delete_calls) == 1, "exactly one delete, never an unconditional retry"
    finally:
        api.close()


def test_an_already_absent_object_reports_no_change(tmp_path):
    api = FakeGuardedDeleteAPI(None)
    try:
        result, _completed = _run(tmp_path, api, expected_uid="uid-1")
        assert result.get("failed") is not True, result
        assert result["changed"] is False
        assert result["stage"] == "absent"
        assert api.delete_calls == []
    finally:
        api.close()


def test_a_disappearance_before_the_delete_lands_is_proved_and_reported_unchanged(tmp_path):
    """The object goes away between the guarded read and the DELETE, so the server
    answers the DELETE with a 404. Against a real server the module proves that answer
    with one more live read and reports an idempotent unchanged success -- it did not
    delete anything, and it does not claim to have."""

    def _vanish(api_self):
        api_self.obj = None

    api = FakeGuardedDeleteAPI(mco_object("uid-1"), on_delete=_vanish)
    try:
        result, _completed = _run(tmp_path, api, expected_uid="uid-1")
        assert result.get("failed") is not True, result
        assert result["changed"] is False
        assert result["stage"] == "absent"
        assert result["reason"] == "not_found"
        assert len(api.delete_calls) == 1
    finally:
        api.close()


def test_a_delete_404_contradicted_by_the_live_object_is_not_a_completion(tmp_path):
    """The server reports the object missing on DELETE and then serves it on the very
    next read. Nothing can be concluded from two contradicting answers, so the run
    fails rather than reporting a teardown."""
    api = FakeGuardedDeleteAPI(mco_object("uid-1"), delete_status=404)
    try:
        result, _completed = _run(tmp_path, api, expected_uid="uid-1")
        assert result["failed"] is True
        assert result["reason"] == "unverifiable"
        assert result["stage"] == "completed"
        assert result["changed"] is False
        assert api.obj is not None, "nothing was deleted"
    finally:
        api.close()


def test_a_replacement_found_after_a_delete_404_is_refused_at_runtime(tmp_path):
    """A 404 on DELETE followed by a different-UID object at that name: the name is
    back under a new identity and the replacement is left intact."""

    def _replace(api_self):
        api_self.obj = mco_object("uid-REPLACEMENT", resource_version="9")

    api = FakeGuardedDeleteAPI(mco_object("uid-1"), delete_status=404, on_delete=_replace)
    try:
        result, _completed = _run(tmp_path, api, expected_uid="uid-1")
        assert result["failed"] is True
        assert result["reason"] == "uid_mismatch"
        assert result["changed"] is False
        assert api.obj is not None and api.obj["metadata"]["uid"] == "uid-REPLACEMENT"
        assert len(api.delete_calls) == 1, "the replacement must never be deleted"
    finally:
        api.close()


def test_check_mode_issues_no_delete_and_predicts_the_change(tmp_path):
    api = FakeGuardedDeleteAPI(mco_object("uid-1"))
    try:
        result, _completed = _run(tmp_path, api, expected_uid="uid-1", check_mode=True)
        assert result.get("failed") is not True, result
        assert result["changed"] is False
        assert result["would_change"] is True
        assert api.obj is not None, "check mode must not delete"
        assert api.delete_calls == []
    finally:
        api.close()


@pytest.mark.parametrize("status", [409, 412])
def test_a_server_precondition_failure_is_fatal_and_leaves_the_object(tmp_path, status):
    api = FakeGuardedDeleteAPI(mco_object("uid-1"), delete_status=status)
    try:
        result, _completed = _run(tmp_path, api, expected_uid="uid-1")
        assert result["failed"] is True
        assert result["reason"] == "uid_mismatch"
        assert api.obj is not None
        assert len(api.delete_calls) == 1
    finally:
        api.close()


def test_the_delete_request_actually_carries_a_uid_precondition(tmp_path):
    """Read off the wire: the exact ``preconditions.uid`` the server received.

    The outcome cannot stand in for this. A real API server -- and this fake, on
    purpose -- accepts an unconditional DELETE and removes the object, so a module that
    dropped the precondition would still delete it and still look successful. Only the
    received body distinguishes the two, so the received body is what is asserted.
    """
    api = FakeGuardedDeleteAPI(mco_object("uid-1"))
    try:
        _run(tmp_path, api, expected_uid="uid-1")
        assert api.delete_preconditions == ["uid-1"], "the UID must reach the server, on this exact delete"
        assert api.obj is None
    finally:
        api.close()


# --- #517: the delete action's own decommission gate --------------------------------------
#
# The decommission leaves open with an early confirmation gate, but the threat the action
# answers is a leaf that skips it. These runs place the fixture's own two tasks, unchanged,
# into one extra task file of a private collection copy's decommission role and enter that
# file directly. The delete action then runs inside the collection decommission role with
# no finalization include above it, so only the public confirmation, or a dry-run preview
# under --check, may let it reach the module. The shipped role is never modified.

_ISOLATED_LEAF = "u517_isolated_delete.yml"


def _isolated_leaf_run(tmp_path: Path, api: FakeGuardedDeleteAPI, **kwargs):
    collection = _repo_root() / "ansible_collections" / "tomazb" / "acm_switchover"
    root = tmp_path / "collection-root"
    collection_copy = root / "ansible_collections" / "tomazb" / "acm_switchover"
    shutil.copytree(collection, collection_copy, ignore=shutil.ignore_patterns("tests", "__pycache__"))
    fixture_tasks = yaml.safe_load(_FIXTURE_PLAYBOOK.read_text(encoding="utf-8"))[0]["tasks"]
    (collection_copy / "roles" / "decommission" / "tasks" / _ISOLATED_LEAF).write_text(
        yaml.safe_dump(fixture_tasks, sort_keys=False), encoding="utf-8"
    )
    playbook = tmp_path / "isolated-leaf.yml"
    play = {
        "name": "Enter one decommission leaf directly",
        "hosts": "localhost",
        "connection": "local",
        "gather_facts": False,
        "tasks": [
            {
                "name": "Include the isolated decommission leaf",
                "ansible.builtin.include_role": {
                    "name": "tomazb.acm_switchover.decommission",
                    "tasks_from": _ISOLATED_LEAF,
                },
            }
        ],
    }
    playbook.write_text(yaml.safe_dump([play], sort_keys=False), encoding="utf-8")
    return _run(tmp_path, api, playbook=playbook, collection_root=root, **kwargs)


@pytest.mark.parametrize(
    "inputs",
    [
        {},
        {"acm_switchover_execution": {"mode": "execute"}},
        {"acm_switchover_execution": {"mode": "dry_run"}},
        {"acm_switchover_decommission": {"confirmed": False}},
    ],
    ids=["no-inputs", "execute", "dry-run-without-check", "confirmed-false"],
)
def test_an_isolated_decommission_leaf_sends_no_request_without_confirmation(tmp_path, inputs):
    """No early gate, no finalization include and no confirmation: the action refuses
    before the module runs, so the API sees no request at all and the object survives."""
    api = FakeGuardedDeleteAPI(mco_object("uid-1"))
    try:
        result, _completed = _isolated_leaf_run(tmp_path, api, expected_uid="uid-1", extra_vars=inputs)
        assert result["failed"] is True
        assert result.get(REFUSAL_RESULT_KEY) == REFUSAL_CONFIRMATION, result
        assert api.requests == [], "the refusal must precede every API request"
        assert api.obj is not None
    finally:
        api.close()


def test_a_confirmed_isolated_decommission_leaf_reaches_the_uid_guarded_delete(tmp_path):
    """The public confirmation authorizes the leaf, and the module's own UID contract runs
    exactly as it does for the direct call."""
    api = FakeGuardedDeleteAPI(mco_object("uid-1"))
    try:
        result, _completed = _isolated_leaf_run(
            tmp_path,
            api,
            expected_uid="uid-1",
            extra_vars={
                "acm_switchover_execution": {"mode": "execute"},
                "acm_switchover_decommission": {"confirmed": True},
            },
        )
        assert result.get("failed") is not True, result
        assert REFUSAL_RESULT_KEY not in result
        assert result["changed"] is True
        assert api.delete_preconditions == ["uid-1"]
        assert api.obj is None
    finally:
        api.close()


def test_a_dry_run_check_preview_of_an_isolated_leaf_needs_no_confirmation(tmp_path):
    """A dry-run preview under --check is read-only, so it is not gated; the module still
    predicts the change without sending a delete."""
    api = FakeGuardedDeleteAPI(mco_object("uid-1"))
    try:
        result, _completed = _isolated_leaf_run(
            tmp_path,
            api,
            expected_uid="uid-1",
            check_mode=True,
            extra_vars={"acm_switchover_execution": {"mode": "dry_run"}},
        )
        assert result.get("failed") is not True, result
        assert REFUSAL_RESULT_KEY not in result
        assert result["changed"] is False
        assert result["would_change"] is True
        assert api.requests, "the preview must reach the module's read"
        assert api.delete_calls == []
        assert api.obj is not None
    finally:
        api.close()


def test_the_direct_module_call_refuses_a_reserved_extra_var_before_any_request(tmp_path):
    """The generic direct call keeps its contract for ordinary inputs (the tests above),
    but a reserved internal name supplied as an extra var is refused before the module."""
    api = FakeGuardedDeleteAPI(mco_object("uid-1"))
    try:
        result, _completed = _run(tmp_path, api, expected_uid="uid-1", extra_args=("-e", "_acm_u517_probe=true"))
        assert result["failed"] is True
        assert result.get(REFUSAL_RESULT_KEY) == REFUSAL_RESERVED_INPUT, result
        assert "_acm_u517_probe" in result["msg"]
        assert api.requests == []
        assert api.obj is not None
    finally:
        api.close()
