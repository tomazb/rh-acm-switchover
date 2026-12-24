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

from ansible_collections.tomazb.acm_switchover.plugins.module_utils.argocd import is_autosync_enabled
from ansible_collections.tomazb.acm_switchover.plugins.plugin_utils.protected_inputs import (
    REFUSAL_PROOF,
    ProtectedInputRefusal,
    nearest_include_role,
    task_in_collection_role,
)

PREVIEW_MODES = frozenset({"dry_run", "validate"})


def proof_refusal(what: str) -> ProtectedInputRefusal:
    return ProtectedInputRefusal(
        REFUSAL_PROOF,
        f"Refusing {what}: this role entry has no current proof that its own earlier steps ran. "
        "Run the role from its entry point rather than from a task file or a task inside it.",
    )


def _scope(task: Any, invocation: str, anchor: Any) -> str:
    """A digest of the ansible-playbook process, the play of ``task`` and ``anchor``."""
    play_uuid = getattr(task.get_play(), "_uuid", None)
    if not (invocation and isinstance(play_uuid, str) and isinstance(anchor, str) and anchor):
        raise proof_refusal("an internal proof")
    return hashlib.sha256(f"{invocation}|{play_uuid}|{anchor}".encode()).hexdigest()


def entry_scope(task: Any, invocation: str, role: Any = None) -> str:
    """The scope of ``role``, by default the role entry of ``task`` itself.

    The engine builds one Role object for each static role entry and for each include_role.
    """
    return _scope(task, invocation, getattr(role or getattr(task, "_role", None), "_uuid", None))


def _entered_at(role: Any) -> str:
    """The task file ``role`` was entered at, without its extension."""
    return str(role._from_files.get("tasks") or "main").removesuffix(".yml")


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
_DIRECT_DISCOVERY = "discover_resources"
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
        if operation == "discovered" and _entered_at(task._role) == _DIRECT_DISCOVERY:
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


# --- Argo CD discovery and re-pause recovery ---------------------------------------------

ARGOCD_ROLE = "argocd_manage"
_RECOVERY_FILE = "repause_recovery"
_ARGOCD_DISCOVERY = "argocd_discovery"
_REPLAY = "argocd_repause_attempt"
_KEY_REPAUSE = "argocd_repause_required"
_KEY_RUN_ID = "argocd_run_id"

#: The operations of ``argocd_proof`` and the arguments each takes.
ARGOCD_OPERATIONS = {
    "discovered": frozenset({"hub", "status", "applications"}),
    "require": frozenset({"hub", "discovery"}),
    "begin": frozenset({"checkpoint", "phase"}),
    "attest": frozenset({"hub", "discovery", "replay", "run_id", "target", "pause_results", "post_pause"}),
}


def _text(value: Any) -> str:
    """A value as the roles' templates write it into annotations and checkpoints."""
    return "" if value is None else str(value)


def _identity(application: Any) -> list:
    metadata = (application or {}).get("metadata") or {}
    return [_text(metadata.get("namespace")), _text(metadata.get("name"))]


def _recovery_entry(task: Any) -> bool:
    return task_in_collection_role(task, ARGOCD_ROLE) and _entered_at(task._role) == _RECOVERY_FILE


def _recovery_parent(task: Any) -> Any:
    """The recovery role entry whose include runs ``task`` for one hub, or None.

    Only the whole role counts: the recovery also runs ``tasks_from: discover`` ahead of it.
    """
    include = nearest_include_role(task)
    parent = getattr(include, "_parent_role", None)
    if (
        parent is None
        or getattr(include, "_role_path", None) != task._role._role_path
        or parent._role_path != task._role._role_path
        or _entered_at(parent) != _RECOVERY_FILE
        or _entered_at(task._role) != "main"
    ):
        return None
    return parent


def argocd_operation(task: Any, args: Mapping, *, mode: str, configured_hubs: Any, invocation: str) -> dict:
    """Run one of the argocd_manage role's internal evidence operations, except ``begin``.

    ``discovered`` seals the Applications this role entry read from a hub. ``require`` lets the
    pause or resume of this entry act only on that read. ``attest`` adds this hub's proved
    outcome to the re-pause replay that included the role. A preview changes nothing, so it
    seals and requires nothing; outside a replay there is nothing to attest. An advisory entry
    seals its failed read as ``error``, so that its resume can name the obligation it leaves.
    """
    if not task_in_collection_role(task, ARGOCD_ROLE):
        raise ProtectedInputRefusal(
            REFUSAL_PROOF, "Refusing Argo CD evidence outside this collection's argocd_manage role."
        )
    if mode in PREVIEW_MODES:
        return {}
    operation, hub, entry = args["argocd_proof"], args.get("hub"), {"id": "", "scope": entry_scope(task, invocation)}
    if operation == "discovered":
        status, applications = args.get("status"), args.get("applications")
        if status not in ("ok", "absent", "error") or not isinstance(applications, list):
            raise proof_refusal("the Argo CD discovery of this hub")
        syncing = [_identity(application) for application in applications if is_autosync_enabled(application)]
        return {"proof": seal(_ARGOCD_DISCOVERY, entry, hub=hub, status=status, syncing=syncing)}
    discovery = require_sealed(args.get("discovery"), _ARGOCD_DISCOVERY, entry, "an Argo CD action on this hub")
    if discovery["hub"] != hub:
        raise proof_refusal("an Argo CD action on this hub")
    if operation == "require":
        return {}
    parent = _recovery_parent(task)
    if parent is None:
        return {}
    replay = current_attempt(args.get("replay"), _REPLAY, entry_scope(task, invocation, parent))
    if replay is None or hub not in replay["hubs"] or hub in replay["outcomes"]:
        raise proof_refusal("the Argo CD re-pause of this hub")
    if not _same_target(args.get("target"), (configured_hubs or {}).get(hub)):
        raise proof_refusal("the Argo CD re-pause of a hub that acm_switchover_hubs does not name")
    outcome = _repause_outcome(discovery, args)
    return {"proof": {**replay, "outcomes": {**replay["outcomes"], hub: outcome}}}


def _same_target(target: Any, configured: Any) -> bool:
    if not isinstance(target, Mapping) or not isinstance(configured, Mapping):
        return False
    fields = [(_text(target.get(key)), _text(configured.get(key))) for key in ("kubeconfig", "context")]
    return all(left.strip() and left == right for left, right in fields)


def _loop_results(register: Any) -> list:
    """The results of a loop that ran; a skipped or failed item proves nothing."""
    results = register.get("results") if isinstance(register, Mapping) else None
    return [
        item
        for item in (results if isinstance(results, list) else [])
        if isinstance(item, Mapping) and not item.get("skipped") and not item.get("failed")
    ]


def _repause_outcome(discovery: Mapping, args: Mapping) -> dict:
    """This hub's outcome: absent, already paused, or paused by this replay and read back."""
    if discovery["status"] == "error":
        raise proof_refusal("the Argo CD re-pause of this hub")
    if discovery["status"] == "absent":
        return {"outcome": "absent", "run_id": ""}
    if not discovery["syncing"]:
        return {"outcome": "already_paused", "run_id": ""}
    run_id = _text(args.get("run_id"))
    paused = [_identity(result.get("item")) for result in _loop_results(args.get("pause_results"))]
    verified = [
        _identity(result.get("item"))
        for result in _loop_results(args.get("post_pause"))
        if len(result.get("resources") or []) == 1 and not is_autosync_enabled(result["resources"][0])
    ]
    if not run_id or paused != discovery["syncing"] or verified != discovery["syncing"]:
        raise proof_refusal("the Argo CD re-pause of this hub")
    return {"outcome": "paused", "run_id": run_id}


def _operational_data(checkpoint: Mapping) -> Mapping:
    data = checkpoint.get("operational_data")
    return data if isinstance(data, Mapping) else {}


def _obligation(checkpoint: Mapping, path: str) -> dict:
    """What a replay is bound to in the checkpoint file it read."""
    data = _operational_data(checkpoint)
    return {
        "path": path,
        "marker": data.get(_KEY_REPAUSE),
        "operation_identity": checkpoint.get("operation_identity"),
        "run_id": _text(data.get(_KEY_RUN_ID)),
    }


def _expected_hubs(operation: Mapping, *, templar: Any = None) -> list:
    """The hubs a replay re-pauses, as repause_recovery.yml selects them."""
    raw = operation.get("restore_only", False)
    rendered = templar.template(raw) if templar is not None and isinstance(raw, str) else raw
    restore_only = _text(rendered).lower() in ("true", "yes", "on", "1")
    return ["secondary"] if restore_only else ["primary", "secondary"]


def begin_repause(
    task: Any, checkpoint: Mapping, path: str, *, phase: Any, operation: Mapping, invocation: str, templar: Any = None
) -> dict:
    """A fresh replay attempt for the re-pause marker the checkpoint file records for ``phase``."""
    if not _recovery_entry(task):
        raise proof_refusal("the Argo CD re-pause")
    obligation = _obligation(checkpoint, path)
    marker = obligation["marker"]
    if not isinstance(marker, Mapping) or not phase or marker.get("failed_phase") != phase:
        raise proof_refusal("an Argo CD re-pause that the checkpoint does not record")
    scope = entry_scope(task, invocation)
    return issue_attempt(
        _REPLAY, scope, obligation=obligation, hubs=_expected_hubs(operation, templar=templar), outcomes={}
    )


def discharge_repause(
    task: Any,
    replay: Any,
    checkpoint: Mapping,
    path: str,
    *,
    operation: Mapping,
    invocation: str,
    templar: Any = None,
) -> dict:
    """The run ID binding of a complete replay, for the marker clear; otherwise refuse.

    Complete means: begun by this recovery entry, for the obligation the file still records, with
    a proved outcome for exactly the hubs of this operation, all paused under one run ID.
    """
    attempt = None
    if _recovery_entry(task):
        attempt = current_attempt(replay, _REPLAY, entry_scope(task, invocation))
    if attempt is None or attempt["hubs"] != _expected_hubs(operation, templar=templar):
        raise proof_refusal("to clear the Argo CD re-pause marker")
    if not _same(attempt["obligation"], _obligation(checkpoint, path)):
        raise _clear_refusal("the checkpoint changed since this re-pause began")
    if sorted(attempt["outcomes"]) != sorted(attempt["hubs"]):
        raise _clear_refusal("not every hub proved its re-pause")
    recorded = attempt["obligation"]["run_id"]
    used = {outcome["run_id"] for outcome in attempt["outcomes"].values() if outcome["outcome"] == "paused"}
    if len(used | ({recorded} if recorded else set())) > 1:
        raise _clear_refusal("the hubs were re-paused under different run IDs")
    return {"run_id": recorded or next(iter(used), ""), "scope": _scope(task, invocation, path)}


def _clear_refusal(why: str) -> ProtectedInputRefusal:
    return ProtectedInputRefusal(
        REFUSAL_PROOF, f"Refusing to clear the Argo CD re-pause marker: {why}. The marker is kept; run again."
    )


def require_bound_run_id(
    task: Any, checkpoint: Mapping, path: str, *, written: Any, binding: Any, invocation: str
) -> None:
    """Refuse a phase write of a run ID other than the one a re-pause obligation binds.

    A recorded marker binds the write to the recorded run ID; the replay that just cleared it,
    in this play and for this file, binds it to the run ID that replay used.
    """
    written = _text(written)
    data = _operational_data(checkpoint)
    bound = {_text(data.get(_KEY_RUN_ID))} if _KEY_REPAUSE in data else set()
    if isinstance(binding, Mapping) and binding.get("scope") == _scope(task, invocation, path):
        bound.add(_text(binding.get("run_id")))
    if written and bound - {"", written}:
        raise ProtectedInputRefusal(
            REFUSAL_PROOF,
            "Refusing to record an Argo CD run ID other than the one the recorded re-pause belongs to. "
            "The checkpoint is unchanged.",
        )
