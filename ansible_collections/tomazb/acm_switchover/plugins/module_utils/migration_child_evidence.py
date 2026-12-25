# SPDX-License-Identifier: MIT
"""R4-04 migration evidence: the pure Velero child-Restore model (plan Task 2).

Collection mirror of lib/migration_child_evidence.py. It owns the controller's
generated child names, strict owner validation and the five-field child entry,
the one-shot Backup freeze and role/membership completion, and the
passive_patch completion cohorts. Normative sources: the August amendment
(sections 4 and 5) and the controller child-evidence amendment (sections 3 and
4) under docs/plans/.

``U<lane>`` source citations refer to the August pins, which are ancestors of the
current pins; docs/plans/2026-12-07-r4-04-acm-contract-matrix-2-0-source-line-map.md
translates the shared-vector ranges. The U2.12 and U2.13 citations are historical
(docs/plans/2026-12-01-r4-04-acm-contract-matrix-2-0-amendment.md section 3 rule 6). Prose that says "2.17" names the active_2_17 model, which also
serves 5.0.

Nothing here performs I/O or imports Ansible, so root tests load it directly.
Every rule fails closed by raising MigrationEvidenceError with a stable
``code``. The two form factors share no code;
tests/test_migration_evidence_parity.py holds them equal.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Set, Tuple

from ansible_collections.tomazb.acm_switchover.plugins.module_utils.migration_evidence import (
    ACM_MINOR_CONTRACTS,
    SCHEDULE_TOKENS,
    MigrationEvidenceError,
    normalize_backup_evidence,
    predict_correlated_backup,
    predict_latest_backup,
    require_same_backup_generation,
    validate_backup_projection,
)

# The four ACM Restore status fields that publish Velero Restore names.
STATUS_NAME_FIELDS = (
    "veleroManagedClustersRestoreName",
    "veleroCredentialsRestoreName",
    "veleroResourcesRestoreName",
    "veleroGenericResourcesRestoreName",
)
_MC, _CREDS, _RES, _GEN = STATUS_NAME_FIELDS
# August section 5: the journal's child lists, one per Backup category.
VELERO_RESTORE_LISTS = (
    "managed_clusters",
    "credentials",
    "resources",
    "resources_generic",
    "activation_credentials",
    "activation_resources",
    "activation_resources_generic",
)

_LEGACY = "legacy_2_12_2_16"
_ACTIVE = "active_2_17"
if {_LEGACY, _ACTIVE} != set(ACM_MINOR_CONTRACTS.values()):
    # Every table below is keyed by these two names; a drift would surface as an uncoded KeyError.
    raise RuntimeError("the child-evidence contracts do not match ACM_MINOR_CONTRACTS")
_ONE_SHOT_KINDS = ("passive_restore", "full_restore")
_MUTATION_KINDS = _ONE_SHOT_KINDS + ("passive_patch",)
_OWNER_GROUP = "cluster.open-cluster-management.io"
_MAX_CHILD_NAME = 252
_ACTIVE_SUFFIX = "-active"

# Amendment-2 sections 3.2, 3.3 and 4.1: the Backups frozen before a one-shot
# create, as (resource type, selection, correlation source, decision, frozen as).
# "equals" and "none_required" predictions freeze nothing; they gate the create.
_Prediction = Tuple[str, str, Optional[str], str, Optional[str]]
_ONE_SHOT_PREDICTIONS: Dict[Tuple[str, str], Tuple[_Prediction, ...]] = {
    ("passive_restore", _LEGACY): (
        ("ManagedClusters", "latest", None, "required", "managed_clusters"),
        ("Credentials", "latest", None, "required", "activation_credentials"),
        ("ResourcesGeneric", "latest", None, "optional", "activation_resources_generic"),
    ),
    ("passive_restore", _ACTIVE): (("ManagedClusters", "latest", None, "required", "managed_clusters"),),
}
_FULL_PREDICTIONS: Tuple[_Prediction, ...] = (
    ("ManagedClusters", "concrete", None, "required", "managed_clusters"),
    ("Credentials", "concrete", None, "required", "credentials"),
    ("Resources", "concrete", None, "required", "resources"),
    ("ResourcesGeneric", "correlated", "resources", "required", "resources_generic"),
)
_ONE_SHOT_PREDICTIONS[("full_restore", _LEGACY)] = _FULL_PREDICTIONS + (
    ("CredentialsHive", "correlated", "credentials", "none_required", None),
    ("CredentialsCluster", "correlated", "credentials", "none_required", None),
)
_ONE_SHOT_PREDICTIONS[("full_restore", _ACTIVE)] = _FULL_PREDICTIONS + (
    ("CredentialsActive", "correlated", "credentials", "equals", "credentials"),
    ("ResourcesGenericActive", "correlated", "resources", "equals", "resources_generic"),
)
# August sections 3 and 4 step 4: the Backups frozen before the passive_patch
# PATCH. The patched sync Restore requests every type with `latest`; each lane
# selects ManagedClusters, Credentials, Resources and ResourcesGeneric directly
# (U2.12-2.16 restore.go getVeleroBackupName `latest` branch). 2.17 also
# requests CredentialsActive and ResourcesGenericActive: the latest
# Credentials/ResourcesGeneric Backup, correlated from its own name
# (U2.17 restore.go:597-674), which must be that same frozen Backup. R4-04
# requires all four categories where the controller ignores a missing generic.
_PATCH_LATEST_PREDICTIONS: Tuple[_Prediction, ...] = (
    ("ManagedClusters", "latest", None, "required", "managed_clusters"),
    ("Credentials", "latest", None, "required", "activation_credentials"),
    ("Resources", "latest", None, "required", "activation_resources"),
    ("ResourcesGeneric", "latest", None, "required", "activation_resources_generic"),
)
_PATCH_PREDICTIONS = {
    _LEGACY: _PATCH_LATEST_PREDICTIONS,
    _ACTIVE: _PATCH_LATEST_PREDICTIONS
    + (
        ("CredentialsActive", "correlated", "activation_credentials", "equals", "activation_credentials"),
        (
            "ResourcesGenericActive",
            "correlated",
            "activation_resources_generic",
            "equals",
            "activation_resources_generic",
        ),
    ),
}

# Amendment-2 section 4.1 roles as (role, bound category, status field). A role
# without a status field is a 2.17 unpublished -active role located through the
# published role of the same category.
_ONE_SHOT_ROLES = {
    ("passive_restore", _LEGACY): (
        ("ManagedClusters", "managed_clusters", _MC),
        ("Credentials", "activation_credentials", _CREDS),
        ("ResourcesGeneric", "activation_resources_generic", _GEN),
    ),
    ("passive_restore", _ACTIVE): (("ManagedClusters", "managed_clusters", _MC),),
}
_FULL_ROLES = (
    ("ManagedClusters", "managed_clusters", _MC),
    ("Credentials", "credentials", _CREDS),
    ("Resources", "resources", _RES),
    ("ResourcesGeneric", "resources_generic", _GEN),
)
_ONE_SHOT_ROLES[("full_restore", _LEGACY)] = _FULL_ROLES
_ONE_SHOT_ROLES[("full_restore", _ACTIVE)] = _FULL_ROLES + (
    ("CredentialsActive", "credentials", None),
    ("ResourcesGenericActive", "resources_generic", None),
)
_ACTIVE_PUBLISHED_ROLE = {"CredentialsActive": "Credentials", "ResourcesGenericActive": "ResourcesGeneric"}
# Frozen Backup categories per mutation: (required, optional). Amendment-2
# section 5.4 for passive_restore; August sections 3 and 4 for the others.
FROZEN_CATEGORIES = {
    ("passive_restore", _LEGACY): (("managed_clusters", "activation_credentials"), ("activation_resources_generic",)),
    ("passive_restore", _ACTIVE): (("managed_clusters",), ()),
    ("full_restore", _LEGACY): (("managed_clusters", "credentials", "resources", "resources_generic"), ()),
    ("full_restore", _ACTIVE): (("managed_clusters", "credentials", "resources", "resources_generic"), ()),
}
PASSIVE_PATCH_CATEGORIES = (
    "managed_clusters",
    "activation_credentials",
    "activation_resources",
    "activation_resources_generic",
)
# passive_patch requests whose child names are predicted before the PATCH, as
# (role, frozen category, -active suffix): the lane's activation requests, whose
# credentials and generic children carry -active (U2.12 restore_controller.go:549-552,
# U2.13 :548-551, U2.14-2.16 :723-726; U2.17 restore.go:710-719), plus the ordinary
# unsuffixed requests the sync branch may make from the same frozen Backups
# (U2.12-2.16 restore_controller.go sync branch, U2.17 restore_controller.go:656-692).
# The legacy hive/cluster shortcut output is the unsuffixed Credentials entry, once
# (PR C decisions amendment section 1.2 rule 5).
_PATCH_NAME_ROLES = (
    ("ManagedClusters", "managed_clusters", False),
    ("CredentialsActive", "activation_credentials", True),
    ("ResourcesGenericActive", "activation_resources_generic", True),
    ("Credentials", "activation_credentials", False),
    ("Resources", "activation_resources", False),
    ("ResourcesGeneric", "activation_resources_generic", False),
)
# PR C decisions amendment section 1: the legacy-only credential request types the
# passive_patch sync branch may add from `latest`.
_CREDENTIAL_VARIANTS = ("CredentialsHive", "CredentialsCluster")
# passive_patch status associations and the category each binds to.
_PATCH_CATEGORIES = {
    _MC: "managed_clusters",
    _CREDS: "activation_credentials",
    _RES: "activation_resources",
    _GEN: "activation_resources_generic",
}


def generated_child_name(acm_restore_name: Any, backup_name: Any, *, active_suffix: bool = False) -> str:
    """Mirror getValidKsRestoreName: "<restore>-<backup>" cut to 252 characters.

    The 2.17 -active suffix is appended after the truncation, as the controller
    renames the already generated child (amendment-2 section 4.1).
    """
    if not _non_empty_str(acm_restore_name) or not _non_empty_str(backup_name):
        raise MigrationEvidenceError("malformed_child_name_input", "restore and Backup names must be non-empty")
    name = f"{acm_restore_name}-{backup_name}"[:_MAX_CHILD_NAME]
    return name + _ACTIVE_SUFFIX if active_suffix else name


def is_owned_by(raw: Any, owner_name: str, owner_uid: str) -> bool:
    """Return whether a Velero Restore is controller-owned by exactly this ACM Restore.

    August section 5 "Strict owner validation": a controller reference in the
    ACM group (any served version) with kind Restore and the exact name and
    UID. This is the client-side membership filter; a child named by a status
    locator is validated directly, so an impostor there still blocks.
    """
    refs = _child_parts(raw)[3]
    return any(ref.get("controller") is True and _is_acm_restore(ref, owner_name, owner_uid) for ref in refs)


def validate_velero_child(
    raw: Any, *, namespace: str, owner_name: str, owner_uid: str, expected_backup_name: str
) -> Dict[str, Any]:
    """Return the five-field entry of a Completed child bound to the expected Backup.

    August section 5 "Strict owner validation" and "Journaled child evidence".
    """
    if not _non_empty_str(expected_backup_name):
        raise MigrationEvidenceError("malformed_child_expectation", "the expected Backup name must be non-empty")
    return _child_entry(raw, namespace, owner_name, owner_uid, expected_backup_name)


def acm_phase_accepts(mutation_kind: Any, controller_contract: Any, phase: Any) -> bool:
    """Apply the August section 5 method-specific ACM phase gate.

    One-shot kinds need Finished; passive_patch also accepts Enabled, which is
    only a phase gate: the caller still requires the complete child proof.
    """
    _require_kind(mutation_kind, _MUTATION_KINDS)
    _require_contract(controller_contract)
    if mutation_kind == "passive_patch":
        return phase in ("Finished", "Enabled")
    return phase == "Finished"


def passive_patch_cohort(controller_contract: Any, owner_children: Any, status_names: Any) -> List[Dict[str, Any]]:
    """Return the owner children whose completion the controller aggregates.

    Legacy lanes aggregate the entire owner-filtered list. 2.17 mirrors
    getLatestVeleroRestores: with all four status names empty the entire list,
    otherwise the current names plus every child whose name, with one trailing
    -active removed, equals a current name with one trailing -active removed.
    Input order is preserved.
    """
    _require_contract(controller_contract)
    names = _status_names(status_names)
    children = _owner_children(owner_children)
    current = {name for name in names.values() if name}
    if controller_contract == _LEGACY or not current:
        return [raw for _name, raw in children]
    bases = {_trim_active(name) for name in current}
    return [raw for name, raw in children if name in current or _trim_active(name) in bases]


def one_shot_required_predictions(mutation_kind: Any, controller_contract: Any) -> List[Dict[str, Any]]:
    """Return the Backup predictions a one-shot create freezes, in evaluation order."""
    _require_kind(mutation_kind, _ONE_SHOT_KINDS)
    _require_contract(controller_contract)
    return _prediction_dicts(_ONE_SHOT_PREDICTIONS[(mutation_kind, controller_contract)])


def passive_patch_required_predictions(controller_contract: Any) -> List[Dict[str, Any]]:
    """Return the Backup predictions a passive_patch freezes before the PATCH, in evaluation order."""
    _require_contract(controller_contract)
    return _prediction_dicts(_PATCH_PREDICTIONS[controller_contract])


def freeze_one_shot_backups(
    mutation_kind: Any, controller_contract: Any, inventory: Any, namespace: str, concrete_backups: Any = None
) -> Dict[str, Dict[str, Any]]:
    """Return the frozen Backup categories of a one-shot create, or raise.

    passive_restore predicts every category from the strict Backup inventory;
    full_restore takes its three concrete ACM Restore Backups as seven-field
    projections and derives the rest. A legacy hive/cluster credential Backup
    correlated from the credentials Backup, or a 2.17 -active prediction that
    differs from its frozen category, blocks the create (amendment-2 section 4.1).
    """
    predictions = one_shot_required_predictions(mutation_kind, controller_contract)
    concrete_categories = [p["freeze_as"] for p in predictions if p["selection"] == "concrete"]
    frozen = _concrete_backups(concrete_backups, concrete_categories, namespace)
    return _freeze(predictions, inventory, namespace, frozen)


def freeze_passive_patch_backups(controller_contract: Any, inventory: Any, namespace: str) -> Dict[str, Dict[str, Any]]:
    """Return the four frozen Backup categories of a passive_patch, or raise before the PATCH.

    Upstream selection first, R4-04 eligibility on the selected Backup only: a
    missing, tied or ineligible selection, or a 2.17 -active prediction that
    differs from its category, blocks. Resume reuses the journaled result and
    never calls this again (August section 4).
    """
    return _freeze(passive_patch_required_predictions(controller_contract), inventory, namespace, {})


BACKUP_RECOVERY_GUIDANCE = (
    "Unpause the BackupSchedule if paused, wait for a clean set to sync to the destination hub, or roll back."
)


def activation_mutation_kind(method: str, activation_method: str) -> str:
    if method == "passive":
        return "passive_restore" if activation_method == "restore" else "passive_patch"
    return "full_restore"


def freeze_activation_backups(kind: str, contract: str, inventory: Any, namespace: str) -> Dict[str, Dict[str, Any]]:
    """Freeze a fresh activation's Backup choices, stopping at the first refusal."""
    try:
        return _activation_backups(kind, contract, inventory, namespace)
    except MigrationEvidenceError as exc:
        raise MigrationEvidenceError(exc.code, f"{exc.detail}. {BACKUP_RECOVERY_GUIDANCE}") from exc


def check_activation_backups(kind: str, contract: str, inventory: Any, namespace: str) -> Dict[str, Any]:
    """Evaluate the same choices without freezing them and report every independent refusal."""
    failures: List[str] = []
    backups = _activation_backups(kind, contract, inventory, namespace, failures)
    if failures:
        return {"eligible": False, "message": " | ".join(failures) + ". " + BACKUP_RECOVERY_GUIDANCE, "backups": {}}
    names = {category: item["name"] for category, item in sorted(backups.items())}
    selected = ", ".join(f"{category}={name}" for category, name in names.items())
    return {
        "eligible": True,
        "message": f"Secondary hub Backups eligible for activation ({selected})",
        "backups": names,
    }


def _activation_backups(
    kind: str, contract: str, inventory: Any, namespace: str, failures: Optional[List[str]] = None
) -> Dict[str, Dict[str, Any]]:
    if kind == "passive_patch":
        return _freeze(passive_patch_required_predictions(contract), inventory, namespace, {}, failures)

    predictions = one_shot_required_predictions(kind, contract)
    if kind == "passive_restore":
        return _freeze(predictions, inventory, namespace, {}, failures)

    # Full restore turns three direct selections into concrete Restore spec fields.
    # Resolve them before the correlated selections, in the same generation.
    direct = [dict(p, selection="latest") for p in predictions if p["selection"] == "concrete"]
    names: Dict[str, str] = {}
    frozen = _freeze(direct, inventory, namespace, {}, failures, names)
    if len(names) == len(direct):
        try:
            require_same_backup_generation(list(names.values()))
        except MigrationEvidenceError as exc:
            if failures is None:
                raise
            failures.append(str(exc))
    return _freeze(predictions, inventory, namespace, frozen, failures, names)


def predict_one_shot_child_names(
    mutation_kind: Any, controller_contract: Any, acm_restore_name: Any, frozen_backups: Any
) -> Dict[str, str]:
    """Return every required role's generated child name; raise on a collision.

    Run before the create so a collision, including one produced by the
    252-character truncation, blocks with zero ACM Restore mutation
    (amendment-2 section 4.2).
    """
    roles = _one_shot_roles(mutation_kind, controller_contract, frozen_backups)
    return _predict_names(acm_restore_name, frozen_backups, [(role, cat, field is None) for role, cat, field in roles])


def predict_passive_patch_child_names(
    controller_contract: Any, acm_restore_name: Any, frozen_backups: Any
) -> Dict[str, str]:
    """Return the generated child names a passive_patch may produce; raise on a collision.

    Run before the PATCH (amendment-2 section 4.2 "before creating or
    patching"), so a collision blocks with zero ACM Restore mutation.
    """
    _require_contract(controller_contract)
    _require_categories(frozen_backups, PASSIVE_PATCH_CATEGORIES, ())
    return _predict_names(acm_restore_name, frozen_backups, _PATCH_NAME_ROLES)


def predict_passive_patch_credential_variants(
    controller_contract: Any, inventory: Any, activation_credentials: Any, namespace: str
) -> str:
    """Decide the legacy passive_patch hive/cluster credential requests before the PATCH.

    PR C decisions amendment section 1.2 rule 1, on the strictly complete Backup
    inventory of the final pre-PATCH boundary. The controller resolves both
    requests from the latest Credentials Backup, which must be the frozen
    activation_credentials Backup: its seven-field projection must equal the
    frozen one, so a same-name replacement is refused. "shortcut": its
    spec.orLabelSelectors is non-empty, so both requests reuse it.
    "no_candidate": neither token correlates with it. "not_requested": 2.17
    has no such request types. A different latest Backup, a correlated
    selection, an ambiguity or a malformed inventory raises, so the PATCH is
    never issued.
    """
    _require_contract(controller_contract)
    try:
        frozen = validate_backup_projection(activation_credentials, namespace)
    except MigrationEvidenceError as exc:
        raise MigrationEvidenceError("frozen_backups_invalid", str(exc)) from exc
    activation_credentials_name = frozen["name"]
    if controller_contract == _ACTIVE:
        return "not_requested"
    raw = predict_latest_backup(inventory, "Credentials")[1]
    if raw is None or raw["metadata"]["name"] != activation_credentials_name:
        raise MigrationEvidenceError(
            "credential_variant_source_mismatch",
            f"the latest Credentials Backup is not the frozen {activation_credentials_name}",
        )
    if normalize_backup_evidence(raw, namespace) != frozen:
        raise MigrationEvidenceError(
            "credential_variant_source_mismatch",
            f"the latest Credentials Backup {activation_credentials_name} was replaced or drifted since the freeze",
        )
    spec = raw.get("spec", {})
    selectors = spec.get("orLabelSelectors") if isinstance(spec, dict) else None
    if not isinstance(spec, dict) or not (selectors is None or isinstance(selectors, list)):
        raise MigrationEvidenceError(
            "malformed_inventory", f"Backup {activation_credentials_name} has a malformed spec"
        )
    if selectors:
        return "shortcut"
    for resource_type in _CREDENTIAL_VARIANTS:
        if predict_correlated_backup(inventory, activation_credentials_name, resource_type)[0] != "none":
            raise MigrationEvidenceError(
                "legacy_credential_variant_selected",
                f"a {resource_type} Backup correlates with {activation_credentials_name}",
            )
    return "no_candidate"


def require_no_credential_variant_children(
    controller_contract: Any, *, acm_restore_name: str, acm_restore_uid: str, namespace_restores: Any
) -> None:
    """Raise when a legacy owner child restores a dedicated hive or cluster credential Backup.

    PR C decisions amendment section 1.2 rules 3 and 6, for completion and every
    later evidence revalidation of a legacy passive_patch: every exact-owner
    child of the strictly complete namespace LIST counts, historical ones
    included, and the test is the controller's own substring predicate.
    """
    _require_contract(controller_contract)
    if not _non_empty_str(acm_restore_name) or not _non_empty_str(acm_restore_uid):
        raise MigrationEvidenceError("malformed_child_expectation", "the owner identity must be non-empty")
    _by_name, members = _namespace_restores(namespace_restores, acm_restore_name, acm_restore_uid)
    if controller_contract == _ACTIVE:
        return
    tokens = [SCHEDULE_TOKENS[resource_type] for resource_type in _CREDENTIAL_VARIANTS]
    for name, raw in members:
        backup_name = _child_backup_name(raw)
        if not isinstance(backup_name, str):
            raise MigrationEvidenceError("malformed_velero_restore", f"owner child {name} has no spec.backupName")
        if any(token in backup_name for token in tokens):
            raise MigrationEvidenceError(
                "credential_variant_child", f"owner child {name} restores a dedicated hive/cluster credential Backup"
            )


def one_shot_completion(
    mutation_kind: Any,
    controller_contract: Any,
    *,
    acm_restore_name: str,
    acm_restore_uid: str,
    namespace: str,
    frozen_backups: Any,
    status_names: Any,
    namespace_restores: Any,
    acm_phase: Any,
) -> Dict[str, List[Dict[str, Any]]]:
    """Return the child lists of a completed one-shot Restore, or raise.

    namespace_restores is the strictly complete Velero Restore LIST of the
    namespace: status locators resolve against it directly, and the owner
    members are the objects is_owned_by selects from it.

    Amendment-2 section 4.1 roles are satisfied first, then, independently,
    the section 4.2 owner membership: every owner child Completed and bound to
    a Backup frozen for this mutation kind and lane.
    """
    roles = _one_shot_roles(mutation_kind, controller_contract, frozen_backups)
    names = _status_names(status_names)
    by_name, members = _namespace_restores(namespace_restores, acm_restore_name, acm_restore_uid)
    if not acm_phase_accepts(mutation_kind, controller_contract, acm_phase):
        raise MigrationEvidenceError("acm_phase_not_accepted", f"ACM Restore phase {acm_phase!r} is not Finished")
    # Amendment-2 section 4.2 immutable absence: an unfrozen legacy generic
    # category keeps its status locator empty.
    generic_absent = controller_contract == _LEGACY and "activation_resources_generic" not in frozen_backups
    if mutation_kind == "passive_restore" and generic_absent and names[_GEN] != "":
        raise MigrationEvidenceError("unexpected_status_name", f"status.{_GEN} names an unfrozen generic child")
    owner = (namespace, acm_restore_name, acm_restore_uid)
    entries: Dict[str, Tuple[str, Dict[str, Any]]] = {}
    for role, category, field in roles:
        backup_name = frozen_backups[category]["name"]
        if field:
            raw = _published_child(by_name, names, field)
        else:
            published_child = entries[_ACTIVE_PUBLISHED_ROLE[role]][1]["name"]
            raw = _unpublished_child(members, backup_name, published_child, role)
        entries[role] = (category, _child_entry(raw, *owner, backup_name))
    if len({entry["name"] for _category, entry in entries.values()}) != len(entries):
        raise MigrationEvidenceError("role_child_collision", "two required roles resolve to one child")
    frozen_names = {backup["name"] for backup in frozen_backups.values()}
    for name, raw in members:
        backup_name = _child_backup_name(raw)
        if not _non_empty_str(backup_name):
            raise MigrationEvidenceError("malformed_velero_restore", f"owner child {name} has no spec.backupName")
        if backup_name not in frozen_names:
            raise MigrationEvidenceError(
                "owner_child_unfrozen_backup", f"owner child {name} restores an unfrozen Backup"
            )
        _child_entry(raw, *owner, backup_name)
    return _child_lists(entries.values())


def passive_patch_completion(
    controller_contract: Any,
    *,
    acm_restore_name: str,
    acm_restore_uid: str,
    namespace: str,
    frozen_backups: Any,
    precondition_status_names: Any,
    status_names: Any,
    namespace_restores: Any,
    acm_phase: Any,
) -> Dict[str, List[Dict[str, Any]]]:
    """Return the consumed child lists of a completed passive_patch, or raise.

    namespace_restores is the strictly complete namespace LIST, used as in
    one_shot_completion.

    August section 5 legacy and 2.17 passive_patch contracts. Every cohort
    member must be Completed, but only children consumed by this transaction
    are returned; historical cohort children are checked, never journaled
    (amendment-2 section 5.2). On the legacy lanes a hive/cluster child blocks,
    and the unsuffixed child of the frozen credentials Backup, when the LIST
    holds it, is bound and journaled (PR C decisions amendment section 1.2).
    """
    _require_contract(controller_contract)
    _require_categories(frozen_backups, PASSIVE_PATCH_CATEGORIES, ())
    before = _status_names(precondition_status_names)
    after = _status_names(status_names)
    if before[_MC] != "":
        raise MigrationEvidenceError("precondition_status_invalid", f"precondition status.{_MC} must be empty")
    by_name, members = _namespace_restores(namespace_restores, acm_restore_name, acm_restore_uid)
    if not acm_phase_accepts("passive_patch", controller_contract, acm_phase):
        raise MigrationEvidenceError("acm_phase_not_accepted", f"ACM Restore phase {acm_phase!r} is not accepted")
    require_no_credential_variant_children(
        controller_contract,
        acm_restore_name=acm_restore_name,
        acm_restore_uid=acm_restore_uid,
        namespace_restores=namespace_restores,
    )
    owner = (namespace, acm_restore_name, acm_restore_uid)
    bound = _patch_bound_fields(controller_contract, before, after)
    consumed: List[Tuple[str, Dict[str, Any]]] = []
    if controller_contract == _LEGACY:
        shared = generated_child_name(acm_restore_name, frozen_backups["activation_credentials"]["name"])
        if shared in by_name:
            _check_child(consumed, by_name[shared], owner, frozen_backups, "activation_credentials")
    # Every current locator resolves to an owned, Completed child; only the
    # bound associations are journaled, so unchanged historical children are
    # checked but never rebound.
    for field in STATUS_NAME_FIELDS:
        if after[field]:
            raw = _published_child(by_name, after, field)
            _check_child(consumed, raw, owner, frozen_backups, _PATCH_CATEGORIES[field] if field in bound else None)
    cohort = passive_patch_cohort(controller_contract, [raw for _name, raw in members], after)
    if controller_contract == _ACTIVE:
        for raw, category in _patch_active_children(cohort, members, after, frozen_backups):
            _check_child(consumed, raw, owner, frozen_backups, category)
    for raw in cohort:
        _child_entry(raw, *owner, None)
    return _child_lists(consumed)


def normalize_child_list(entries: Any) -> List[Dict[str, Any]]:
    """Return one child list sorted by name, collapsing identical duplicate entries.

    August section 5 "Journaled child evidence": a duplicate locator collapses
    only when every observed field agrees; conflicting evidence is malformed.
    """
    if not isinstance(entries, list) or not all(
        isinstance(entry, dict) and _non_empty_str(entry.get("name")) for entry in entries
    ):
        raise MigrationEvidenceError("malformed_child_entry", "a child list must hold entries with non-empty names")
    by_name: Dict[str, Dict[str, Any]] = {}
    for entry in entries:
        if by_name.setdefault(entry["name"], entry) != entry:
            raise MigrationEvidenceError(
                "conflicting_child_evidence", f"child {entry['name']} has conflicting evidence"
            )
    return [by_name[name] for name in sorted(by_name)]


def _non_empty_str(value: Any) -> bool:
    return isinstance(value, str) and bool(value)


def _require_kind(mutation_kind: Any, allowed: Tuple[str, ...]) -> None:
    if mutation_kind not in allowed:
        raise MigrationEvidenceError("unsupported_mutation_kind", f"mutation kind {mutation_kind!r} is not supported")


def _require_contract(controller_contract: Any) -> None:
    if controller_contract not in ACM_MINOR_CONTRACTS.values():
        raise MigrationEvidenceError(
            "unknown_controller_contract", f"controller contract {controller_contract!r} is not pinned"
        )


def _require_categories(frozen_backups: Any, required: Tuple[str, ...], optional: Tuple[str, ...]) -> None:
    if not isinstance(frozen_backups, dict) or not set(required) <= set(frozen_backups) <= set(required + optional):
        raise MigrationEvidenceError("frozen_backups_invalid", "the frozen Backup categories do not fit the mutation")
    for backup in frozen_backups.values():
        if not isinstance(backup, dict) or not _non_empty_str(backup.get("name")):
            raise MigrationEvidenceError("frozen_backups_invalid", "a frozen Backup has no name")


def _prediction_dicts(predictions: Tuple[_Prediction, ...]) -> List[Dict[str, Any]]:
    return [
        {
            "resource_type": resource_type,
            "selection": selection,
            "source_category": source,
            "decision": decision,
            "freeze_as": category,
        }
        for resource_type, selection, source, decision, category in predictions
    ]


def _freeze(
    predictions: List[Dict[str, Any]],
    inventory: Any,
    namespace: str,
    frozen: Dict[str, Dict[str, Any]],
    failures: Optional[List[str]] = None,
    names: Optional[Dict[str, str]] = None,
) -> Dict[str, Dict[str, Any]]:
    """Evaluate predictions in order, preserving selected names for dependent diagnostics."""
    if names is None:
        names = {category: item["name"] for category, item in frozen.items()}
    for prediction in predictions:
        if prediction["selection"] == "concrete":
            continue
        source_category = prediction["source_category"]
        if source_category and source_category not in names:
            # Preflight already reported the failed source selection.
            continue
        category = prediction["freeze_as"]
        if prediction["decision"] == "equals" and category not in names:
            continue
        try:
            _freeze_prediction(prediction, inventory, namespace, frozen, names)
        except MigrationEvidenceError as exc:
            refusal = MigrationEvidenceError(exc.code, f"{prediction['resource_type']}: {exc.detail}")
            if failures is None:
                raise refusal from exc
            failures.append(str(refusal))
    return frozen


def _freeze_prediction(
    prediction: Dict[str, Any],
    inventory: Any,
    namespace: str,
    frozen: Dict[str, Dict[str, Any]],
    names: Dict[str, str],
) -> None:
    resource_type = prediction["resource_type"]
    category = prediction["freeze_as"]
    rule = prediction["decision"]
    source = names.get(prediction["source_category"])
    if prediction["selection"] == "latest":
        _evidence, raw = predict_latest_backup(inventory, resource_type)
    else:
        _evidence, raw = predict_correlated_backup(inventory, source, resource_type)
    if rule == "none_required":
        if raw is not None:
            raise MigrationEvidenceError(
                "legacy_credential_variant_selected", f"Backup {raw['metadata']['name']} correlates with {source}"
            )
        return
    if raw is not None:
        if rule != "equals":
            names[category] = raw["metadata"]["name"]
        evidence = normalize_backup_evidence(raw, namespace)
    else:
        evidence = None
    if rule == "equals":
        if evidence is None or evidence["name"] != names[category]:
            observed = evidence["name"] if evidence is not None else "no Backup"
            raise MigrationEvidenceError(
                "active_prediction_mismatch", f"prediction {observed} differs from Backup {names[category]}"
            )
    elif evidence is not None:
        frozen[category] = evidence
    elif rule == "required":
        raise MigrationEvidenceError("required_prediction_missing", "no Backup is selected")


def _concrete_backups(concrete_backups: Any, categories: List[str], namespace: str) -> Dict[str, Dict[str, Any]]:
    if not categories:
        if concrete_backups is not None:
            raise MigrationEvidenceError("concrete_backups_invalid", "this mutation takes no concrete Backups")
        return {}
    try:
        _require_categories(concrete_backups, tuple(categories), ())
        return {
            category: validate_backup_projection(backup, namespace) for category, backup in concrete_backups.items()
        }
    except MigrationEvidenceError as exc:
        raise MigrationEvidenceError("concrete_backups_invalid", str(exc)) from exc


def _one_shot_roles(
    mutation_kind: Any, controller_contract: Any, frozen_backups: Any
) -> Tuple[Tuple[str, str, Optional[str]], ...]:
    _require_kind(mutation_kind, _ONE_SHOT_KINDS)
    _require_contract(controller_contract)
    _require_categories(frozen_backups, *FROZEN_CATEGORIES[(mutation_kind, controller_contract)])
    # An absent optional category is the immutable no-candidate decision: no role.
    return tuple(role for role in _ONE_SHOT_ROLES[(mutation_kind, controller_contract)] if role[1] in frozen_backups)


def _predict_names(acm_restore_name: Any, frozen_backups: Dict[str, Any], roles: Any) -> Dict[str, str]:
    names = {
        role: generated_child_name(acm_restore_name, frozen_backups[category]["name"], active_suffix=active)
        for role, category, active in roles
    }
    if len(set(names.values())) != len(names):
        raise MigrationEvidenceError("generated_name_collision", "two required roles share a generated child name")
    return names


def _status_names(status_names: Any) -> Dict[str, str]:
    if (
        not isinstance(status_names, dict)
        or set(status_names) != set(STATUS_NAME_FIELDS)
        or not all(isinstance(value, str) for value in status_names.values())
    ):
        raise MigrationEvidenceError("malformed_status_names", "status names must be the four Restore-name strings")
    return status_names


def _owner_children(owner_children: Any) -> List[Tuple[str, Dict[str, Any]]]:
    """Return (name, raw) pairs of the owner-filtered child list."""
    if not isinstance(owner_children, list):
        raise MigrationEvidenceError("malformed_owner_children", "the owner-filtered children must be a list")
    pairs = []
    for raw in owner_children:
        metadata = _child_parts(raw)[0]
        pairs.append((metadata.get("name"), raw))
    names = [name for name, _raw in pairs]
    if not all(_non_empty_str(name) for name in names) or len(set(names)) != len(names):
        raise MigrationEvidenceError("malformed_owner_children", "owner children need unique non-empty names")
    return pairs


def _patch_bound_fields(controller_contract: str, before: Dict[str, str], after: Dict[str, str]) -> Set[str]:
    """Return the status fields whose child binds to a frozen category (August section 5).

    The new ManagedClusters association always binds; legacy
    restoreOnlyManagedClusters also always publishes credentials and generic;
    any other association binds only when the patch changed it.
    """
    required = [_MC, _CREDS, _GEN] if controller_contract == _LEGACY else [_MC]
    for field in required:
        if after[field] == "":
            raise MigrationEvidenceError("required_status_name_missing", f"status.{field} is empty")
    changed = {field for field in STATUS_NAME_FIELDS if after[field] != before[field]}
    for field in STATUS_NAME_FIELDS:
        if field in changed and after[field] == "":
            raise MigrationEvidenceError("status_name_cleared", f"status.{field} was cleared by the patch")
    return set(required) | changed


def _patch_active_children(
    cohort: List[Any], members: List[Tuple[str, Any]], after: Dict[str, str], frozen_backups: Dict[str, Any]
) -> List[Tuple[Any, str]]:
    """Return the 2.17 -active credentials/generic children with the category each binds to.

    Every current-cohort -active variant of the credentials or generic locator
    binds to its activation category; without one, exactly one -active member
    bound to that category is still required (August section 5, 2.17 steps 3
    and 5).
    """
    children: List[Tuple[Any, str]] = []
    for field, category in ((_CREDS, "activation_credentials"), (_GEN, "activation_resources_generic")):
        current = [raw for raw in cohort if _is_active_variant_of(raw, after[field])]
        if not current:
            current = [_active_variant(members, frozen_backups[category]["name"], category)]
        children.extend((raw, category) for raw in current)
    return children


def _check_child(
    consumed: List[Tuple[str, Dict[str, Any]]],
    raw: Any,
    owner: Tuple[str, str, str],
    frozen_backups: Dict[str, Any],
    category: Optional[str],
) -> None:
    entry = _child_entry(raw, *owner, frozen_backups[category]["name"] if category else None)
    if category:
        consumed.append((category, entry))


def _namespace_restores(
    namespace_restores: Any, owner_name: str, owner_uid: str
) -> Tuple[Dict[str, Any], List[Tuple[str, Any]]]:
    """Return the namespace LIST by name and its exact-owner members as (name, raw) pairs."""
    try:
        restores = _owner_children(namespace_restores)
    except MigrationEvidenceError as exc:
        if exc.code != "malformed_owner_children":
            raise
        raise MigrationEvidenceError("malformed_restore_list", str(exc)) from exc
    return dict(restores), [(name, raw) for name, raw in restores if is_owned_by(raw, owner_name, owner_uid)]


def _published_child(children: Dict[str, Any], names: Dict[str, str], field: str) -> Any:
    name = names[field]
    if not name:
        raise MigrationEvidenceError("required_status_name_missing", f"status.{field} is empty")
    if name not in children:
        raise MigrationEvidenceError(
            "required_child_missing", f"status.{field} names {name}, which is not in the namespace"
        )
    return children[name]


def _unpublished_child(members: List[Tuple[str, Any]], backup_name: str, published_name: str, role: str) -> Any:
    """Locate a 2.17 -active role: the one owner child bound to its Backup other than the published child."""
    matches = [raw for name, raw in members if name != published_name and _child_backup_name(raw) == backup_name]
    return _exactly_one(matches, role)


def _active_variant(children: List[Tuple[str, Any]], backup_name: str, category: str) -> Any:
    """Locate a 2.17 passive_patch -active child: the one -active owner child bound to the category."""
    matches = [
        raw for name, raw in children if name.endswith(_ACTIVE_SUFFIX) and _child_backup_name(raw) == backup_name
    ]
    return _exactly_one(matches, category)


def _is_active_variant_of(raw: Any, locator: str) -> bool:
    name = _child_parts(raw)[0].get("name")
    return bool(locator) and name.endswith(_ACTIVE_SUFFIX) and _trim_active(name) == _trim_active(locator)


def _exactly_one(matches: List[Any], label: str) -> Any:
    if not matches:
        raise MigrationEvidenceError("active_child_missing", f"no -active owner child satisfies {label}")
    if len(matches) > 1:
        raise MigrationEvidenceError("active_child_ambiguous", f"{len(matches)} owner children satisfy {label}")
    return matches[0]


def _child_parts(raw: Any) -> Tuple[Dict[str, Any], Dict[str, Any], Dict[str, Any], List[Dict[str, Any]]]:
    """Return (metadata, spec, status, ownerReferences) of a structurally sound Velero Restore."""
    if not isinstance(raw, dict) or not isinstance(raw.get("metadata"), dict):
        raise MigrationEvidenceError("malformed_velero_restore", "a Velero Restore must be an object with metadata")
    metadata = raw["metadata"]
    spec = raw.get("spec", {})
    status = raw.get("status", {})
    refs = metadata.get("ownerReferences", [])
    if not isinstance(spec, dict) or not isinstance(status, dict) or not isinstance(refs, list):
        raise MigrationEvidenceError("malformed_velero_restore", "Velero Restore spec/status/ownerReferences")
    for ref in refs:
        if not isinstance(ref, dict) or ("controller" in ref and not isinstance(ref["controller"], bool)):
            raise MigrationEvidenceError("malformed_velero_restore", "a Velero Restore ownerReference is malformed")
    return metadata, spec, status, refs


def _child_backup_name(raw: Any) -> Any:
    spec = _child_parts(raw)[1]
    return spec.get("backupName")


def _ref_group(ref: Dict[str, Any]) -> Optional[str]:
    api_version = ref.get("apiVersion")
    if not isinstance(api_version, str) or "/" not in api_version:
        return None
    group, version = api_version.split("/", 1)
    return group if version else None


def _is_acm_restore(ref: Dict[str, Any], owner_name: str, owner_uid: str) -> bool:
    return (
        _ref_group(ref) == _OWNER_GROUP
        and ref.get("kind") == "Restore"
        and ref.get("name") == owner_name
        and ref.get("uid") == owner_uid
    )


def _require_owner(raw: Any, owner_name: str, owner_uid: str) -> None:
    refs = _child_parts(raw)[3]
    controllers = [ref for ref in refs if ref.get("controller") is True]
    if not controllers:
        raise MigrationEvidenceError("velero_restore_owner_missing", "the Velero Restore has no controller owner")
    if len(controllers) > 1:
        raise MigrationEvidenceError("velero_restore_owner_ambiguous", "the Velero Restore has several controllers")
    if not _is_acm_restore(controllers[0], owner_name, owner_uid):
        raise MigrationEvidenceError(
            "velero_restore_owner_mismatch", "the Velero Restore controller is not the ACM Restore"
        )


def _child_entry(
    raw: Any, namespace: str, owner_name: str, owner_uid: str, expected_backup_name: Optional[str]
) -> Dict[str, Any]:
    """Validate an owned, Completed child; bind it when a Backup is expected.

    Checks run in a fixed order: structure, namespace, name/uid, owner,
    backupName, phase. None as the expected Backup checks a historical cohort
    member without binding it.
    """
    if not all(_non_empty_str(value) for value in (namespace, owner_name, owner_uid)):
        raise MigrationEvidenceError("malformed_child_expectation", "namespace and owner identity must be non-empty")
    metadata, spec, status, _refs = _child_parts(raw)
    if metadata.get("namespace") != namespace:
        raise MigrationEvidenceError("velero_restore_namespace_mismatch", f"a child is not in namespace {namespace!r}")
    name = metadata.get("name")
    uid = metadata.get("uid")
    if not _non_empty_str(name) or not _non_empty_str(uid):
        raise MigrationEvidenceError("malformed_velero_restore", "Velero Restore name and uid must be non-empty")
    _require_owner(raw, owner_name, owner_uid)
    backup_name = spec.get("backupName")
    if not _non_empty_str(backup_name):
        raise MigrationEvidenceError("malformed_velero_restore", f"Velero Restore {name} has no spec.backupName")
    if expected_backup_name is not None and backup_name != expected_backup_name:
        raise MigrationEvidenceError(
            "velero_restore_backup_mismatch",
            f"Velero Restore {name} restores {backup_name}, not {expected_backup_name}",
        )
    phase = status.get("phase")
    if phase is None:
        raise MigrationEvidenceError("velero_restore_phase_missing", f"Velero Restore {name} has no status.phase")
    if not isinstance(phase, str):
        raise MigrationEvidenceError("velero_restore_phase_malformed", f"Velero Restore {name} phase is not a string")
    # Completed is the only successful terminal Velero Restore phase in restore_types.go at Velero
    # v1.18.4 and openshift/velero oadp-1.6 (#423; see _VELERO_PENDING_PHASES in migration_activation.py).
    if phase != "Completed":
        raise MigrationEvidenceError("velero_restore_not_completed", f"Velero Restore {name} phase is {phase!r}")
    return {"namespace": namespace, "name": name, "uid": uid, "backup_name": backup_name, "phase": "Completed"}


def _child_lists(pairs: Any) -> Dict[str, List[Dict[str, Any]]]:
    """Return the seven name-sorted child lists."""
    lists: Dict[str, List[Dict[str, Any]]] = {key: [] for key in VELERO_RESTORE_LISTS}
    for category, entry in pairs:
        lists[category].append(entry)
    return {key: normalize_child_list(entries) for key, entries in lists.items()}


def _trim_active(name: str) -> str:
    # Go strings.TrimSuffix: one trailing "-active" at most.
    return name[: -len(_ACTIVE_SUFFIX)] if name.endswith(_ACTIVE_SUFFIX) else name
