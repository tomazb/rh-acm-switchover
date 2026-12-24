# SPDX-License-Identifier: MIT
"""Runtime helpers and ActionModule for the checkpoint_phase action plugin."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from collections.abc import Mapping
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path

import yaml
from ansible.errors import AnsibleActionFail
from ansible.plugins.action import ActionBase

from ansible_collections.tomazb.acm_switchover.plugins.module_utils.checkpoint import (
    CHECKPOINT_BACKEND_FILE,
    CHECKPOINT_DEFAULT_PATH,
    CHECKPOINT_REPORT_KIND_JSON,
    CHECKPOINT_VALID_STATUSES,
    JOURNAL_RESCUE_PHASES,
    KEY_ARGOCD_REPAUSE_REQUIRED,
    KEY_ARGOCD_RUN_ID,
    KEY_MIGRATION_BACKUPS,
    KNOWN_PHASES,
    SCHEMA_VERSION,
    CheckpointIdentityMismatch,
    argocd_discovery_namespaces,
    build_checkpoint_record,
    build_operation_identity,
    check_migration_fail,
    check_migration_reset,
    check_migration_rewind,
    check_pre_freeze_entry,
    checkpoint_facts,
    checkpoint_structure_error,
    clear_argocd_repause_required,
    coerce_bool,
    has_migration_backups,
    is_unsafe_legacy_checkpoint,
    normalize_operation_identity,
    record_argocd_repause_required,
    record_migration_backups,
    record_resume_start_phase,
    record_teardown_phase,
    reset_completed_phases_from,
    should_resume_phase,
    split_resource_key,
    teardown_records,
    validate_operation_identity,
)
from ansible_collections.tomazb.acm_switchover.plugins.module_utils.validation import (
    ValidationError,
    validate_context_name,
    validate_report_artifact_path,
)
from ansible_collections.tomazb.acm_switchover.plugins.plugin_utils.attempt_proofs import (
    ARGOCD_OPERATIONS,
    PRIMARY_PREP_OPERATIONS,
    PRIMARY_PREP_ROLE,
    argocd_operation,
    begin_repause,
    discharge_repause,
    primary_prep_operation,
    primary_prep_transition_attempt,
    proof_refusal,
    require_bound_run_id,
)
from ansible_collections.tomazb.acm_switchover.plugins.plugin_utils.execution_mode import (
    known_execution_mode,
    rendered_execution_mode,
)
from ansible_collections.tomazb.acm_switchover.plugins.plugin_utils.k8s_auth_env import (
    CHECK_INCOMPLETE_MESSAGE,
    CHECK_MODULE,
    k8s_auth_env_check_refusal,
    k8s_auth_env_task_refusal,
)
from ansible_collections.tomazb.acm_switchover.plugins.plugin_utils.protected_inputs import (
    REFUSAL_PROOF,
    ProtectedInputRefusal,
    admission_refusal,
    confirmation_refusal,
    decommission_authorization,
    decommission_confirmed,
    effective_operation,
    raise_action_refusal,
    rescued_refusal,
    task_in_collection_role,
)

# The fact that fences an applied reset_from for the rest of the invocation.
REWIND_FENCE_FACT = "_acm_switchover_rewind_consumed"
# The fact that keeps the first resumed phase of the invocation as the recorded start.
RESUME_RECORDED_FACT = "_acm_switchover_resume_recorded"
# The registered result of the re-pause marker clear, which binds the run ID the phase records (#517).
REPAUSE_CLEARED_REGISTER = "_argocd_repause_cleared"
# What the primary_prep role passes its own enter and pass, to bind them to its current attempt (#517).
PRIMARY_PREP_BINDING_ARGS = ("primary_prep_attempt", "primary_prep_entry", "primary_prep_pause")


def _process_start(pid: int) -> str:
    """When process ``pid`` started, in a form no later process reusing the PID shares.

    Linux: the boot id plus the start time in clock ticks since boot (/proc/<pid>/stat
    field 22), so neither PID reuse nor a reboot repeats it. Elsewhere (macOS, the BSDs):
    the start ``ps -o lstart`` reports, rendered in UTC so that no local-time hour repeats
    across a daylight-saving change; a PID is reused only after the PID space wraps, never
    within the second that resolution distinguishes.
    """
    try:
        with open(f"/proc/{pid}/stat", encoding="ascii") as handle:
            # The command name may contain spaces and ')'; the fields after it start at 3.
            starttime = handle.read().rsplit(")", 1)[1].split()[19]
        with open("/proc/sys/kernel/random/boot_id", encoding="ascii") as handle:
            return f"{handle.read().strip()}:{starttime}"
    except (OSError, IndexError):
        pass
    try:
        completed = subprocess.run(
            ["ps", "-o", "lstart=", "-p", str(pid)],
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
            env={**os.environ, "LC_ALL": "C", "TZ": "UTC0"},
        )
    except (OSError, subprocess.SubprocessError) as exc:
        raise RuntimeError(f"Cannot read the start time of the ansible-playbook process {pid}: {exc}") from exc
    start = completed.stdout.strip()
    if completed.returncode != 0 or not start:
        raise RuntimeError(f"Cannot read the start time of the ansible-playbook process {pid}.")
    return f"{start} UTC"


def invocation_id() -> str:
    """The ansible-playbook process this action runs under.

    Action plugins execute in a task worker forked from the playbook process for every
    task, so the worker's own PID changes between tasks while its parent's stays fixed
    for the whole invocation. The parent's start time joins its PID because a fact from
    a persistent fact cache can outlive the process and meet a later one that recycled
    the PID; such a stale fact names another process and fences nothing.
    """
    ppid = os.getppid()
    return f"{ppid}@{_process_start(ppid)}"


# plugins/action/ of the collection these files belong to, installed or in a checkout.
COLLECTION_ROOT = Path(__file__).resolve().parents[2]


def collection_version(root: Path = COLLECTION_ROOT) -> str:
    """The version of the collection this plugin runs from (#646).

    An installed collection carries MANIFEST.json and no galaxy.yml; a source checkout is the
    reverse. Without either the version is unknown, and an empty one would read as a checkpoint
    of an older build, so it fails.
    """
    for name, section in (("MANIFEST.json", "collection_info"), ("galaxy.yml", None)):
        try:
            # JSON is YAML, so one parser reads both.
            metadata = yaml.safe_load((root / name).read_text(encoding="utf-8"))
        except (OSError, ValueError, yaml.YAMLError):
            continue
        if section is not None and isinstance(metadata, Mapping):
            metadata = metadata.get(section)
        version = metadata.get("version") if isinstance(metadata, Mapping) else None
        if isinstance(version, str) and version.strip():
            return version.strip()
    raise AnsibleActionFail(
        f"Cannot read the version of this collection from MANIFEST.json or galaxy.yml in '{root}', so the checkpoint "
        "cannot be bound to it. Install the collection with ansible-galaxy, or use a complete source checkout."
    )


def published_fact(task_vars: Mapping, name: str):
    """A fact an earlier checkpoint task returned. Ansible always keeps it in ansible_facts, and
    as a variable of its own only while fact injection is on (#646)."""
    facts = task_vars.get("ansible_facts")
    if isinstance(facts, Mapping) and name in facts:
        return facts[name]
    return task_vars.get(name)


def build_phase_transition(checkpoint: dict, phase: str, status: str) -> dict:
    """Return a *partial* update dict reflecting a phase transition.

    Appends *phase* to ``completed_phases`` when *status* is ``"pass"`` and the
    phase has not already been recorded. Removes *phase* when *status* is
    ``"reset"`` or ``"fail"`` so a later retry can execute the phase again.

    .. warning::
        This returns only ``completed_phases`` and ``phase_status``. Callers are
        responsible for merging this into the full checkpoint record. Replacing
        the checkpoint wholesale will silently drop ``operational_data``,
        ``errors``, ``report_refs``, and timestamp fields.
    """
    completed = list(checkpoint.get("completed_phases", []))
    if status == "pass" and phase not in completed:
        completed.append(phase)
    elif status in {"fail", "reset"}:
        completed = [completed_phase for completed_phase in completed if completed_phase != phase]
    return {
        "completed_phases": completed,
        "phase_status": status,
    }


class K8sAuthModuleEnvironmentRefused(Exception):
    """The module environment of a live identity read sets K8S_AUTH_* (#669)."""

    def __init__(self, message: str):
        super().__init__(message)
        self.result = {"failed": True, "changed": False, "msg": message}


class ActionModule(ActionBase):
    """Ansible action plugin that reads, updates, and persists checkpoint state.

    Accepts:
        phase (str): switchover phase name
        checkpoint (dict): checkpoint config from ``acm_switchover_execution.checkpoint``
            (keys: ``enabled``, ``backend``, ``path``, ``reset``)
        status (str): one of ``enter``, ``pass``, ``fail``, ``reset``, or ``update`` --
            the mid-phase write of the complete ``migration_backups`` journal in
            ``operational_data``, which moves no phase marker
        error (str, optional): error message to record on ``status: fail``
        report_ref (str, optional): artifact path to record on ``status: pass``
    """

    TRANSFERS_FILES = False
    INITIAL_PHASE = "preflight"
    PROOF_HUBS_EXCLUDES = (
        "clear_argocd_repause",
        "read_facts",
        "teardown_record",
        "standalone_decommission_identity",
    )

    def run(self, tmp=None, task_vars=None):
        super().run(tmp, task_vars)
        task_vars = task_vars or {}

        # #669: before any read, dispatch or checkpoint write, every call refuses K8S_AUTH_* in the
        # controller environment and this task's environment keyword, which the nested
        # kubernetes.core identity read would otherwise take its connection from; such a refused
        # call leaves the checkpoint as it was. Names that only the module interpreter or a remote
        # host adds are checked before each live identity read (_refuse_k8s_auth_in_module_environment),
        # not here: a start past the entry checks (unsupported in 2.0) can record a transition first.
        refusal = k8s_auth_env_task_refusal(self)
        if refusal is not None:
            return refusal

        # #517: extra vars outrank everything the roles write, so a reserved internal name among
        # them is refused next, before any argument check, dispatch or checkpoint access.
        reserved = admission_refusal(self._loader)
        if reserved is not None:
            raise_action_refusal(reserved)

        args = self._task.args
        if "propagate_refusal" in args:
            return self._run_propagate_refusal()
        if "primary_prep_proof" in args:
            return self._run_primary_prep_proof(task_vars=task_vars)
        if "argocd_proof" in args:
            return self._run_argocd_proof(task_vars=task_vars)
        # #681 round 8: checked before any dispatch, so a task that names proof_hubs either runs the
        # read-only comparison or is refused, whatever else it asks for.
        if "proof_hubs" in args and (
            args["proof_hubs"] is None
            or args.get("identity_barrier") is not True
            or not isinstance(args.get("checkpoint"), Mapping)
            or any(name in args for name in self.PROOF_HUBS_EXCLUDES)
        ):
            return {
                "failed": True,
                "msg": (
                    "proof_hubs must be a list of hub roles on a task with identity_barrier: true, "
                    "a checkpoint mapping and no other checkpoint operation."
                ),
            }
        # #646: any other value would run the task as something else, without reading a hub.
        if not isinstance(args.get("identity_barrier", False), bool):
            return {
                "failed": True,
                "msg": f"identity_barrier must be true or false, not {args['identity_barrier']!r}.",
            }
        if "clear_argocd_repause" in args:
            return self._run_clear_argocd_repause(task_vars=task_vars)
        if args.get("read_facts") is True or "teardown_record" in args:
            return self._run_teardown_record_data(task_vars=task_vars)

        phase = args.get("phase", "")
        status = args.get("status", "enter")
        identity_barrier = args.get("identity_barrier") is True
        standalone = args.get("standalone_decommission_identity") is True

        # Mutual exclusion is checked before either mode runs: the two establish
        # different identity shapes (two-hub vs primary-only), so a task asking for
        # both is ambiguous and fails closed rather than silently picking one.
        if identity_barrier and standalone:
            return {
                "failed": True,
                "msg": (
                    "identity_barrier and standalone_decommission_identity are mutually exclusive. "
                    "Use identity_barrier for the two-hub preflight barrier, or "
                    "standalone_decommission_identity for one-hub decommission."
                ),
            }

        if identity_barrier:
            # #681 round 9: entering preflight over a migration journal is refused unless preflight
            # completed, which a direct role entry need not have done. A phase a journal can exist in
            # asks for the comparison alone, so it is accepted only where nothing can be written.
            is_check_mode = getattr(self._play_context, "check_mode", False) is True
            if status != "enter" or not (
                phase == self.INITIAL_PHASE or (phase in JOURNAL_RESCUE_PHASES and is_check_mode)
            ):
                return {
                    "failed": True,
                    "msg": (
                        "identity_barrier requires status=enter and phase=preflight, or, only to compare "
                        "read-only with check_mode: true on the task, phase=activation, post_activation or "
                        "finalization."
                    ),
                }
            return self._run_identity_barrier(tmp=tmp, task_vars=task_vars)

        if standalone:
            # #517: before any standalone state is read or written, also when a tag or start-at-task
            # selects this transition directly. Only the public confirmation counts for a standalone
            # decommission, whatever the operation says; a dry run records nothing.
            if rendered_execution_mode(task_vars, self._templar) != "dry_run" and not decommission_confirmed(
                task_vars, self._templar
            ):
                raise_action_refusal(confirmation_refusal())
            return self._run_standalone_decommission_transition(
                phase=phase,
                status=status,
                tmp=tmp,
                task_vars=task_vars,
            )

        execution_mode = rendered_execution_mode(task_vars, self._templar)
        # Templated booleans reach an action as strings on older ansible-core releases.
        argocd_repause = coerce_bool(args.get("argocd_repause", False))
        if argocd_repause is None or (argocd_repause and (status != "fail" or phase not in JOURNAL_RESCUE_PHASES)):
            return {
                "failed": True,
                "msg": (
                    "argocd_repause must be a boolean and is true only with status: fail of "
                    f"{', '.join(JOURNAL_RESCUE_PHASES)}."
                ),
            }
        primary_prep_attempt = self._primary_prep_attempt(phase=phase, status=status, execution_mode=execution_mode)
        result = self._run_checkpoint_transition(
            phase=phase,
            checkpoint_config=self._task.args.get("checkpoint", {}),
            status=status,
            error=self._task.args.get("error"),
            report_ref=self._task.args.get("report_ref"),
            operational_data=self._task.args.get("operational_data") or {},
            execution_mode=execution_mode,
            is_check_mode=getattr(self._play_context, "check_mode", False) is True,
            task_vars=task_vars,
            expected_operation_identity=None,
            hub_identities=None,
            argocd_repause=argocd_repause,
        )
        if primary_prep_attempt is not None and status == "enter":
            # The role acts on this skip-or-run decision only while it belongs to its own attempt.
            result["primary_prep_attempt"] = primary_prep_attempt
        return result

    @staticmethod
    def _proved(proof, /, *args, **kwargs):
        """Run a proof operation; its refusal fails the task outside the handler, without a chain."""
        try:
            try:
                invocation = invocation_id()
            except RuntimeError:
                raise proof_refusal("an internal proof") from None
            return proof(*args, invocation=invocation, **kwargs)
        except ProtectedInputRefusal as raised:
            refusal = raised
        raise_action_refusal(refusal)

    def _primary_prep_attempt(self, *, phase: str, status: str, execution_mode: str) -> str | None:
        """The current attempt an enter or pass of the primary_prep role belongs to (#517 case 1).

        None for every other transition; a checkpoint task outside the role keeps its behaviour.
        """
        args = self._task.args
        own = phase == PRIMARY_PREP_ROLE and task_in_collection_role(self._task, PRIMARY_PREP_ROLE)
        if own and status in ("enter", "pass"):
            return self._proved(primary_prep_transition_attempt, self._task, args, status=status, mode=execution_mode)
        supplied = [name for name in PRIMARY_PREP_BINDING_ARGS if name in args]
        if supplied:
            raise AnsibleActionFail(
                f"{', '.join(supplied)}: only the primary_prep role's own enter and pass take these arguments."
            )
        return None

    @staticmethod
    def _proof_arguments_failure(args: Mapping, name: str, operations: Mapping) -> dict | None:
        operation = args[name]
        accepted = operations.get(operation) if isinstance(operation, str) else None
        if accepted is None or set(args) - accepted - {name}:
            return {"failed": True, "msg": f"{name} takes one of the role's own operations and its arguments."}
        return None

    def _run_argocd_proof(self, *, task_vars: dict) -> dict:
        """The argocd_manage role's internal evidence operations (#517 case 3); none writes a checkpoint."""
        args = self._task.args
        failure = self._proof_arguments_failure(args, "argocd_proof", ARGOCD_OPERATIONS)
        if failure is not None:
            return failure
        if args["argocd_proof"] == "begin":
            path, failure = self._repause_checkpoint_path("argocd_proof begin")
            if failure is not None:
                return failure
            execution_mode = rendered_execution_mode(task_vars, self._templar)
            is_non_mutating = getattr(self._play_context, "check_mode", False) is True or execution_mode in {
                "dry_run",
                "validate",
            }
            checkpoint_data = self._load_checkpoint(path, preserve_corrupt=not is_non_mutating)
            if checkpoint_data.get("failed"):
                return checkpoint_data
            replay = self._proved(
                begin_repause,
                self._task,
                checkpoint_data,
                path,
                phase=args.get("phase"),
                operation=effective_operation(task_vars, self._templar),
                templar=self._templar,
            )
            return {"changed": False, "proof": replay}
        outcome = self._proved(
            argocd_operation,
            self._task,
            args,
            mode=rendered_execution_mode(task_vars, self._templar),
            configured_hubs=self._templar.template(task_vars.get("acm_switchover_hubs")),
        )
        return {"changed": False, **outcome}

    def _repause_checkpoint_path(self, operation: str) -> tuple[str, dict | None]:
        """The validated absolute path of the enabled checkpoint that holds the re-pause marker."""
        checkpoint_config = self._task.args.get("checkpoint")
        if not isinstance(checkpoint_config, Mapping) or coerce_bool(checkpoint_config.get("enabled")) is not True:
            return "", {
                "failed": True,
                "msg": f"Refusing {operation} because checkpointing is disabled; the marker lives there.",
            }
        backend = checkpoint_config.get("backend", CHECKPOINT_BACKEND_FILE)
        path = checkpoint_config.get("path", CHECKPOINT_DEFAULT_PATH)
        if backend != CHECKPOINT_BACKEND_FILE:
            return "", {"failed": True, "msg": f"Invalid checkpoint backend '{backend}'. Expected: file."}
        try:
            validate_report_artifact_path(path)
        except ValidationError as exc:
            return "", {"failed": True, "msg": str(exc)}
        return os.path.abspath(path), None

    def _run_primary_prep_proof(self, *, task_vars: dict) -> dict:
        """The primary_prep role's internal evidence operations; they never reach a checkpoint."""
        args = self._task.args
        failure = self._proof_arguments_failure(args, "primary_prep_proof", PRIMARY_PREP_OPERATIONS)
        if failure is not None:
            return failure
        mode = rendered_execution_mode(task_vars, self._templar)
        return {"changed": False, **self._proved(primary_prep_operation, self._task, args, mode=mode)}

    def _run_propagate_refusal(self) -> dict:
        """Re-raise a policy refusal a rescue caught, keeping its result discriminator (#517).

        A rescue that re-raised with ``ansible.builtin.fail`` would hand an enclosing rescue an
        ordinary failure, which it could treat as an operational fault and recover from.
        """
        refusal = rescued_refusal(self._task.args.get("propagate_refusal"))
        if refusal is None or set(self._task.args) != {"propagate_refusal"}:
            return {
                "failed": True,
                "msg": "propagate_refusal takes only the code and msg of a rescued policy refusal.",
            }
        raise_action_refusal(refusal)

    def _run_clear_argocd_repause(self, *, task_vars: dict) -> dict:
        """Discharge the Argo CD re-pause marker after the retry re-paused (amendment 2.2 rule 3).

        Owns no phase transition: only the marker and updated_at change. The journal is
        never read or validated, so the marker clears over an invalid journal too.
        Non-mutating modes write nothing. #517: a recorded marker clears only with the proof
        that this recovery re-paused every hub; the result binds the run ID it used.
        """
        args = self._task.args
        if args.get("clear_argocd_repause") is not True or any(
            name in args for name in ("phase", "status", "operational_data", "read_facts", "teardown_record")
        ):
            return {
                "failed": True,
                "msg": "clear_argocd_repause must be true and accepts only the checkpoint configuration.",
            }
        path, failure = self._repause_checkpoint_path("clear_argocd_repause")
        if failure is not None:
            return failure
        execution_mode = rendered_execution_mode(task_vars, self._templar)
        is_non_mutating = getattr(self._play_context, "check_mode", False) is True or execution_mode in {
            "dry_run",
            "validate",
        }

        checkpoint_data = self._load_checkpoint(path, preserve_corrupt=not is_non_mutating)
        if checkpoint_data.get("failed"):
            return checkpoint_data
        if is_non_mutating:
            return {"changed": False, "checkpoint": checkpoint_data}
        if not checkpoint_data.get("operation_identity"):
            return self._missing_operation_identity_failure(checkpoint_data)
        previous = deepcopy(checkpoint_data)
        try:
            changed = clear_argocd_repause_required(checkpoint_data)
        except ValueError as exc:
            return {"failed": True, "msg": str(exc)}
        binding = {}
        if changed:
            binding = self._proved(
                discharge_repause,
                self._task,
                args.get("replay"),
                previous,
                path,
                operation=effective_operation(task_vars, self._templar),
                templar=self._templar,
            )
            checkpoint_data["updated_at"] = datetime.now(timezone.utc).isoformat()
            save_result = self._save_checkpoint(path, checkpoint_data)
            if save_result is not None and save_result.get("failed"):
                # A failed clear may already be visible, so the marker is written back, as the
                # Python CLI restages it for its next flush; the obligation is never discharged.
                restore_result = self._save_checkpoint(path, previous)
                if restore_result is not None and restore_result.get("failed"):
                    return {
                        "failed": True,
                        "msg": (
                            f"{save_result['msg']} Writing the re-pause marker back also failed "
                            f"({restore_result['msg']}); the re-pause marker is indeterminate. The re-pause itself "
                            "succeeded; inspect the checkpoint before retrying."
                        ),
                    }
                return {
                    "failed": True,
                    "msg": f"{save_result['msg']} The re-pause marker was written back; the retry re-pauses again.",
                }
        return {"changed": changed, "checkpoint": checkpoint_data, "argocd_run_id_binding": binding}

    @staticmethod
    def _coerce_checkpoint_flag(checkpoint_config: Mapping, key: str) -> tuple[bool | None, dict | None]:
        raw = checkpoint_config.get(key, False)
        coerced = coerce_bool(raw)
        if coerced is None:
            return None, {
                "failed": True,
                "msg": f"Invalid checkpoint.{key} value {raw!r}. Expected a boolean.",
            }
        return coerced, None

    def _run_teardown_record_data(self, *, task_vars: dict) -> dict:
        """Read checkpoint facts or persist one validated teardown record.

        This path owns no phase transition. It preserves the caller's phase,
        completion list, phase status, and operation identity byte for byte.
        """
        args = self._task.args
        read_facts = args.get("read_facts") is True
        has_record = "teardown_record" in args
        if read_facts and has_record:
            return {
                "failed": True,
                "msg": "read_facts and teardown_record are mutually exclusive.",
            }
        if any(name in args for name in ("phase", "status", "operational_data")):
            return {
                "failed": True,
                "msg": "Checkpoint fact and teardown-record operations do not accept phase, status, or operational_data.",
            }

        checkpoint_config = args.get("checkpoint")
        if not isinstance(checkpoint_config, Mapping):
            checkpoint_config = {}
        enabled, enabled_error = self._coerce_checkpoint_flag(checkpoint_config, "enabled")
        if enabled_error is not None:
            return enabled_error
        # Reading facts saves nothing in any mode, and the playbooks do it before their input check,
        # which reports a wrong mode.
        execution_mode = None if read_facts else rendered_execution_mode(task_vars, self._templar)
        is_check_mode = getattr(self._play_context, "check_mode", False) is True
        is_non_mutating = read_facts or is_check_mode or execution_mode in {"dry_run", "validate"}

        if has_record and not is_non_mutating and task_in_collection_role(self._task, "decommission"):
            # #517: the record moves a durable teardown on, so it needs the authorization of the
            # delete of its own kind, before the checkpoint is read.
            record = args["teardown_record"]
            parts = split_resource_key(record.get("key")) if isinstance(record, Mapping) else None
            kind = parts[1] if parts else None
            if not decommission_authorization(self._task, task_vars, kind=kind, templar=self._templar):
                raise_action_refusal(confirmation_refusal())

        if not enabled:
            if has_record and not is_non_mutating:
                return self._missing_operation_identity_failure({})
            return {"changed": False, "checkpoint": {}, "facts": checkpoint_facts({})}

        backend = checkpoint_config.get("backend", CHECKPOINT_BACKEND_FILE)
        path = checkpoint_config.get("path", CHECKPOINT_DEFAULT_PATH)
        if backend != CHECKPOINT_BACKEND_FILE:
            return {
                "failed": True,
                "msg": f"Invalid checkpoint backend '{backend}'. Expected: file.",
            }
        try:
            validate_report_artifact_path(path)
        except ValidationError as exc:
            return {"failed": True, "msg": str(exc)}

        checkpoint_data = self._load_checkpoint(path, preserve_corrupt=False)
        if checkpoint_data.get("failed"):
            return checkpoint_data
        if has_record and checkpoint_data.get("schema_version") != SCHEMA_VERSION:
            # A teardown record authorizes a delete, so it needs the hubs a compared identity names.
            return self._uncompared_schema_failure(checkpoint_data)
        try:
            # This data route supplies mutation authority. Keep the general facts
            # facade tolerant for reporting callers, but reject malformed persisted
            # operational_data before exposing an empty record map here.
            teardown_records(checkpoint_data)
            facts = checkpoint_facts(checkpoint_data)
        except ValueError as exc:
            return {"failed": True, "msg": str(exc)}
        if is_non_mutating:
            return {"changed": False, "checkpoint": checkpoint_data, "facts": facts}

        if not checkpoint_data.get("operation_identity"):
            return self._missing_operation_identity_failure(checkpoint_data)
        record = args.get("teardown_record")
        if not isinstance(record, Mapping):
            return {"failed": True, "msg": "teardown_record must be a mapping."}
        allowed = {
            "key",
            "expected_uid",
            "phase",
            "observed_at",
            "resource_versions",
            "absence_proofs",
            "operator_deployment",
            "operator_identity_unavailable",
        }
        unknown = set(record) - allowed
        if unknown:
            return {
                "failed": True,
                "msg": f"teardown_record carries unknown fields {sorted(unknown)}.",
            }
        if any(name not in record for name in ("key", "expected_uid", "phase")):
            return {
                "failed": True,
                "msg": "teardown_record requires key, expected_uid, and phase.",
            }

        before_operational_data = deepcopy(checkpoint_data.get("operational_data"))
        try:
            record_teardown_phase(
                checkpoint_data,
                record["key"],
                record["expected_uid"],
                record["phase"],
                observed_at=record.get("observed_at"),
                resource_versions=record.get("resource_versions"),
                absence_proofs=record.get("absence_proofs"),
                operator_deployment=record.get("operator_deployment"),
                operator_identity_unavailable=record.get("operator_identity_unavailable"),
            )
        except ValueError as exc:
            return {"failed": True, "msg": str(exc)}

        changed = checkpoint_data.get("operational_data") != before_operational_data
        if changed:
            checkpoint_data["updated_at"] = datetime.now(timezone.utc).isoformat()
            save_result = self._save_checkpoint(path, checkpoint_data)
            if save_result is not None and save_result.get("failed"):
                return save_result
        return {
            "changed": changed,
            "checkpoint": checkpoint_data,
            "facts": checkpoint_facts(checkpoint_data),
        }

    def _run_identity_barrier(self, *, tmp, task_vars: dict) -> dict:
        args = self._task.args
        hubs = args.get("hubs")
        operation = args.get("operation")
        execution = args.get("execution")
        test_overrides = args.get("test_overrides")
        checkpoint_config = args.get("checkpoint")
        if not isinstance(hubs, Mapping):
            hubs = {}
        if not isinstance(operation, Mapping):
            operation = {}
        if not isinstance(execution, Mapping):
            execution = {}
        if not isinstance(test_overrides, Mapping):
            test_overrides = {}
        if not isinstance(checkpoint_config, Mapping):
            checkpoint_config = {}

        execution_mode = known_execution_mode(execution.get("mode", "execute"))
        # Ansible drops an omitted mode from the argument, and the default above would hide it.
        rendered_execution_mode(task_vars, self._templar)

        restore_only = operation.get("restore_only") is True
        required_roles = ("secondary",) if restore_only else ("primary", "secondary")
        # #681 round 4: a failure rescue passes the hubs its recovery writers target as a
        # literal proof_hubs list. The operation alone decides which hubs its identity binds,
        # so a rescue that writes to a hub outside that identity (switchover.yml's primary
        # writers after a restore-only operation) would otherwise be authorised by a proof of
        # the secondary alone. Such a hub has no recorded identity to prove: refused before any
        # read.
        proof_hubs = args.get("proof_hubs")
        proof_hubs_failure = self._proof_hubs_failure(proof_hubs, required_roles)
        if proof_hubs_failure is not None:
            return proof_hubs_failure
        validated_hubs = {}
        for role in required_roles:
            hub = hubs.get(role)
            if not isinstance(hub, Mapping):
                return self._identity_failure(role)
            context = hub.get("context")
            if not isinstance(context, str):
                return self._identity_failure(role)
            try:
                validate_context_name(context)
            except ValidationError:
                return self._identity_failure(role)
            validated_hubs[role] = {
                "context": context,
                "kubeconfig": hub.get("kubeconfig"),
            }

        if not restore_only and validated_hubs["primary"]["context"] == validated_hubs["secondary"]["context"]:
            return {
                "failed": True,
                "msg": "Primary and secondary Kubernetes context names must differ for a normal two-hub switchover.",
            }

        override_configured = execution_mode in {"validate", "dry_run"} and "non_live_hub_identities" in test_overrides
        override_identities = test_overrides.get("non_live_hub_identities") if override_configured else None
        trusted_uids = {}
        for role in required_roles:
            if override_configured:
                role_identity = override_identities.get(role) if isinstance(override_identities, Mapping) else None
                override_uid = role_identity.get("cluster_uid") if isinstance(role_identity, Mapping) else None
                try:
                    trusted_uids[role] = self._validated_namespace_uid(
                        role,
                        {"resources": [{"metadata": {"uid": override_uid}}]},
                    )
                except ValidationError:
                    return self._identity_failure(role)
            else:
                try:
                    trusted_uids[role] = self._read_live_namespace_uid(
                        role,
                        validated_hubs[role],
                        task_vars,
                        tmp,
                    )
                except K8sAuthModuleEnvironmentRefused as refused:
                    return refused.result
                except ValidationError:
                    return self._identity_failure(role)

        if not restore_only and trusted_uids["primary"] == trusted_uids["secondary"]:
            return {
                "failed": True,
                "msg": (
                    "Primary and secondary hubs resolve to the same physical Kubernetes cluster. "
                    "Refusing the normal two-hub switchover."
                ),
            }

        identity_summary = {role: {"cluster_uid": trusted_uids[role]} for role in required_roles}
        enabled, enabled_error = self._coerce_checkpoint_flag(checkpoint_config, "enabled")
        if enabled_error is not None:
            return enabled_error
        if not enabled:
            return {
                "changed": False,
                "skipped_phase": False,
                "facts": {},
                "hub_identities": identity_summary,
            }

        is_check_mode = getattr(self._play_context, "check_mode", False) is True
        # Outside check mode the transition below can bind the live identity it just read, so the
        # proof would accept its own record instead of an earlier binding.
        if proof_hubs is not None and not is_check_mode:
            return {
                "failed": True,
                "msg": "proof_hubs compares with the checkpoint read-only: set check_mode: true on the task.",
            }
        phase = args["phase"]
        compares_only = proof_hubs is not None or phase != self.INITIAL_PHASE
        if not compares_only and (is_check_mode or execution_mode == "dry_run"):
            reset, reset_error = self._coerce_checkpoint_flag(checkpoint_config, "reset")
            if reset_error is not None:
                return reset_error
            if reset:
                return {
                    "failed": True,
                    "msg": (
                        "checkpoint.reset: true cannot be combined with dry_run or check mode: a preview never "
                        "discards the checkpoint, so it would report the phases of the old run. Remove "
                        "checkpoint.reset to preview a resume, or name a new checkpoint.path to preview a new run."
                    ),
                }
        # An explicit reset skips the identity comparison, which is all a proof consists of.
        if compares_only:
            checkpoint_config = {**checkpoint_config, "reset": False, "reset_from": ""}

        expected_operation_identity = self._build_trusted_operation_identity(
            hubs=validated_hubs,
            operation=operation,
            trusted_uids=trusted_uids,
        )
        result = self._run_checkpoint_transition(
            phase=phase,
            checkpoint_config=checkpoint_config,
            status="enter",
            error=None,
            report_ref=None,
            operational_data={},
            execution_mode=execution_mode,
            is_check_mode=is_check_mode,
            task_vars=task_vars,
            expected_operation_identity=expected_operation_identity,
            hub_identities=identity_summary,
        )
        if proof_hubs is None or result.get("failed"):
            return result
        return self._unrecorded_proof_hub_failure(result["checkpoint"], proof_hubs) or result

    @classmethod
    def _proof_hubs_failure(cls, proof_hubs, required_roles) -> dict | None:
        """Refuse a malformed proof_hubs, or a listed hub the operation identity does not bind."""
        if proof_hubs is None:
            return None
        if (
            not isinstance(proof_hubs, list)
            or not proof_hubs
            or any(role not in ("primary", "secondary") for role in proof_hubs)
            or len(set(proof_hubs)) != len(proof_hubs)
        ):
            return {
                "failed": True,
                "msg": "proof_hubs must be a non-empty list of distinct hub roles: primary, secondary.",
            }
        for role in proof_hubs:
            if role not in required_roles:
                return cls._unrecorded_hub_failure(role)
        return None

    @classmethod
    def _unrecorded_proof_hub_failure(cls, checkpoint: Mapping, proof_hubs: list) -> dict | None:
        """The transition compared the live hubs with the identity the checkpoint records. A listed
        hub must also be recorded there: a checkpoint that binds no identity for it yet proves
        nothing about the hub the rescue would write to."""
        recorded = checkpoint.get("operation_identity")
        if not isinstance(recorded, Mapping):
            recorded = {}
        for role in proof_hubs:
            if not recorded.get(f"{role}_cluster_uid"):
                return cls._unrecorded_hub_failure(role)
        return None

    @staticmethod
    def _unrecorded_hub_failure(role: str) -> dict:
        return {
            "failed": True,
            "msg": (
                f"The checkpoint records no {role} hub identity, so the {role} hub this failure rescue "
                "writes to cannot be proven. Refused."
            ),
        }

    STANDALONE_PHASE = "decommission"
    # Set by a standalone decommission transition, whose refusals name another way out.
    _standalone_run = False

    def _run_standalone_decommission_transition(self, *, phase: str, status: str, tmp, task_vars: dict) -> dict:
        """Establish and re-prove a PRIMARY-ONLY operation identity for standalone decommission.

        Standalone decommission is a one-hub workflow: there is no secondary hub to
        read, and the two-hub distinctness predicate does not apply. It is entered
        ONLY through the explicit ``standalone_decommission_identity: true`` argument
        and is never inferred from a missing secondary, from the caller, or from the
        shape of an existing checkpoint.

        Every one of the four real statuses carries the freshly built identity as an
        explicit ``expected_operation_identity``, so
        ``_canonical_established_operation_identity`` -- which admits only two-hub and
        secondary-only records -- is never consulted and needs no change.
        """
        self._standalone_run = True
        args = self._task.args

        if phase != self.STANDALONE_PHASE:
            return {
                "failed": True,
                "msg": (f"standalone_decommission_identity requires phase={self.STANDALONE_PHASE}, got '{phase}'."),
            }

        if status == "update":
            return {
                "failed": True,
                "msg": "status: update is not supported for a standalone decommission: it writes no migration journal.",
            }

        if status not in CHECKPOINT_VALID_STATUSES:
            return {
                "failed": True,
                "msg": (f"Invalid checkpoint status '{status}'. Expected one of: enter, pass, fail, reset."),
            }

        checkpoint_config = args.get("checkpoint")
        if not isinstance(checkpoint_config, Mapping):
            checkpoint_config = {}

        enabled, enabled_error = self._coerce_checkpoint_flag(checkpoint_config, "enabled")
        if enabled_error is not None:
            return enabled_error
        reset, reset_error = self._coerce_checkpoint_flag(checkpoint_config, "reset")
        if reset_error is not None:
            return reset_error

        # Refused BEFORE _run_checkpoint_transition, which is where reset is
        # processed. The reset configuration bypasses identity validation:
        # _build_reset_from_checkpoint overwrites operation_identity unconditionally
        # and returns before validation, and validate_operation_identity is skipped
        # whenever has_explicit_reset. Standalone is the first caller that both
        # supplies a primary-only identity and is legal off preflight/enter, so
        # without this a standalone transition could silently overwrite an
        # established TWO-HUB identity with the primary-only one, raising no
        # CheckpointIdentityMismatch.
        if reset or bool(checkpoint_config.get("reset_from")):
            return {
                "failed": True,
                "msg": (
                    "Refusing a standalone decommission checkpoint transition while checkpoint.reset "
                    "or checkpoint.reset_from is set: the reset configuration bypasses operation "
                    "identity validation and could rebind an established identity. Clear both. To "
                    "start a standalone decommission from empty state, remove, rename or repoint "
                    "the checkpoint file at acm_switchover_execution.checkpoint.path -- which "
                    "discards the teardown obligations that record carried."
                ),
            }

        hubs = task_vars.get("acm_switchover_hubs")
        if not isinstance(hubs, Mapping):
            hubs = {}
        primary = hubs.get("primary")
        if not isinstance(primary, Mapping):
            primary = {}
        context = primary.get("context")
        kubeconfig = primary.get("kubeconfig")

        # Explicit routing only. A direct action call bypasses the playbook's assert,
        # so this is checked here too -- and BEFORE any Kubernetes client is built,
        # so an absent kubeconfig can never fall back to an ambient/default context.
        if not isinstance(context, str) or not context.strip():
            return self._standalone_routing_failure("context")
        if not isinstance(kubeconfig, str) or not kubeconfig.strip():
            return self._standalone_routing_failure("kubeconfig")
        try:
            validate_context_name(context)
        except ValidationError:
            return self._standalone_routing_failure("context")

        validated_primary = {"context": context, "kubeconfig": kubeconfig}

        execution_mode = rendered_execution_mode(task_vars, self._templar)
        is_check_mode = getattr(self._play_context, "check_mode", False) is True

        # Non-mutating modes persist no authoritative identity and perform NO
        # identity read at all. Execute mode always reads live; the
        # non_live_hub_identities override stays gated to validate/dry_run on the
        # two-hub barrier and is deliberately not honoured here.
        if execution_mode != "execute" or is_check_mode:
            # Return WITHOUT descending into the transition, mirroring the two-hub
            # barrier's own non-mutating exit.
            #
            # This path must never call _run_checkpoint_transition with
            # expected_operation_identity=None. Doing so consults
            # _canonical_established_operation_identity, which admits only two-hub and
            # secondary-only records and therefore rejects the primary-only identity a
            # real standalone execute run persists -- so a preview of a partially
            # completed standalone decommission would hard-fail, advising the operator
            # to "run the preflight identity barrier first", which a one-hub workflow
            # has no way to run. Passing an empty identity instead is not a fix either:
            # validate_operation_identity would then compare {} against the stored
            # record and raise a mismatch.
            #
            # There is nothing to verify here in any case: verification means proving
            # physical identity, and section 10.3.8 forbids the live read outside
            # execute mode.
            return {
                "changed": False,
                "skipped_phase": False,
                "facts": {},
            }

        try:
            primary_uid = self._read_live_namespace_uid("primary", validated_primary, task_vars, tmp)
        except K8sAuthModuleEnvironmentRefused as refused:
            return refused.result
        except ValidationError:
            return self._standalone_identity_failure()
        expected_operation_identity = self._build_trusted_operation_identity(
            hubs={"primary": validated_primary},
            # Standalone decommission never runs under restore_only.yml, so its durable
            # identity binds to the configured operation only, never the internal
            # restore-only mapping.
            operation=task_vars.get("acm_switchover_operation") or {},
            trusted_uids={"primary": primary_uid},
        )
        identity_summary = {"primary": {"cluster_uid": primary_uid}}

        return self._run_checkpoint_transition(
            phase=phase,
            checkpoint_config=checkpoint_config,
            status=status,
            error=args.get("error"),
            report_ref=args.get("report_ref"),
            operational_data=args.get("operational_data") or {},
            execution_mode=execution_mode,
            is_check_mode=is_check_mode,
            task_vars=task_vars,
            expected_operation_identity=expected_operation_identity,
            hub_identities=identity_summary,
        )

    @staticmethod
    def _standalone_identity_failure() -> dict:
        """One-hub wording. _identity_failure speaks of "the normal two-hub switchover",
        which is actively misleading for an operator decommissioning a single hub."""
        return {
            "failed": True,
            "msg": (
                "Unable to verify the primary hub physical identity from the live kube-system "
                "Namespace UID. Refusing the standalone decommission before any teardown."
            ),
        }

    @staticmethod
    def _standalone_routing_failure(field: str) -> dict:
        return {
            "failed": True,
            "msg": (
                f"Standalone decommission requires an explicit non-empty primary {field} in "
                "acm_switchover_hubs.primary. Refusing to use an implicit or default Kubernetes context."
            ),
        }

    _AUTO_PYTHON_INTERPRETERS = frozenset(
        {
            None,
            "",
            "auto",
            "auto_legacy",
            "auto_silent",
            "auto_legacy_silent",
        }
    )

    def _task_vars_for_controller_module(self, task_vars: dict) -> dict:
        """Ensure nested controller-side modules use a concrete Python interpreter.

        ansible-core 2.16 local-connection auto-discovery frequently selects
        ``/usr/bin/python3``, which commonly lacks the ``kubernetes`` package
        installed beside ansible-core. Identity-barrier live reads then fail
        before any API request. Prefer an explicit inventory/interpreter setting;
        otherwise pin to the playbook controller interpreter.
        """
        effective = dict(task_vars or {})
        configured = effective.get("ansible_python_interpreter")
        if configured in self._AUTO_PYTHON_INTERPRETERS:
            playbook_python = effective.get("ansible_playbook_python")
            if isinstance(playbook_python, str) and playbook_python.strip():
                effective["ansible_python_interpreter"] = playbook_python
            else:
                effective["ansible_python_interpreter"] = sys.executable
        return effective

    def _refuse_k8s_auth_in_module_environment(self, role: str, module_task_vars: dict, tmp) -> None:
        """#669: run the K8S_AUTH_* check module with exactly the task vars of the live read.

        The read's interpreter (``ansible_python_interpreter``) can add ``K8S_AUTH_*`` variables
        the controller does not have. Raises ``K8sAuthModuleEnvironmentRefused`` with the
        module's names-only refusal, or ``ValidationError`` unless the check returns a positive
        clean result (``k8s_auth_env_check_refusal``).
        """
        try:
            result = self._execute_module(
                module_name=CHECK_MODULE,
                module_args={},
                task_vars=module_task_vars,
                tmp=tmp,
            )
        except Exception:
            raise ValidationError(self._identity_failure(role)["msg"]) from None
        refusal = k8s_auth_env_check_refusal(result)
        if refusal is None:
            return
        if refusal["msg"] != CHECK_INCOMPLETE_MESSAGE:
            raise K8sAuthModuleEnvironmentRefused(refusal["msg"])
        # Only a positive clean result counts; anything else fails closed as the identity failure.
        raise ValidationError(self._identity_failure(role)["msg"])

    def _read_live_namespace_uid(self, role: str, hub: Mapping, task_vars: dict, tmp) -> str:
        module_task_vars = self._task_vars_for_controller_module(task_vars)
        self._refuse_k8s_auth_in_module_environment(role, module_task_vars, tmp)
        try:
            result = self._execute_module(
                module_name="kubernetes.core.k8s_info",
                module_args={
                    "api_version": "v1",
                    "kind": "Namespace",
                    "name": "kube-system",
                    "kubeconfig": hub.get("kubeconfig"),
                    "context": hub.get("context"),
                },
                task_vars=module_task_vars,
                tmp=tmp,
            )
        except Exception:
            raise ValidationError(self._identity_failure(role)["msg"]) from None
        return self._validated_namespace_uid(role, result)

    def _validated_namespace_uid(self, role: str, result) -> str:
        message = self._identity_failure(role)["msg"]
        if not isinstance(result, Mapping) or result.get("failed") is True:
            raise ValidationError(message)
        resources = result.get("resources")
        if not isinstance(resources, list) or len(resources) != 1:
            raise ValidationError(message)
        resource = resources[0]
        if not isinstance(resource, Mapping):
            raise ValidationError(message)
        metadata = resource.get("metadata")
        if not isinstance(metadata, Mapping):
            raise ValidationError(message)
        uid = metadata.get("uid")
        if not isinstance(uid, str) or not uid.strip():
            raise ValidationError(message)
        return uid.strip()

    def _build_trusted_operation_identity(
        self,
        hubs: Mapping,
        operation: Mapping,
        trusted_uids: Mapping,
    ) -> dict:
        sanitized_local_hubs = {
            role: {"context": hubs[role]["context"]} for role in ("primary", "secondary") if role in hubs
        }
        trusted_local_hub_identities = {
            role: {"cluster_uid": trusted_uids[role]} for role in ("primary", "secondary") if role in trusted_uids
        }
        return build_operation_identity(
            hubs=sanitized_local_hubs,
            operation=dict(operation),
            collection_version=collection_version(),
            hub_identities=trusted_local_hub_identities,
        )

    @staticmethod
    def _identity_failure(role: str) -> dict:
        return {
            "failed": True,
            "msg": (
                f"Unable to verify the {role} hub physical identity from the live kube-system Namespace UID. "
                "Refusing the normal two-hub switchover."
            ),
        }

    def _run_checkpoint_transition(
        self,
        *,
        phase: str,
        checkpoint_config,
        status: str,
        error,
        report_ref,
        operational_data,
        execution_mode,
        is_check_mode: bool,
        task_vars: dict,
        expected_operation_identity,
        hub_identities,
        argocd_repause: bool = False,
    ) -> dict:
        if not isinstance(checkpoint_config, Mapping):
            checkpoint_config = {}
        is_non_mutating = is_check_mode or execution_mode in {"dry_run", "validate"}

        if status not in CHECKPOINT_VALID_STATUSES:
            return {
                "failed": True,
                "msg": f"Invalid checkpoint status '{status}'. Expected one of: enter, pass, fail, reset, update.",
            }

        if not phase:
            return {
                "failed": True,
                "msg": "Missing required checkpoint phase.",
            }

        if phase not in KNOWN_PHASES:
            valid_phases = ", ".join(KNOWN_PHASES)
            return {
                "failed": True,
                "msg": f"Invalid checkpoint phase '{phase}'. Expected one of: {valid_phases}.",
            }

        enabled, enabled_error = self._coerce_checkpoint_flag(checkpoint_config, "enabled")
        if enabled_error is not None:
            return enabled_error
        reset, reset_error = self._coerce_checkpoint_flag(checkpoint_config, "reset")
        if reset_error is not None:
            return reset_error

        backend = checkpoint_config.get("backend", CHECKPOINT_BACKEND_FILE)
        path = checkpoint_config.get("path", CHECKPOINT_DEFAULT_PATH)
        reset_from = checkpoint_config.get("reset_from")

        if not enabled:
            if status == "update":
                return self._update_argument_failure(
                    checkpoint_config=checkpoint_config,
                    path=path,
                    error=error,
                    report_ref=report_ref,
                    operational_data=operational_data,
                )
            if isinstance(operational_data, Mapping) and KEY_MIGRATION_BACKUPS in operational_data:
                return {
                    "failed": True,
                    "msg": (
                        f"Checkpoint status '{status}' cannot carry the migration journal: it is written only by "
                        "status: update, which validates it as one complete transition."
                    ),
                }
            if status == "enter":
                result = {
                    "changed": False,
                    "checkpoint": {},
                    "skipped_phase": False,
                    "facts": checkpoint_facts({}),
                }
                if hub_identities is not None:
                    result["hub_identities"] = hub_identities
                return result
            result = {
                "changed": False,
                "checkpoint": {},
            }
            if argocd_repause:
                result["argocd_repause_recorded"] = False
            return result

        # #332: an operator rewind rides along in the checkpoint config of every task of
        # the run, but it is applied once per invocation. After the first enter carrying it
        # has been applied and persisted, later enters of the same process treat it as
        # absent, so a phase this run completed is never pruned again. A preview persists
        # neither the fence nor the resume sentinel, so it never needs the identity.
        try:
            invocation = invocation_id() if status == "enter" and not is_non_mutating else None
        except RuntimeError as exc:
            return {"failed": True, "msg": str(exc)}
        rewind_fence = f"{invocation}:{path}:{reset_from}" if invocation and reset_from else None
        if rewind_fence and published_fact(task_vars, REWIND_FENCE_FACT) == rewind_fence:
            reset_from = None
            rewind_fence = None

        if backend not in {CHECKPOINT_BACKEND_FILE}:
            return {
                "failed": True,
                "msg": f"Invalid checkpoint backend '{backend}'. Expected: file.",
            }

        try:
            validate_report_artifact_path(path)
        except ValidationError as exc:
            return {
                "failed": True,
                "msg": str(exc),
            }

        if reset_from and reset_from not in KNOWN_PHASES:
            valid_phases = ", ".join(KNOWN_PHASES)
            return {
                "failed": True,
                "msg": f"Invalid checkpoint reset_from '{reset_from}'. Expected one of: {valid_phases}.",
            }

        if status == "update":
            update_failure = self._update_argument_failure(
                checkpoint_config=checkpoint_config,
                path=path,
                error=error,
                report_ref=report_ref,
                operational_data=operational_data,
            )
            if update_failure is not None:
                return update_failure
        elif isinstance(operational_data, Mapping) and KEY_MIGRATION_BACKUPS in operational_data:
            return {
                "failed": True,
                "msg": (
                    f"Checkpoint status '{status}' cannot carry the migration journal: it is written only by "
                    "status: update, which validates it as one complete transition."
                ),
            }

        has_explicit_reset = reset or bool(reset_from)
        should_reset = reset and status == "enter" and phase == self.INITIAL_PHASE

        if should_reset and not is_check_mode:
            checkpoint_data = build_checkpoint_record(
                phase,
                {},
                operation_identity=expected_operation_identity,
            )
        else:
            checkpoint_data = self._load_checkpoint(path, preserve_corrupt=not is_non_mutating)
        if checkpoint_data.get("failed"):
            return checkpoint_data
        if (
            status != "enter"
            and not is_non_mutating
            and isinstance(operational_data, Mapping)
            and KEY_ARGOCD_RUN_ID in operational_data
        ):
            cleared = task_vars.get(REPAUSE_CLEARED_REGISTER)
            self._proved(
                require_bound_run_id,
                self._task,
                checkpoint_data,
                os.path.abspath(path),
                written=operational_data[KEY_ARGOCD_RUN_ID],
                binding=cleared.get("argocd_run_id_binding") if isinstance(cleared, Mapping) else None,
            )

        if (
            not is_non_mutating
            and phase in JOURNAL_RESCUE_PHASES
            and status in {"pass", "update"}
            and isinstance(checkpoint_data.get("operational_data"), Mapping)
            and KEY_ARGOCD_REPAUSE_REQUIRED in checkpoint_data["operational_data"]
        ):
            raise_action_refusal(
                ProtectedInputRefusal(
                    REFUSAL_PROOF,
                    f"Refusing checkpoint phase '{phase}' {status}: a pending Argo CD re-pause marker "
                    "must be discharged by repause_recovery before phase work or completion can be recorded. "
                    "The checkpoint is unchanged.",
                )
            )

        version_recorded = False
        if expected_operation_identity is not None:
            version_recorded = self._record_collection_version(checkpoint_data, expected_operation_identity)
            version_failure = self._collection_version_failure(checkpoint_data, expected_operation_identity)
            if version_failure is not None:
                return version_failure
            barrier_failure = self._barrier_failure(checkpoint_data, reset_from, expected_operation_identity)
            if barrier_failure is not None:
                return barrier_failure

        if expected_operation_identity is None:
            # Only the preflight identity barrier and a standalone decommission pass an identity,
            # read from the live hubs. Every other transition uses the recorded one, whatever
            # checkpoint.reset or checkpoint.reset_from says, and never writes another (#681).
            established_identity = checkpoint_data.get("operation_identity")
            expected_operation_identity = self._canonical_established_operation_identity(established_identity)
            if expected_operation_identity is None:
                if has_explicit_reset and is_non_mutating:
                    # A previewed reset persists nothing; the entry proof compared the record. The test is
                    # the one that suppresses the saves, so a transition that can save never gets here.
                    expected_operation_identity = {}
                elif is_unsafe_legacy_checkpoint(checkpoint_data) and not has_explicit_reset:
                    # Preserve the existing, more specific unsafe legacy refusal
                    # in _normalize_checkpoint_data.
                    expected_operation_identity = {}
                elif established_identity is not None:
                    return self._missing_operation_identity_failure(checkpoint_data)
                elif checkpoint_data.get("schema_version") == SCHEMA_VERSION and checkpoint_data.get(
                    "completed_phases"
                ):
                    return self._unbound_completed_phases_failure(checkpoint_data)
                elif not is_non_mutating:
                    return self._missing_operation_identity_failure(checkpoint_data)
                else:
                    expected_operation_identity = {}
            if not is_non_mutating and self._rewrites_schema(checkpoint_data, reset_from, status, has_explicit_reset):
                return self._uncompared_schema_failure(checkpoint_data)

        if is_check_mode:
            read_only_failure = self._validate_checkpoint_read_only(
                checkpoint_data=checkpoint_data,
                expected_operation_identity=expected_operation_identity,
                has_explicit_reset=has_explicit_reset,
            )
            if read_only_failure is not None:
                return read_only_failure
            # A full reset rebuilds the checkpoint without reading it, so only a
            # checkpoint that would actually be kept can refuse the reset or rebuild.
            if not should_reset:
                journal_failure = self._migration_journal_reset_failure(
                    checkpoint_data, reset_from, status, phase
                ) or self._legacy_rebuild_failure(checkpoint_data, reset_from, status, has_explicit_reset)
                if journal_failure is not None:
                    return journal_failure
            if status == "update":
                # The execution path refuses an identity it would have to backfill or
                # normalize; the preview refuses the same checkpoints.
                identity = checkpoint_data.get("operation_identity")
                if identity is None or self._canonical_established_operation_identity(identity) != identity:
                    return self._update_identity_failure()
                update_failure = self._apply_migration_update(deepcopy(checkpoint_data), phase, operational_data)
                if update_failure is not None:
                    return update_failure
            if status == "enter":
                already_done = (
                    False if execution_mode == "validate" else not should_resume_phase(checkpoint_data, phase)
                )
                try:
                    facts = checkpoint_facts(checkpoint_data)
                except ValueError as exc:
                    return {"failed": True, "msg": str(exc)}
                result = {
                    "changed": False,
                    "checkpoint": checkpoint_data,
                    "skipped_phase": already_done,
                    "facts": facts,
                }
                if hub_identities is not None:
                    result["hub_identities"] = hub_identities
                return result
            result = {
                "changed": False,
                "checkpoint": checkpoint_data,
                "check_mode": True,
            }
            if execution_mode in {"dry_run", "validate"}:
                result[execution_mode] = True
            return result

        prunes = bool(reset_from) and reset_from in checkpoint_data.get("completed_phases", [])
        checkpoint_data, operation_identity_changed = self._normalize_checkpoint_data(
            checkpoint_data=checkpoint_data,
            phase=phase,
            status=status,
            reset_from=reset_from,
            has_explicit_reset=has_explicit_reset,
            expected_operation_identity=expected_operation_identity,
        )
        if checkpoint_data.get("failed"):
            return checkpoint_data
        operation_identity_changed = operation_identity_changed or version_recorded

        if status == "update":
            return self._run_migration_update(
                path=path,
                checkpoint_data=checkpoint_data,
                phase=phase,
                operational_data=operational_data,
                operation_identity_changed=operation_identity_changed,
                is_non_mutating=is_non_mutating,
                is_check_mode=is_check_mode,
                execution_mode=execution_mode,
            )

        recorded_phase = checkpoint_data.get("phase")
        phase_changed = recorded_phase != phase
        checkpoint_data["phase"] = phase

        saved = False
        if should_reset and backend == CHECKPOINT_BACKEND_FILE and not is_non_mutating:
            save_result = self._save_checkpoint(path, checkpoint_data)
            if save_result is not None and save_result.get("failed"):
                return save_result
            saved = True

        if status == "enter":
            if isinstance(checkpoint_data, dict) and isinstance(checkpoint_data.get("operational_data", {}), dict):
                try:
                    argocd_discovery_namespaces(checkpoint_data)
                except ValueError as exc:
                    return {"failed": True, "msg": str(exc)}
            resume_summary_changed = False
            already_done = False if execution_mode == "validate" else not should_resume_phase(checkpoint_data, phase)
            if (
                not is_non_mutating
                and checkpoint_data.get("completed_phases")
                and not already_done
                and published_fact(task_vars, RESUME_RECORDED_FACT) != invocation
            ):
                # First executing phase of this process on a resumed checkpoint:
                # replace resume_summary wholesale (parity with Python RunRecord —
                # last resume wins). Later enters in the same process are fenced
                # by the _acm_switchover_resume_recorded fact returned below. The
                # sentinel carries the invocation identity, stable across this
                # process's task workers, so a stale value surviving in a persistent
                # fact cache cannot fence a later process.
                record_resume_start_phase(checkpoint_data, phase)
                resume_summary_changed = True
            # A phase that will run is the checkpoint's current phase from its enter on:
            # a mid-phase status: update requires the persisted phase to be the entered one.
            entered_phase_changed = phase_changed and not already_done
            if (
                (operation_identity_changed or prunes or resume_summary_changed or entered_phase_changed)
                and backend == CHECKPOINT_BACKEND_FILE
                and not is_non_mutating
            ):
                if operation_identity_changed or resume_summary_changed or entered_phase_changed:
                    checkpoint_data["updated_at"] = datetime.now(timezone.utc).isoformat()
                stored = checkpoint_data
                if already_done and not prunes:
                    # Only the recorded identity was completed. The skipped phase is not the run's current one.
                    stored = {**checkpoint_data, "phase": recorded_phase}
                save_result = self._save_checkpoint(path, stored)
                if save_result is not None and save_result.get("failed"):
                    return save_result
                saved = True
            # A malformed obligation among the published facts fails closed, never as an exception.
            try:
                facts = checkpoint_facts(checkpoint_data)
            except ValueError as exc:
                return {"failed": True, "msg": str(exc)}
            result = {
                "changed": saved,
                "checkpoint": checkpoint_data,
                "skipped_phase": already_done,
                "facts": facts,
            }
            if hub_identities is not None:
                result["hub_identities"] = hub_identities
            ansible_facts = {}
            if resume_summary_changed:
                ansible_facts[RESUME_RECORDED_FACT] = invocation
            if rewind_fence and not is_non_mutating:
                ansible_facts[REWIND_FENCE_FACT] = rewind_fence
            if ansible_facts:
                result["ansible_facts"] = ansible_facts
            return result

        if is_non_mutating:
            result = {
                "changed": False,
                "checkpoint": checkpoint_data,
            }
            if is_check_mode:
                result["check_mode"] = True
            if execution_mode in {"dry_run", "validate"}:
                result[execution_mode] = True
            return result

        changed = operation_identity_changed or phase_changed
        transition = build_phase_transition(checkpoint_data, phase, status)
        if checkpoint_data.get("completed_phases") != transition["completed_phases"]:
            checkpoint_data["completed_phases"] = transition["completed_phases"]
            changed = True
        if checkpoint_data.get("phase_status") != transition["phase_status"]:
            checkpoint_data["phase_status"] = transition["phase_status"]
            changed = True
        sanitized_operational_data = {key: value for key, value in operational_data.items() if value not in (None, "")}
        current_operational_data = checkpoint_data.setdefault("operational_data", {})
        for key, value in sanitized_operational_data.items():
            if current_operational_data.get(key) != value:
                current_operational_data[key] = value
                changed = True

        if error and status == "fail":
            checkpoint_data.setdefault("errors", []).append({"phase": phase, "error": error})
            changed = True
        # Amendment 2.2 rule 2: the marker is durable in this same write, before the play
        # rescue resumes any Argo CD Application; a journal-free checkpoint records none.
        repause_recorded = False
        if argocd_repause and status == "fail":
            repause_recorded = record_argocd_repause_required(
                checkpoint_data, phase, datetime.now(timezone.utc).isoformat()
            )
            changed = changed or repause_recorded
        if report_ref:
            report_refs = checkpoint_data.setdefault("report_refs", [])
            new_report_ref = {
                "phase": phase,
                "path": report_ref,
                "kind": CHECKPOINT_REPORT_KIND_JSON,
            }
            if new_report_ref not in report_refs:
                report_refs.append(new_report_ref)
                changed = True

        if changed:
            checkpoint_data["updated_at"] = datetime.now(timezone.utc).isoformat()

        if changed and backend == CHECKPOINT_BACKEND_FILE:
            save_result = self._save_checkpoint(path, checkpoint_data)
            if save_result is not None and save_result.get("failed"):
                return save_result

        result = {"changed": changed, "checkpoint": checkpoint_data}
        if argocd_repause:
            result["argocd_repause_recorded"] = repause_recorded
        return result

    @classmethod
    def _update_argument_failure(
        cls, *, checkpoint_config, path: str, error, report_ref, operational_data
    ) -> dict | None:
        """Refuse a status: update that is not a pure journal write, before any file access."""
        if error is not None or report_ref is not None:
            return {
                "failed": True,
                "msg": "status: update accepts operational_data only; error and report_ref belong to phase transitions.",
            }
        enabled, enabled_error = cls._coerce_checkpoint_flag(checkpoint_config, "enabled")
        if enabled_error is not None:
            return enabled_error
        if not enabled:
            # Never a silent no-op: the checkpoint is the only durable store the journal has.
            return {
                "failed": True,
                "msg": "Refusing status: update because checkpointing is disabled; the migration journal needs it.",
            }
        journal = operational_data.get(KEY_MIGRATION_BACKUPS) if isinstance(operational_data, Mapping) else None
        if not isinstance(journal, Mapping) or not journal:
            return {
                "failed": True,
                "msg": "status: update requires a non-empty migration_backups mapping in operational_data.",
            }
        if set(operational_data) != {KEY_MIGRATION_BACKUPS}:
            return {
                "failed": True,
                "msg": "status: update accepts only migration_backups in operational_data.",
            }
        if not os.path.exists(path):
            return {
                "failed": True,
                "msg": f"status: update requires an existing checkpoint at '{path}'.",
            }
        return None

    @staticmethod
    def _apply_migration_update(checkpoint_data: dict, phase: str, operational_data) -> dict | None:
        """Write the journal into `checkpoint_data`, or refuse.

        Only operational_data changes: the phase, completion list, phase status,
        errors and report refs are never touched here.
        """
        if checkpoint_data.get("schema_version") != SCHEMA_VERSION:
            return {"failed": True, "msg": f"status: update requires a schema {SCHEMA_VERSION} checkpoint."}
        if checkpoint_data.get("phase") != phase:
            return {
                "failed": True,
                "msg": (
                    f"status: update requires the checkpoint's current phase to be '{phase}', "
                    f"found '{checkpoint_data.get('phase')}'."
                ),
            }
        try:
            record_migration_backups(checkpoint_data, operational_data[KEY_MIGRATION_BACKUPS])
        except ValueError as exc:
            return {"failed": True, "msg": f"Refusing the migration journal update: {exc}"}
        return None

    def _run_migration_update(
        self,
        *,
        path: str,
        checkpoint_data: dict,
        phase: str,
        operational_data,
        operation_identity_changed: bool,
        is_non_mutating: bool,
        is_check_mode: bool,
        execution_mode,
    ) -> dict:
        identity = checkpoint_data.get("operation_identity")
        if operation_identity_changed or self._canonical_established_operation_identity(identity) is None:
            return self._update_identity_failure()
        candidate = deepcopy(checkpoint_data)
        failure = self._apply_migration_update(candidate, phase, operational_data)
        if failure is not None:
            return failure
        if is_non_mutating:
            result = {"changed": False, "checkpoint": checkpoint_data}
            if is_check_mode:
                result["check_mode"] = True
            if execution_mode in {"dry_run", "validate"}:
                result[execution_mode] = True
            return result
        changed = candidate["operational_data"] != checkpoint_data.get("operational_data")
        if changed:
            candidate["updated_at"] = datetime.now(timezone.utc).isoformat()
            save_result = self._save_checkpoint(path, candidate)
            if save_result is not None and save_result.get("failed"):
                return save_result
        return {"changed": changed, "checkpoint": candidate}

    @staticmethod
    def _update_identity_failure() -> dict:
        return {"failed": True, "msg": "status: update requires an established operation identity."}

    @staticmethod
    def _migration_journal_reset_failure(checkpoint_data: dict, reset_from, status: str, phase: str) -> dict | None:
        """Amendment §10: the journal decides an explicit reset or rewind before any pruning.

        A `status: reset` or `status: fail` is checked on its own (both un-complete the
        phase), then any reset_from a reset carries.
        """
        try:
            if status == "enter":
                check_pre_freeze_entry(checkpoint_data, phase)
            if status == "reset":
                check_migration_reset(checkpoint_data, phase)
            if status == "fail":
                check_migration_fail(checkpoint_data, phase)
            if reset_from and status in {"enter", "reset"}:
                prunes = reset_from in checkpoint_data.get("completed_phases", [])
                check_migration_rewind(checkpoint_data, reset_from, prunes=prunes, requested_phase=phase)
        except ValueError as exc:
            return {"failed": True, "msg": str(exc)}
        return None

    @staticmethod
    def _legacy_rebuild_failure(
        checkpoint_data: dict, reset_from, status: str, has_explicit_reset: bool
    ) -> dict | None:
        """Refuse the unsafe-legacy rebuild of a journal-bearing checkpoint, for preview and execution alike.

        That rebuild starts from empty operational_data, and only the full checkpoint reset
        may drop a migration journal (amendment §10). It runs on an explicit-reset enter
        that did not prune (pruning keeps operational_data).
        """
        prunes = bool(reset_from) and reset_from in checkpoint_data.get("completed_phases", [])
        if (
            is_unsafe_legacy_checkpoint(checkpoint_data)
            and has_explicit_reset
            and status == "enter"
            and not prunes
            and has_migration_backups(checkpoint_data)
        ):
            return {
                "failed": True,
                "msg": (
                    "Refusing to rebuild a schema 1.0 checkpoint that carries a migration journal. "
                    "Start a new migration with the full checkpoint reset (checkpoint.reset)."
                ),
            }
        return None

    @staticmethod
    def _rewrites_schema(checkpoint_data: dict, reset_from, status: str, has_explicit_reset: bool) -> bool:
        """Whether this transition would rebuild a record of another schema as the current one.

        Its identity was never compared, and as the current schema every later proof would trust it.
        The roles' entry proofs refuse such a record first. The rule is held here as well, because a
        checkpoint task can run without one.
        """
        if checkpoint_data.get("schema_version") == SCHEMA_VERSION:
            return False
        if reset_from and status in {"enter", "reset"} and reset_from in checkpoint_data.get("completed_phases", []):
            return True
        return is_unsafe_legacy_checkpoint(checkpoint_data) and has_explicit_reset and status == "enter"

    @staticmethod
    def _record_collection_version(checkpoint_data: dict, expected_operation_identity: dict) -> bool:
        """Give an identity of a build before #646, which recorded an empty version, the current one.

        Only in memory: the caller compares the rest, and saves it where the transition saves.
        """
        recorded = checkpoint_data.get("operation_identity")
        if not isinstance(recorded, Mapping) or recorded.get("collection_version") != "":
            return False
        version = expected_operation_identity["collection_version"]
        checkpoint_data["operation_identity"] = {**recorded, "collection_version": version}
        return True

    def _collection_version_failure(self, checkpoint_data: dict, expected_operation_identity: dict) -> dict | None:
        identity = checkpoint_data.get("operation_identity")
        recorded = identity.get("collection_version") if isinstance(identity, Mapping) else None
        current = expected_operation_identity["collection_version"]
        if not recorded or not isinstance(recorded, str) or recorded == current:
            return None
        return {
            "failed": True,
            "msg": (
                f"The checkpoint was recorded by version {recorded} of this collection, and this is version {current}. "
                f"To continue it, install version {recorded}. {self._new_execution_advice(checkpoint_data)}"
            ),
        }

    def _barrier_failure(
        self, checkpoint_data: dict, reset_from: str | None, expected_operation_identity: dict
    ) -> dict | None:
        """Whether the barrier refuses the record, in every mode, before anything reads or binds it (#646).

        A standalone decommission takes the same decision before its teardown; it has no rewind.

        A rewind excuses a difference only by pruning, and never another cluster: it keeps
        operational_data, whose obligations (a journal, an Argo CD re-pause, an auto-import reset)
        belong to the recorded hubs. On those it may change the operation or a context name.
        """
        if checkpoint_data.get("schema_version") != SCHEMA_VERSION:
            return self._uncompared_schema_failure(checkpoint_data)
        recorded = checkpoint_data.get("operation_identity")
        completed = checkpoint_data.get("completed_phases", [])
        if reset_from and reset_from in completed:
            if isinstance(recorded, Mapping) and all(
                recorded.get(uid) == expected_operation_identity[uid]
                for uid in ("primary_cluster_uid", "secondary_cluster_uid")
            ):
                return None
        if recorded is None:
            return self._unbound_completed_phases_failure(checkpoint_data) if completed else None
        try:
            validate_operation_identity(checkpoint_data, expected_operation_identity)
        except CheckpointIdentityMismatch as exc:
            return self._operation_identity_mismatch_failure(checkpoint_data, exc)
        return None

    def _uncompared_schema_failure(self, checkpoint_data: Mapping) -> dict:
        return {
            "failed": True,
            "msg": (
                f'The checkpoint schema_version is not "{SCHEMA_VERSION}", so the hub identity it records cannot '
                f"be compared with the live hubs. Refused. {self._new_execution_advice(checkpoint_data)}"
            ),
        }

    def _new_execution_advice(self, checkpoint_data: Mapping) -> str:
        """The way out of an identity refusal that works for every record: the full reset binds the
        live hubs, where a rewind or a plain preflight may be refused or bind nothing. A standalone
        decommission refuses both reset options, whatever run the record is from."""
        if self._standalone_run or checkpoint_data.get("phase") == self.STANDALONE_PHASE:
            return (
                "To start a new standalone decommission, remove, rename or repoint the checkpoint file, "
                "which discards its teardown records."
            )
        advice = "To start a new execution, run preflight with checkpoint.reset: true"
        if has_migration_backups(checkpoint_data):
            return f"{advice}, which discards the recorded migration journal."
        return f"{advice}."

    def _missing_operation_identity_failure(self, checkpoint_data: Mapping) -> dict:
        msg = "Checkpoint has no established operation identity; run the preflight identity barrier first."
        if has_migration_backups(checkpoint_data):
            msg = (
                "Checkpoint holds a migration journal but no established operation identity, so nothing shows "
                f"which hubs the journal belongs to. {self._new_execution_advice(checkpoint_data)}"
            )
        return {"failed": True, "msg": msg}

    def _unbound_completed_phases_failure(self, checkpoint_data: Mapping) -> dict:
        return {
            "failed": True,
            "msg": (
                "Checkpoint has completed phases but no operation identity — cannot verify hub binding. "
                f"{self._new_execution_advice(checkpoint_data)}"
            ),
        }

    def _operation_identity_mismatch_failure(self, checkpoint_data: Mapping, exc: CheckpointIdentityMismatch) -> dict:
        recorded = checkpoint_data["operation_identity"]
        if isinstance(recorded, Mapping) and (
            recorded.get("primary_cluster_uid") or recorded.get("secondary_cluster_uid")
        ):
            retry = "Run again with the hubs and the operation the checkpoint records."
        else:
            # Emptied by a rewind at a later phase in an earlier build, or damaged: the hubs may be the right ones.
            retry = "It records no cluster UID for either hub, so no hub can match it."
        return {"failed": True, "msg": f"{exc} {retry} {self._new_execution_advice(checkpoint_data)}"}

    @staticmethod
    def _canonical_established_operation_identity(identity) -> dict | None:
        if not isinstance(identity, Mapping):
            return None
        normalized_identity = normalize_operation_identity(dict(identity))
        canonical_fields = {
            "primary_context",
            "secondary_context",
            "primary_cluster_uid",
            "secondary_cluster_uid",
            "method",
            "activation_method",
            "restore_only",
            "old_hub_action",
            "collection_version",
        }
        if set(normalized_identity) != canonical_fields:
            return None
        if not isinstance(normalized_identity["restore_only"], bool):
            return None
        string_fields = canonical_fields - {"restore_only"}
        if any(not isinstance(normalized_identity[field], str) for field in string_fields):
            return None
        if any(
            not normalized_identity[field].strip()
            for field in (
                "secondary_context",
                "secondary_cluster_uid",
                "method",
                "activation_method",
                "old_hub_action",
            )
        ):
            return None
        if normalized_identity["restore_only"]:
            if normalized_identity["primary_context"] or normalized_identity["primary_cluster_uid"]:
                return None
        elif (
            not normalized_identity["primary_context"].strip() or not normalized_identity["primary_cluster_uid"].strip()
        ):
            return None
        return dict(normalized_identity)

    def _validate_checkpoint_read_only(
        self,
        *,
        checkpoint_data: dict,
        expected_operation_identity: dict,
        has_explicit_reset: bool,
    ) -> dict | None:
        if is_unsafe_legacy_checkpoint(checkpoint_data):
            if has_explicit_reset:
                return None
            return {
                "failed": True,
                "msg": (
                    "Checkpoint schema 1.0 with completed phases is unsafe to resume. "
                    f"{self._new_execution_advice(checkpoint_data)}"
                ),
            }
        if checkpoint_data.get("schema_version") != SCHEMA_VERSION:
            return None
        operation_identity = checkpoint_data.get("operation_identity")
        if operation_identity is None:
            if checkpoint_data.get("completed_phases") and not has_explicit_reset:
                return self._unbound_completed_phases_failure(checkpoint_data)
            return None
        if not has_explicit_reset:
            try:
                validate_operation_identity(checkpoint_data, expected_operation_identity)
            except CheckpointIdentityMismatch as exc:
                return self._operation_identity_mismatch_failure(checkpoint_data, exc)
        return None

    def _normalize_checkpoint_data(
        self,
        *,
        checkpoint_data: dict,
        phase: str,
        status: str,
        reset_from: str | None,
        has_explicit_reset: bool,
        expected_operation_identity: dict,
    ) -> tuple[dict, bool]:
        journal_failure = self._migration_journal_reset_failure(checkpoint_data, reset_from, status, phase)
        if journal_failure is not None:
            return journal_failure, False
        if reset_from and status in {"enter", "reset"}:
            # Only prune when reset_from is still in completed_phases.
            # By invariant, if reset_from is absent, all downstream phases are too
            # (phases are appended in order), so pruning is already complete.
            if reset_from in checkpoint_data.get("completed_phases", []):
                return (
                    self._build_reset_from_checkpoint(checkpoint_data, reset_from, expected_operation_identity),
                    False,
                )

        if is_unsafe_legacy_checkpoint(checkpoint_data):
            if not has_explicit_reset:
                return (
                    {
                        "failed": True,
                        "msg": (
                            "Checkpoint schema 1.0 with completed phases is unsafe to resume. "
                            f"{self._new_execution_advice(checkpoint_data)}"
                        ),
                    },
                    False,
                )
            if status == "enter":
                legacy_failure = self._legacy_rebuild_failure(checkpoint_data, reset_from, status, has_explicit_reset)
                if legacy_failure is not None:
                    return legacy_failure, False
                return (
                    build_checkpoint_record(
                        phase,
                        {},
                        operation_identity=expected_operation_identity,
                    ),
                    False,
                )

        backfilled_operation_identity = False
        if (
            checkpoint_data.get("schema_version") == SCHEMA_VERSION
            and checkpoint_data.get("operation_identity") is None
        ):
            if checkpoint_data.get("completed_phases") and not has_explicit_reset:
                return self._unbound_completed_phases_failure(checkpoint_data), False
            checkpoint_data["operation_identity"] = expected_operation_identity
            backfilled_operation_identity = True

        if checkpoint_data.get("schema_version") == SCHEMA_VERSION and not has_explicit_reset:
            try:
                validate_operation_identity(checkpoint_data, expected_operation_identity)
            except CheckpointIdentityMismatch as exc:
                return self._operation_identity_mismatch_failure(checkpoint_data, exc), False

        if (
            checkpoint_data.get("schema_version") == SCHEMA_VERSION
            and checkpoint_data.get("operation_identity") is not None
        ):
            normalized_identity = normalize_operation_identity(checkpoint_data["operation_identity"])
            if checkpoint_data["operation_identity"] != normalized_identity:
                checkpoint_data["operation_identity"] = normalized_identity
                backfilled_operation_identity = True

        return checkpoint_data, backfilled_operation_identity

    def _build_reset_from_checkpoint(
        self, checkpoint_data: dict, reset_from: str, expected_operation_identity: dict
    ) -> dict:
        pruned_completed_phases = reset_completed_phases_from(checkpoint_data.get("completed_phases", []), reset_from)

        if checkpoint_data.get("schema_version") != SCHEMA_VERSION:
            rebuilt_checkpoint = build_checkpoint_record(
                reset_from,
                checkpoint_data.get("operational_data") or {},
                operation_identity=expected_operation_identity,
            )
            rebuilt_checkpoint["errors"] = list(checkpoint_data.get("errors", []))
            rebuilt_checkpoint["report_refs"] = list(checkpoint_data.get("report_refs", []))
            rebuilt_checkpoint["completed_phases"] = pruned_completed_phases
            return rebuilt_checkpoint

        normalized_checkpoint = dict(checkpoint_data)
        normalized_checkpoint.setdefault("operational_data", {})
        normalized_checkpoint.setdefault("errors", [])
        normalized_checkpoint.setdefault("report_refs", [])
        normalized_checkpoint["schema_version"] = SCHEMA_VERSION
        normalized_checkpoint["operation_identity"] = expected_operation_identity
        normalized_checkpoint["completed_phases"] = pruned_completed_phases
        normalized_checkpoint["updated_at"] = datetime.now(timezone.utc).isoformat()
        return normalized_checkpoint

    def _load_checkpoint(self, path: str, *, preserve_corrupt: bool = True) -> dict:
        """Read the checkpoint: readable, corrupt, or unreadable (R4-04 amendment §2).

        Corrupt means invalid JSON or a structure checkpoint_structure_error rejects.
        A corrupt checkpoint always fails and is never moved or deleted, so every later
        invocation stays blocked until the operator repairs or removes it or runs the full
        reset. With `preserve_corrupt` a forensic copy is taken first; a non-mutating run
        writes nothing. An unreadable file fails without a copy.
        """
        if not os.path.exists(path):
            return build_checkpoint_record("", {})
        try:
            with open(path, encoding="utf-8") as fh:
                checkpoint = json.load(fh)
        except (json.JSONDecodeError, UnicodeDecodeError) as e:
            return self._corrupt_checkpoint_failure(path, f"invalid JSON: {e}", preserve_corrupt)
        except OSError as e:
            return {
                "failed": True,
                "msg": f"Cannot read checkpoint file '{path}': {e}.",
            }
        structure_error = checkpoint_structure_error(checkpoint)
        if structure_error is not None:
            return self._corrupt_checkpoint_failure(path, structure_error, preserve_corrupt)
        return checkpoint

    def _corrupt_checkpoint_failure(self, path: str, reason: str, preserve_corrupt: bool) -> dict:
        prefix = f"Checkpoint file '{path}' is corrupted ({reason})."
        if not preserve_corrupt:
            return {"failed": True, "msg": f"{prefix} Delete or repair the file to resume."}
        forensic_path = self._build_corrupt_checkpoint_path(path)
        try:
            shutil.copy2(path, forensic_path)
        except OSError as copy_error:
            return {
                "failed": True,
                "msg": (
                    f"{prefix} Unable to preserve a forensic copy at '{forensic_path}': {copy_error}. "
                    "The original was left in place; repair or remove it, or run the full checkpoint reset."
                ),
            }
        return {
            "failed": True,
            "msg": (
                f"{prefix} A forensic copy was preserved at '{forensic_path}'. The original stays in place "
                "and blocks every run until you repair or remove it, or run the full checkpoint reset."
            ),
        }

    def _build_corrupt_checkpoint_path(self, path: str) -> str:
        timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        return f"{path}.corrupt-{timestamp}"

    def _save_checkpoint(self, path: str, data: dict) -> dict | None:
        dir_path = os.path.dirname(path)
        temp_path = self._build_temp_checkpoint_path(path)
        replaced = False
        try:
            if dir_path:
                os.makedirs(dir_path, exist_ok=True)
            with open(temp_path, "w", encoding="utf-8") as fh:
                json.dump(data, fh, indent=2)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(temp_path, path)
            replaced = True
            self._fsync_parent_directory(path)
        except OSError as e:
            if replaced:
                # The new checkpoint may already be visible, so the previous one cannot be assumed to
                # hold (R4-05 section 2): the outcome is indeterminate, never success or "unchanged".
                return {
                    "failed": True,
                    "msg": (
                        f"Checkpoint file '{path}' was replaced but its directory durability could not be "
                        f"acknowledged: {e}. The on-disk checkpoint outcome is indeterminate."
                    ),
                }
            if os.path.exists(temp_path):
                try:
                    os.unlink(temp_path)
                except OSError:
                    pass
            return {
                "failed": True,
                "msg": f"Cannot write checkpoint file '{path}': {e}.",
            }
        return None

    def _fsync_parent_directory(self, path: str) -> None:
        """Make the replace durable, or raise (R4-04 PR A, R4-05 section 2).

        The checkpoint file was fsynced before the replace, but the rename survives a power loss
        only once the directory entry is fsynced. Every failure propagates, including
        ENOTSUP/EINVAL: only an explicit up-front capability determination could exempt a
        filesystem, and none is made here.
        """
        dir_path = os.path.dirname(path) or "."
        dir_fd = os.open(dir_path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)

    def _build_temp_checkpoint_path(self, path: str) -> str:
        dir_path = os.path.dirname(path) or "."
        file_name = os.path.basename(path)
        timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        return os.path.join(dir_path, f".{file_name}.tmp-{timestamp}")
