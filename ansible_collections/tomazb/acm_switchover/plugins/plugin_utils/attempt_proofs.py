# SPDX-License-Identifier: MIT
"""Evidence a role carries between its own tasks, bound to the role entry that made it (#517).

Ansible action workers share no process memory, so a role hands evidence from one task to the
next in registered variables. Their names are reserved, so extra vars never supply them, and a
registered variable is neither injected from ``ansible_facts`` nor written to a fact cache. What
is left to refuse is evidence of another play, another role entry or an earlier attempt: an
attempt names the ansible-playbook process, the play and the role entry of the task that issued
it, and a proof names its attempt.

Controller-only. ``checkpoint_phase`` owns the protocol and is its only caller.
"""

from __future__ import annotations

import hashlib
import json
import secrets
from collections.abc import Mapping
from typing import Any

from ansible_collections.tomazb.acm_switchover.plugins.plugin_utils.protected_inputs import (
    REFUSAL_PROOF,
    ProtectedInputRefusal,
    task_in_collection_role,
)

PREVIEW_MODES = frozenset({"dry_run", "validate"})


def proof_refusal(what: str) -> ProtectedInputRefusal:
    return ProtectedInputRefusal(
        REFUSAL_PROOF,
        f"Refusing {what}: this role entry has no current proof that its own earlier steps ran. "
        "Run the role from its entry point rather than from a task file or a task inside it.",
    )


def entry_scope(task: Any, invocation: str) -> str:
    """A digest of the ansible-playbook process, the play and the role entry of ``task``.

    The engine builds one Role object for each static role entry and for each include_role.
    """
    play_uuid = getattr(task.get_play(), "_uuid", None)
    role_uuid = getattr(getattr(task, "_role", None), "_uuid", None)
    if not (invocation and isinstance(play_uuid, str) and isinstance(role_uuid, str)):
        raise proof_refusal("an internal proof")
    return hashlib.sha256(f"{invocation}|{play_uuid}|{role_uuid}".encode()).hexdigest()


def issue_attempt(kind: str, scope: str, **binding: Any) -> dict:
    """A fresh attempt for ``scope``; ``binding`` records what it was issued for."""
    return {**binding, "kind": kind, "id": secrets.token_hex(16), "scope": scope}


def current_attempt(record: Any, kind: str, scope: str) -> dict | None:
    """``record`` when it is an attempt of ``kind`` issued in ``scope``, otherwise None."""
    if (
        isinstance(record, Mapping)
        and record.get("kind") == kind
        and record.get("scope") == scope
        and isinstance(record.get("id"), str)
        and len(record["id"]) == 32
    ):
        return dict(record)
    return None


def seal(kind: str, attempt: Mapping, **payload: Any) -> dict:
    """A proof of ``kind`` made under ``attempt``."""
    return {**payload, "kind": kind, "attempt": attempt["id"], "scope": attempt["scope"]}


def require_sealed(record: Any, kind: str, attempt: Mapping, what: str) -> dict:
    """``record`` when it is a proof of ``kind`` made under ``attempt``; otherwise refuse."""
    if (
        isinstance(record, Mapping)
        and record.get("kind") == kind
        and record.get("attempt") == attempt["id"]
        and record.get("scope") == attempt["scope"]
    ):
        return dict(record)
    raise proof_refusal(what)


# --- Primary preparation ---------------------------------------------------------------

PRIMARY_PREP_ROLE = "primary_prep"
_ATTEMPT = "primary_prep_attempt"
_DISCOVERY = "primary_prep_discovery"
_PAUSE = "primary_prep_pause"
_DIRECT_DISCOVERY = ("discover_resources", "discover_resources.yml")
_BACKUP_NAMESPACE = "open-cluster-management-backup"

#: The operations of ``primary_prep_proof`` and the arguments each takes.
PRIMARY_PREP_OPERATIONS = {
    "begin": frozenset(),
    "entry": frozenset({"attempt", "entry"}),
    "discovered": frozenset(
        {"attempt", "mch_live", "mch_fixture", "backup_schedules_live", "backup_schedules_fixture"}
    ),
    "inputs": frozenset({"attempt", "discovery"}),
    "paused": frozenset({"attempt", "discovery", "operation", "patch_results", "result"}),
    "publish": frozenset({"attempt", "pause", "changed"}),
}


def _primary_prep_scope(task: Any, invocation: str) -> str:
    if not task_in_collection_role(task, PRIMARY_PREP_ROLE):
        raise ProtectedInputRefusal(
            REFUSAL_PROOF, "Refusing primary_prep attempt evidence outside this collection's primary_prep role."
        )
    return entry_scope(task, invocation)


def _require_own_entry(entry: Any, attempt: Mapping | None, what: str) -> Mapping:
    if attempt is None or not isinstance(entry, Mapping) or entry.get("primary_prep_attempt") != attempt["id"]:
        raise proof_refusal(what)
    return entry


def primary_prep_operation(task: Any, args: Mapping, *, mode: str, invocation: str) -> dict:
    """Run one of the role's internal evidence operations. None of them reads or writes a checkpoint.

    ``begin`` issues the attempt of the current role entry. ``entry`` requires the skip-or-run
    decision the role acts on to be this attempt's own. ``discovered`` attests the entry's reads.
    ``inputs`` hands the attested reads to the pause planner and PATCH. ``paused`` attests the
    pause decision once the planner and any PATCH ran. ``publish`` returns the phase result.
    """
    scope = _primary_prep_scope(task, invocation)
    operation = args["primary_prep_proof"]
    if operation == "begin":
        return {"proof": issue_attempt(_ATTEMPT, scope, mode=mode)}
    attempt = current_attempt(args.get("attempt"), _ATTEMPT, scope)
    if attempt is not None and attempt.get("mode") != mode:
        attempt = None
    if operation == "entry":
        _require_own_entry(args.get("entry"), attempt, "an entry decision that this role entry did not make")
        return {}
    if attempt is None:
        # The read-only discovery file stays usable alone; it then attests nothing.
        if operation == "discovered" and task._role._from_files.get("tasks") in _DIRECT_DISCOVERY:
            return {"attested": False, "proof": {}}
        raise proof_refusal(f"primary_prep {operation}")
    if operation == "discovered":
        return {"attested": True, "proof": seal(_DISCOVERY, attempt, **_discovered_inputs(mode, args))}
    if operation == "publish":
        pause = require_sealed(args.get("pause"), _PAUSE, attempt, "the primary_prep result")
        changed = _is_true(pause["result"].get("changed")) or _is_true(args.get("changed"))
        return {"primary_prep_result": {"phase": PRIMARY_PREP_ROLE, "status": "pass", "changed": changed}}
    discovery = require_sealed(args.get("discovery"), _DISCOVERY, attempt, "the BackupSchedule pause")
    if operation == "inputs":
        return {key: discovery[key] for key in ("mch", "backup_schedules", "saved_backup_schedule")}
    result = _paused_result(mode, discovery, args)
    return {
        "proof": seal(_PAUSE, attempt, result=result, saved_backup_schedule=discovery["saved_backup_schedule"]),
    }


def primary_prep_transition_attempt(task: Any, args: Mapping, *, status: str, mode: str, invocation: str) -> str:
    """The attempt a ``primary_prep`` enter or pass of the role itself belongs to; otherwise refuse.

    A pass also needs this attempt's own decision to run the phase and its proved pause.
    """
    scope = _primary_prep_scope(task, invocation)
    attempt = current_attempt(args.get("primary_prep_attempt"), _ATTEMPT, scope)
    if attempt is None or attempt.get("mode") != mode:
        raise proof_refusal(f"the primary_prep {status}")
    if status == "pass":
        entry = _require_own_entry(args.get("primary_prep_entry"), attempt, "primary_prep completion")
        if entry.get("skipped_phase") is not False:
            raise proof_refusal("primary_prep completion")
        require_sealed(args.get("primary_prep_pause"), _PAUSE, attempt, "primary_prep completion")
    return attempt["id"]


def _is_true(value: Any) -> bool:
    # A templated boolean reaches an action as text on ansible-core 2.16.
    return value is True or value == "True"


def _producer_refusal(what: str) -> ProtectedInputRefusal:
    return ProtectedInputRefusal(
        REFUSAL_PROOF,
        f"Refusing the BackupSchedule pause: the {what} of this role entry is missing, skipped, failed or malformed. "
        "Run primary_prep from its entry point, so that it reads the primary hub itself.",
    )


def _read_resources(live: Any, fixture: Any, *, preview: bool, what: str) -> dict:
    """This entry's live read; a preview may use the documented preseeded fixture instead."""
    if isinstance(live, Mapping) and not live.get("skipped") and not live.get("failed") and "resources" in live:
        resources = live["resources"]
    elif preview and isinstance(fixture, Mapping):
        resources = fixture.get("resources", [])
    else:
        raise _producer_refusal(f"{what} read")
    if not isinstance(resources, list) or not all(isinstance(item, Mapping) for item in resources):
        raise _producer_refusal(f"{what} read")
    return {"resources": [dict(item) for item in resources]}


def _saved_body(resources: list) -> dict | str:
    """The reusable BackupSchedule body captured before the pause; '' when there is no schedule."""
    if not resources:
        return ""
    metadata = resources[0].get("metadata") or {}
    return {
        "apiVersion": "cluster.open-cluster-management.io/v1beta1",
        "kind": "BackupSchedule",
        "metadata": {
            "name": metadata.get("name", ""),
            "namespace": metadata.get("namespace", _BACKUP_NAMESPACE),
            "labels": metadata.get("labels", {}),
            "annotations": metadata.get("annotations", {}),
        },
        "spec": resources[0].get("spec", {}),
    }


def _discovered_inputs(mode: str, args: Mapping) -> dict:
    """What the pause may use: in execute, native check mode included, only live reads."""
    preview = mode in PREVIEW_MODES
    mch = _read_resources(args.get("mch_live"), args.get("mch_fixture"), preview=preview, what="MultiClusterHub")
    schedules = _read_resources(
        args.get("backup_schedules_live"),
        args.get("backup_schedules_fixture"),
        preview=preview,
        what="BackupSchedule",
    )
    return {
        "mch": mch,
        "backup_schedules": schedules,
        "saved_backup_schedule": _saved_body(schedules["resources"]),
    }


def _same(left: Any, right: Any) -> bool:
    return json.dumps(left, sort_keys=True, default=str) == json.dumps(right, sort_keys=True, default=str)


def _object_name(resource: Any) -> Any:
    return ((resource or {}).get("metadata") or {}).get("name")


def _paused_result(mode: str, discovery: Mapping, args: Mapping) -> dict:
    """The pause result of this entry, once its planner and any PATCH are known to have run."""
    planned = args.get("operation")
    if not isinstance(planned, Mapping) or planned.get("failed") or planned.get("skipped"):
        raise _producer_refusal("BackupSchedule pause plan")
    operation = planned.get("operation")
    action = operation.get("action") if isinstance(operation, Mapping) else None
    if action not in ("none", "patch"):
        raise _producer_refusal("BackupSchedule pause plan")
    if action == "patch" and mode == "execute":
        patched = args.get("patch_results")
        results = patched.get("results") if isinstance(patched, Mapping) else None
        expected = [_object_name(resource) for resource in discovery["backup_schedules"]["resources"]]
        if (
            not isinstance(results, list)
            or any(not isinstance(item, Mapping) or item.get("failed") or item.get("skipped") for item in results)
            or [_object_name(item.get("item")) for item in results] != expected
        ):
            raise _producer_refusal("BackupSchedule PATCH")
    result = args.get("result")
    if not isinstance(result, Mapping) or not _same(result.get("operation"), operation):
        raise _producer_refusal("BackupSchedule pause result")
    return dict(result)
