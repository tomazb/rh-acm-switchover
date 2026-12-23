# SPDX-License-Identifier: MIT
"""Reserved internal input names and the controller rules that protect them (#517).

Extra vars outrank every variable source a role writes (``register``, ``set_fact``, play,
role and include vars) and variables such as ``ansible_parent_role_names``. The collection's
internal control state must therefore never come from them. This module owns:

- the reserved names: the three prefixes and the exact names outside them;
- the key-only check of the parsed extra vars, shared by the admission lookup and the
  controller actions, with its refusal;
- the decommission confirmation rule, decided from the public confirmation or the real
  include chain of the current task, never from an internal or magic variable.

Controller-only. The engine is imported where it is used, so the name rule also loads where
ansible-core is absent.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from typing import Any, NoReturn

COLLECTION_NAME = "tomazb.acm_switchover"

#: Top-level extra-var names starting with one of these prefixes are refused.
RESERVED_PREFIXES = ("_acm_", "_argocd_", "_checkpoint_")

#: The complete list of reserved names outside the prefixes (design-v2, "Reserved top-level names").
RESERVED_EXACT_NAMES = frozenset(
    {
        # Primary preparation and phase evidence
        "_backup_patch_results",
        "acm_backup_schedule_operation",
        "acm_switchover_backup_completed_assessed",
        "acm_switchover_pause_backups_result",
        "acm_switchover_primary_prep_result",
        "acm_switchover_saved_backup_schedule",
        # Preflight verdict
        "acm_switchover_preflight_summary",
        "acm_switchover_validation_results",
        # Confirmation and teardown evidence
        "_clusterdeployment_delete_safety",
        "_clusterdeployment_delete_safety_json",
        "_decommission_observability_namespace",
        "_old_hub_decommission_completed",
        "_old_hub_decommission_role_result",
        "_unsafe_clusterdeployments_for_managedcluster_delete",
        "acm_switchover_cd_read",
        "acm_switchover_decommission_effective_has_observability",
        "acm_switchover_decommission_outcomes",
        "acm_switchover_decommission_result",
        "acm_switchover_disable_old_hub_observability_result",
        "acm_switchover_mc_delete",
        "acm_switchover_mc_read",
        "acm_switchover_mc_record",
        "acm_switchover_mc_target_read",
        "acm_switchover_mch_delete",
        "acm_switchover_mch_read",
        "acm_switchover_mch_record",
        "acm_switchover_mco_delete",
        "acm_switchover_mco_pods",
        "acm_switchover_mco_read",
        "acm_switchover_mco_record",
        "acm_switchover_observability_gate",
        "acm_switchover_standalone_decommission",
        # Argo CD control and output evidence
        "acm_argocd_pause_results",
        "acm_argocd_post_pause_apps",
        "acm_argocd_resume_results",
        "acm_switchover_argocd_acm_apps",
        "acm_switchover_argocd_advisory",
        "acm_switchover_argocd_all_apps",
        "acm_switchover_argocd_blocked_apps",
        "acm_switchover_argocd_discovery_namespaces",
        "acm_switchover_argocd_discovery_status",
        "acm_switchover_argocd_installed",
        "acm_switchover_argocd_mock_apps",
        "acm_switchover_argocd_mode_override",
        "acm_switchover_argocd_resume_result",
        "acm_switchover_argocd_summary",
        "acm_switchover_argocd_summary_by_hub",
        # Rescue context
        "ansible_failed_task",
        "ansible_failed_result",
    }
)

#: Stable codes, carried in the refusal message and in the action result discriminator.
REFUSAL_RESERVED_INPUT = "ACM517_RESERVED_EXTRA_VARS"
REFUSAL_CONFIRMATION = "ACM517_DECOMMISSION_CONFIRMATION"
REFUSAL_PROOF = "ACM517_INTERNAL_PROOF"
REFUSAL_CODES = frozenset({REFUSAL_RESERVED_INPUT, REFUSAL_CONFIRMATION, REFUSAL_PROOF})

#: Result key an action sets on a policy refusal, so a rescue can re-raise it instead of
#: classifying it as an ordinary operational failure. A refusal carries no ``reason``.
REFUSAL_RESULT_KEY = "acm_switchover_policy_refusal"

_PRINTABLE_NAME = re.compile(r"[A-Za-z0-9_.-]{1,128}")
_LISTED_NAMES = 20


class ProtectedInputRefusal(Exception):
    """A policy refusal: a reserved extra var, a missing confirmation, or a missing internal proof."""

    def __init__(self, code: str, message: str):
        super().__init__(f"{message} [{code}]")
        self.code = code


def is_reserved_name(name: Any) -> bool:
    """True for a top-level name the collection reserves for its own control state."""
    return isinstance(name, str) and (name.startswith(RESERVED_PREFIXES) or name in RESERVED_EXACT_NAMES)


def reserved_names(keys: Iterable[Any]) -> list[str]:
    """The reserved names among ``keys``, sorted."""
    return sorted({key for key in keys if is_reserved_name(key)})


def _listed(names: list[str]) -> str:
    """The first names, bounded; a name that is not plain text is counted, never printed."""
    shown = [name for name in names if _PRINTABLE_NAME.fullmatch(name)][:_LISTED_NAMES]
    rest = len(names) - len(shown)
    return ", ".join(shown + ([f"and {rest} more"] if rest else []))


def parsed_extra_var_keys(loader: Any) -> list[Any]:
    """The top-level keys of the extra vars as ansible-playbook parsed them.

    Uses the parser the variable manager itself calls, so every ``-e`` form counts. Only keys
    are returned; values are neither templated nor kept. A map that cannot be obtained is a
    refusal, with the engine's error text withheld because it can quote a supplied value.
    """
    try:
        from ansible.utils.vars import load_extra_vars

        parsed = load_extra_vars(loader)
        if not isinstance(parsed, Mapping):
            raise TypeError("not a mapping")
    except Exception:  # pylint: disable=broad-except
        raise ProtectedInputRefusal(
            REFUSAL_RESERVED_INPUT,
            "Refusing to run: the extra vars could not be read to check them for reserved internal names.",
        ) from None
    return list(parsed)


def refuse_reserved_extra_vars(loader: Any) -> None:
    """Raise ProtectedInputRefusal when a reserved name was supplied as an extra var, whatever its value."""
    offenders = reserved_names(parsed_extra_var_keys(loader))
    if offenders:
        raise ProtectedInputRefusal(
            REFUSAL_RESERVED_INPUT,
            f"Refusing reserved internal names supplied as extra vars: {_listed(offenders)}. Names starting with "
            "_acm_, _argocd_ or _checkpoint_, and the collection's listed internal names, are produced by the "
            "collection itself and are never accepted through -e or extra_vars. Remove them and run again.",
        )


def admission_refusal(loader: Any) -> ProtectedInputRefusal | None:
    """The refusal for reserved extra vars, or None when they are admitted.

    Returned, not raised, so that an action fails outside the handler and the engine records no
    exception chain of the refusal in the task result.
    """
    try:
        refuse_reserved_extra_vars(loader)
    except ProtectedInputRefusal as refusal:
        return refusal
    return None


def raise_action_refusal(refusal: ProtectedInputRefusal) -> NoReturn:
    """Fail the current action with the refusal and its result discriminator."""
    from ansible.errors import AnsibleActionFail

    raise AnsibleActionFail(str(refusal), result={REFUSAL_RESULT_KEY: refusal.code})


def rescued_refusal(record: Any) -> ProtectedInputRefusal | None:
    """The policy refusal a rescue caught, rebuilt from its ``code`` and ``msg``; None for anything else."""
    if not isinstance(record, Mapping) or set(record) != {"code", "msg"}:
        return None
    code, message = record["code"], record["msg"]
    if code not in REFUSAL_CODES or not isinstance(message, str) or not message:
        return None
    return ProtectedInputRefusal(code, message.removesuffix(f" [{code}]"))


# --- Decommission confirmation ----------------------------------------------------------

DECOMMISSION_KINDS = ("ManagedCluster", "MultiClusterHub", "MultiClusterObservability")
_OBSERVABILITY_TASK_FILES = ("delete_observability", "delete_observability.yml")


def _role_is(role: Any, short_name: str) -> bool:
    """True when ``role`` is this collection's role ``short_name``; a same-named local role is not."""
    return (
        role is not None
        and getattr(role, "_role_collection", None) == COLLECTION_NAME
        and role.get_name(include_role_fqcn=False) == short_name
    )


def task_in_collection_role(task: Any, short_name: str) -> bool:
    """True when ``task`` belongs to this collection's role ``short_name``."""
    return _role_is(getattr(task, "_role", None), short_name)


def nearest_include_role(task: Any) -> Any:
    """The nearest include_role or import_role above ``task`` in its real parent chain, or None."""
    from ansible.playbook.role_include import IncludeRole

    node = getattr(task, "_parent", None)
    while node is not None and not isinstance(node, IncludeRole):
        node = getattr(node, "_parent", None)
    return node


def _rendered(value: Any, templar: Any) -> Any:
    """A task variable as the roles read it: task_vars holds a supplied template unrendered."""
    return templar.template(value) if isinstance(value, str) else value


def _rendered_mapping(value: Any, templar: Any) -> Mapping:
    value = _rendered(value, templar)
    return value if isinstance(value, Mapping) else {}


def decommission_confirmed(task_vars: Mapping, templar: Any) -> bool:
    """The public ``acm_switchover_decommission.confirmed | bool``, reading the same texts as true."""
    decommission = _rendered_mapping(task_vars.get("acm_switchover_decommission"), templar)
    confirmed = _rendered(decommission.get("confirmed"), templar)
    return isinstance(confirmed, (bool, int, str)) and str(confirmed).lower() in ("true", "yes", "on", "1")


def effective_operation(task_vars: Mapping, templar: Any) -> Mapping:
    """``_acm_effective_operation | default(acm_switchover_operation | default({}), true)``.

    Callers admit the extra vars first, so a pinned ``_acm_effective_operation`` is the
    collection's own.
    """
    return _rendered_mapping(task_vars.get("_acm_effective_operation"), templar) or _rendered_mapping(
        task_vars.get("acm_switchover_operation"), templar
    )


def decommission_authorization(task: Any, task_vars: Mapping, *, kind: str | None, templar: Any) -> str | None:
    """How a decommission step is authorized, or None when it is not.

    ``"confirmed"``: the public ``acm_switchover_decommission.confirmed`` is true.
    ``"embedded"``: this collection's finalization role entered this collection's decommission
    role, and the effective operation selects ``old_hub_action: decommission``, or it selects
    ``secondary`` and the include is the Observability teardown alone
    (``tasks_from: delete_observability``, ``kind`` MultiClusterObservability).

    ``kind`` None asks for the whole decommission.
    """
    if decommission_confirmed(task_vars, templar):
        return "confirmed"
    include = nearest_include_role(task)
    if (
        include is None
        or not task_in_collection_role(task, "decommission")
        # The include that loaded this very role, not one further out around a role: entry.
        or getattr(include, "_role_path", None) != task._role._role_path
        or not _role_is(getattr(include, "_parent_role", None), "finalization")
    ):
        return None
    operation = effective_operation(task_vars, templar)
    old_hub_action = _rendered(operation.get("old_hub_action", "secondary"), templar)
    if old_hub_action == "decommission":
        return "embedded"
    if (
        old_hub_action == "secondary"
        and kind == "MultiClusterObservability"
        and include._from_files.get("tasks") in _OBSERVABILITY_TASK_FILES
    ):
        return "embedded"
    return None


def confirmation_refusal() -> ProtectedInputRefusal:
    return ProtectedInputRefusal(
        REFUSAL_CONFIRMATION,
        "Decommission requires explicit confirmation. Set acm_switchover_decommission.confirmed: true to proceed. "
        "Without it, only this collection's finalization role can start a teardown: the decommission that "
        "old_hub_action: decommission selects, or the Observability teardown of old_hub_action: secondary.",
    )
