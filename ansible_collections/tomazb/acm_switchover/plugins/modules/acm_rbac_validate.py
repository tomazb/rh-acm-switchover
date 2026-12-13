# SPDX-License-Identifier: MIT

from __future__ import annotations

DOCUMENTATION = r"""
---
module: acm_rbac_validate
short_description: Validate RBAC permissions for switchover roles
description:
  - Expands the required RBAC permission matrix for a given role configuration and
    summarizes denied permissions into a structured validation result. Does not make
    Kubernetes API calls; callers supply the C(denied_permissions) list from
    SelfSubjectAccessReview results.
  - Each entry of the returned C(permissions) list is C([api_group, resource, verb, namespace]).
    An entry the shipped rule grants on one named object, the C(thanos-object-storage) Secret
    read in the observability namespace, carries the object name as a fifth element; the
    access review must name it, because Kubernetes denies an unnamed review against a rule
    with C(resourceNames).
author:
  - ACM Switchover Contributors (@tomazb)
options:
  hub:
    description: Hub identifier label used in result IDs (e.g. C(primary)).
    required: true
    type: str
  role:
    description: Role profile to expand. C(operator) includes write permissions; C(validator) is read-only.
    type: str
    choices: [operator, validator]
    default: operator
  include_decommission:
    description:
      - Whether to include the permissions required for hub decommission - the cluster-scoped
        deletes and the namespace-scoped reads the teardown issues.
    type: bool
    default: false
  include_import_secret_read:
    description:
      - Whether to include the cluster-wide C(get) on Secrets granted by the opt-in import Secret
        read extension. Hub scope, operator role only.
    type: bool
    default: false
  include_old_hub_finalization:
    description: Whether to include delete permissions required when normal finalization deletes old-hub MCO.
    type: bool
    default: false
  decommission_only:
    description:
      - Whether to expand only the standalone decommission permission surface.
      - Intended for the dedicated decommission role, not switchover preflight.
    type: bool
    default: false
  scope:
    description:
      - Permission surface to expand.
      - C(hub) validates hub cluster permissions.
      - C(managed_cluster) validates the managed-cluster agent namespace used for klusterlet operations.
      - C(import_secret_read) validates the C(get) on Secrets in each of C(managed_cluster_namespaces)
        on the new hub, which klusterlet verification makes for the C(<cluster>-import) Secret.
        Operator role only.
    type: str
    choices: [hub, managed_cluster, import_secret_read]
    default: hub
  managed_cluster_namespaces:
    description:
      - Managed-cluster namespaces to expand for C(scope=import_secret_read). Only valid with that scope.
    type: list
    elements: str
    required: false
  skip_observability:
    description: Whether to omit observability-related permissions from the matrix.
    type: bool
    default: false
  argocd_mode:
    description: Argo CD integration mode affecting which Argo CD permissions are required.
    type: str
    choices: [none, check, manage]
    default: none
  argocd_install_type:
    description: Argo CD installation type; affects operator-specific permissions.
    type: str
    default: unknown
  denied_permissions:
    description: List of permission dicts that were denied by SelfSubjectAccessReview.
    type: list
    elements: dict
    default: []
  result_id:
    description: Optional validation result ID override for workflow-specific summaries.
    type: str
    required: false
  failure_message:
    description: Optional failure message override for workflow-specific summaries.
    type: str
    required: false
  success_message:
    description: Optional success message override for workflow-specific summaries.
    type: str
    required: false
  recommended_action:
    description: Optional remediation text override for workflow-specific summaries.
    type: str
    required: false
"""

EXAMPLES = r"""
- name: Validate operator RBAC on primary hub
  tomazb.acm_switchover.acm_rbac_validate:
    hub: primary
    role: operator
    denied_permissions: "{{ sar_denied_results }}"
  register: rbac_result
"""

from ansible.module_utils.basic import AnsibleModule

from ansible_collections.tomazb.acm_switchover.plugins.module_utils.constants import (
    ACM_NAMESPACE,
    APIEXTENSIONS_K8S_IO,
    APPS,
    ARGOCD_IO,
    BACKUP_NAMESPACE,
    CLUSTER_OPEN_CLUSTER_MANAGEMENT_IO,
    CONFIG_OPENSHIFT_IO,
    CSV_API_GROUP,
    CSV_PLURAL,
    HIVE_CLUSTERDEPLOYMENT_RESOURCE,
    HIVE_OPENSHIFT_IO,
    MANAGED_CLUSTER_AGENT_NAMESPACE,
    MCE_NAMESPACE,
    OADP_OPENSHIFT_IO,
    OBSERVABILITY_NAMESPACE,
    OBSERVABILITY_OPEN_CLUSTER_MANAGEMENT_IO,
    OPERATOR_OPEN_CLUSTER_MANAGEMENT_IO,
    ROUTE_OPENSHIFT_IO,
    THANOS_OBJECT_STORAGE_SECRET,
    VELERO_IO,
)
from ansible_collections.tomazb.acm_switchover.plugins.module_utils.result import (
    ValidationResult,
)

VALID_ROLES = ("operator", "validator")
VALID_ARGOCD_MODES = ("none", "check", "manage")
VALID_SCOPES = ("hub", "managed_cluster", "import_secret_read")

# Cluster-scoped permissions for operator role
OPERATOR_CLUSTER_PERMISSIONS = [
    ("", "namespaces", ["get", "list"]),
    ("", "nodes", ["get", "list"]),
    (CONFIG_OPENSHIFT_IO, "clusteroperators", ["get", "list"]),
    (CONFIG_OPENSHIFT_IO, "clusterversions", ["get", "list"]),
    (CLUSTER_OPEN_CLUSTER_MANAGEMENT_IO, "managedclusters", ["get", "list", "patch"]),
    (HIVE_OPENSHIFT_IO, "clusterdeployments", ["get", "list"]),
    (OPERATOR_OPEN_CLUSTER_MANAGEMENT_IO, "multiclusterhubs", ["get", "list"]),
    (
        OBSERVABILITY_OPEN_CLUSTER_MANAGEMENT_IO,
        "multiclusterobservabilities",
        ["get", "list"],
    ),
]

# Cluster-scoped permissions for validator role (read-only)
VALIDATOR_CLUSTER_PERMISSIONS = [
    ("", "namespaces", ["get", "list"]),
    ("", "nodes", ["get", "list"]),
    (CONFIG_OPENSHIFT_IO, "clusteroperators", ["get", "list"]),
    (CONFIG_OPENSHIFT_IO, "clusterversions", ["get", "list"]),
    (CLUSTER_OPEN_CLUSTER_MANAGEMENT_IO, "managedclusters", ["get", "list"]),
    (HIVE_OPENSHIFT_IO, "clusterdeployments", ["get", "list"]),
    (OPERATOR_OPEN_CLUSTER_MANAGEMENT_IO, "multiclusterhubs", ["get", "list"]),
    (
        OBSERVABILITY_OPEN_CLUSTER_MANAGEMENT_IO,
        "multiclusterobservabilities",
        ["get", "list"],
    ),
]

# Hub namespace-scoped permissions for operator role
OPERATOR_HUB_NAMESPACE_PERMISSIONS: dict[str, list[tuple[str, str, list[str]]]] = {
    # No Secret or ConfigMap row: nothing reads either in the backup namespace, which holds
    # the Velero/OADP cloud credentials (#694).
    BACKUP_NAMESPACE: [
        ("", "pods", ["get", "list"]),
        (
            CLUSTER_OPEN_CLUSTER_MANAGEMENT_IO,
            "backupschedules",
            ["get", "list", "create", "patch", "delete"],
        ),
        (
            CLUSTER_OPEN_CLUSTER_MANAGEMENT_IO,
            "restores",
            ["get", "list", "create", "patch", "delete"],
        ),
        (VELERO_IO, "backups", ["get", "list"]),
        (VELERO_IO, "restores", ["get", "list"]),
        (VELERO_IO, "backupstoragelocations", ["get", "list"]),
        (OADP_OPENSHIFT_IO, "dataprotectionapplications", ["get", "list"]),
    ],
    ACM_NAMESPACE: [
        ("", "pods", ["get", "list"]),
    ],
    OBSERVABILITY_NAMESPACE: [
        ("", "pods", ["get", "list"]),
        ("", "secrets", ["get"]),  # thanos-object-storage only (NAMED_OBJECT_PERMISSIONS)
        (APPS, "deployments", ["get", "patch"]),
        (APPS, "statefulsets", ["get", "patch"]),
        (APPS, "statefulsets/scale", ["get", "patch"]),
        (ROUTE_OPENSHIFT_IO, "routes", ["get"]),
    ],
    MCE_NAMESPACE: [
        ("", "configmaps", ["get", "list", "create", "patch", "delete"]),
    ],
}

# Hub namespace-scoped permissions for validator role (read-only)
VALIDATOR_HUB_NAMESPACE_PERMISSIONS: dict[str, list[tuple[str, str, list[str]]]] = {
    BACKUP_NAMESPACE: [  # No Secret or ConfigMap row (#694)
        ("", "pods", ["get", "list"]),
        (CLUSTER_OPEN_CLUSTER_MANAGEMENT_IO, "backupschedules", ["get", "list"]),
        (CLUSTER_OPEN_CLUSTER_MANAGEMENT_IO, "restores", ["get", "list"]),
        (VELERO_IO, "backups", ["get", "list"]),
        (VELERO_IO, "restores", ["get", "list"]),
        (VELERO_IO, "backupstoragelocations", ["get", "list"]),
        (OADP_OPENSHIFT_IO, "dataprotectionapplications", ["get", "list"]),
    ],
    ACM_NAMESPACE: [
        ("", "pods", ["get", "list"]),
    ],
    OBSERVABILITY_NAMESPACE: [
        ("", "pods", ["get", "list"]),
        ("", "secrets", ["get"]),  # thanos-object-storage only (NAMED_OBJECT_PERMISSIONS)
        (APPS, "deployments", ["get", "list"]),
        (APPS, "statefulsets", ["get", "list"]),
        (ROUTE_OPENSHIFT_IO, "routes", ["get"]),
    ],
    MCE_NAMESPACE: [
        ("", "configmaps", ["get", "list"]),
    ],
}

# Hub rows whose shipped rule names the one object it grants, keyed by
# (namespace, api_group, resource) (#694). Mirrors RBACValidator.NAMED_OBJECT_PERMISSIONS in
# lib/rbac_validator.py. The expansion appends the name to such a row, and the access review
# names the object: Kubernetes denies an unnamed review against a rule with resourceNames.
NAMED_OBJECT_PERMISSIONS: dict[tuple[str, str, str], str] = {
    (OBSERVABILITY_NAMESPACE, "", "secrets"): THANOS_OBJECT_STORAGE_SECRET,
}

# Managed-cluster namespace permissions for operator role
OPERATOR_MANAGED_CLUSTER_NAMESPACE_PERMISSIONS: dict[str, list[tuple[str, str, list[str]]]] = {
    MANAGED_CLUSTER_AGENT_NAMESPACE: [
        ("", "namespaces", ["get"]),  # Preflight confirms the agent namespace exists
        ("", "secrets", ["get", "create", "patch"]),
        (APPS, "deployments", ["get", "patch"]),
    ],
}

# Managed-cluster namespace permissions for validator role (read-only)
VALIDATOR_MANAGED_CLUSTER_NAMESPACE_PERMISSIONS: dict[str, list[tuple[str, str, list[str]]]] = {
    MANAGED_CLUSTER_AGENT_NAMESPACE: [
        ("", "namespaces", ["get"]),  # Preflight confirms the agent namespace exists
        ("", "secrets", ["get"]),
        (APPS, "deployments", ["get"]),
    ],
}

DECOMMISSION_PERMISSIONS = [
    (CLUSTER_OPEN_CLUSTER_MANAGEMENT_IO, "managedclusters", ["delete"]),
    (OPERATOR_OPEN_CLUSTER_MANAGEMENT_IO, "multiclusterhubs", ["delete"]),
    (
        OBSERVABILITY_OPEN_CLUSTER_MANAGEMENT_IO,
        "multiclusterobservabilities",
        ["delete"],
    ),
]

# Opt-in import Secret read extension (#628). Mirrors IMPORT_SECRET_READ_PERMISSIONS in
# lib/rbac_validator.py: cluster-wide when the extension is validated, and per managed-cluster
# namespace on the new hub in preflight.
IMPORT_SECRET_READ_PERMISSIONS = [
    ("", "secrets", ["get"]),
]

OLD_HUB_FINALIZATION_PERMISSIONS = [
    (
        OBSERVABILITY_OPEN_CLUSTER_MANAGEMENT_IO,
        "multiclusterobservabilities",
        ["delete"],
    ),
]

DECOMMISSION_CLUSTER_PERMISSIONS = [
    ("", "namespaces", ["get"]),
    (HIVE_OPENSHIFT_IO, HIVE_CLUSTERDEPLOYMENT_RESOURCE, ["list"]),
    (CLUSTER_OPEN_CLUSTER_MANAGEMENT_IO, "managedclusters", ["get", "list", "delete"]),
    (
        OPERATOR_OPEN_CLUSTER_MANAGEMENT_IO,
        "multiclusterhubs",
        # Named read before the delete and again to prove the hub is gone.
        ["get", "list", "delete"],
    ),
    (
        OBSERVABILITY_OPEN_CLUSTER_MANAGEMENT_IO,
        "multiclusterobservabilities",
        ["get", "list", "delete"],
    ),
]

DECOMMISSION_NAMESPACE_PERMISSIONS: dict[str, list[tuple[str, str, list[str]]]] = {
    ACM_NAMESPACE: [
        ("", "pods", ["get", "list"]),
        # Operator identity: the CSV that owns the ACM operator Deployment, the Deployment
        # itself and its ReplicaSets, read while draining the namespace.
        (CSV_API_GROUP, CSV_PLURAL, ["get", "list"]),
        (APPS, "deployments", ["get"]),
        (APPS, "replicasets", ["get"]),
    ],
    OBSERVABILITY_NAMESPACE: [
        ("", "pods", ["get", "list"]),
    ],
}

# F9: Argo CD permissions split into base and operator-install-only
ARGOCD_BASE_CLUSTER_PERMISSIONS = [
    (ARGOCD_IO, "applications", ["get", "list"]),
    (APIEXTENSIONS_K8S_IO, "customresourcedefinitions", ["get"]),
]

ARGOCD_OPERATOR_CLUSTER_PERMISSIONS = [
    (ARGOCD_IO, "argocds", ["get", "list"]),
]

ARGOCD_MANAGE_EXTRA_CLUSTER_PERMISSIONS = [
    (ARGOCD_IO, "applications", ["patch"]),
]


def _expand_permission_list(
    entries: list[tuple[str, str, list[str]]],
    namespace: str | None = None,
    *,
    name_objects: bool = False,
) -> list[tuple]:
    """Expand (api_group, resource, [verbs]) entries into flat (group, resource, verb, ns) tuples.

    With name_objects, a row in NAMED_OBJECT_PERMISSIONS gets the object name as a fifth element.
    Only the hub namespace rows (and the integrated decommission rows checked with them) pass it,
    as RBACValidator.validate_namespace_permissions names only those. The import Secret read,
    managed-cluster and standalone decommission reviews stay unnamed whatever the namespace: a
    managed cluster whose namespace matches a named row must not borrow its name (#694).
    """
    result: list[tuple] = []
    for api_group, resource, verbs in entries:
        name = NAMED_OBJECT_PERMISSIONS.get((namespace, api_group, resource)) if name_objects else None
        named = (name,) if name else ()
        result.extend((api_group, resource, verb, namespace, *named) for verb in verbs)
    return result


def _deduplicate_permissions(
    permissions: list[tuple],
) -> list[tuple]:
    """Preserve expansion order while removing duplicate permission checks."""
    return list(dict.fromkeys(permissions))


def _expand_import_secret_read(role: str, hub_options: bool, argocd_mode: str, namespaces: list[str]) -> list[tuple]:
    """`get` on Secrets in each mapped cluster's namespace: the post-activation import reads (#628)."""
    if role != "operator":
        raise ValueError("scope import_secret_read is only valid for the operator role")
    if hub_options:
        raise ValueError("scope import_secret_read takes no hub options")
    if argocd_mode != "none":
        raise ValueError("argocd_mode is only valid for hub scope")
    permissions: list[tuple] = []
    for namespace in namespaces:
        permissions.extend(_expand_permission_list(IMPORT_SECRET_READ_PERMISSIONS, namespace=namespace))
    return permissions


def expand_rbac_requirements(
    role: str,
    include_decommission: bool,
    skip_observability: bool,
    argocd_mode: str,
    argocd_install_type: str,
    include_old_hub_finalization: bool = False,
    decommission_only: bool = False,
    scope: str = "hub",
    include_import_secret_read: bool = False,
    managed_cluster_namespaces: list[str] | None = None,
) -> list[tuple]:
    """Return the full flat list of (api_group, resource, verb, namespace) tuples for a given configuration.

    A tuple for a NAMED_OBJECT_PERMISSIONS row carries the object name as a fifth element.

    This mirrors the permission matrix from lib/rbac_validator.py and is used by
    the role's RBAC validation tasks to enumerate what to check via SelfSubjectAccessReview.
    """
    if scope not in VALID_SCOPES:
        raise ValueError(f"Invalid scope '{scope}'. Must be one of: {VALID_SCOPES}")

    if scope == "import_secret_read":
        hub_options = include_decommission or include_old_hub_finalization or decommission_only
        return _expand_import_secret_read(
            role, hub_options or include_import_secret_read, argocd_mode, managed_cluster_namespaces or []
        )

    if managed_cluster_namespaces is not None:
        raise ValueError("managed_cluster_namespaces is only valid for scope import_secret_read")

    if scope == "managed_cluster":
        if include_decommission:
            raise ValueError("include_decommission is only valid for hub scope")
        if include_old_hub_finalization:
            raise ValueError("include_old_hub_finalization is only valid for hub scope")
        if include_import_secret_read:
            raise ValueError("include_import_secret_read is only valid for hub scope")
        if decommission_only:
            raise ValueError("decommission_only is only valid for hub scope")
        if argocd_mode != "none":
            raise ValueError("argocd_mode is only valid for hub scope")

        managed_ns_perms = (
            OPERATOR_MANAGED_CLUSTER_NAMESPACE_PERMISSIONS
            if role == "operator"
            else VALIDATOR_MANAGED_CLUSTER_NAMESPACE_PERMISSIONS
        )
        managed_permissions: list[tuple] = []
        for namespace, ns_perms in managed_ns_perms.items():
            managed_permissions.extend(_expand_permission_list(ns_perms, namespace=namespace))
        return _deduplicate_permissions(managed_permissions)

    if decommission_only:
        if role != "operator":
            raise ValueError("decommission_only is only valid for the operator role")
        if include_import_secret_read:
            # The standalone decommission matrix would otherwise drop the requested read silently.
            raise ValueError("include_import_secret_read is not valid with decommission_only")

        decommission_permissions: list[tuple] = []
        filtered_cluster = [
            (g, r, v)
            for g, r, v in DECOMMISSION_CLUSTER_PERMISSIONS
            if not (skip_observability and g == OBSERVABILITY_OPEN_CLUSTER_MANAGEMENT_IO)
        ]
        decommission_permissions.extend(_expand_permission_list(filtered_cluster))

        for namespace, ns_perms in DECOMMISSION_NAMESPACE_PERMISSIONS.items():
            if skip_observability and namespace == OBSERVABILITY_NAMESPACE:
                continue
            decommission_permissions.extend(_expand_permission_list(ns_perms, namespace=namespace))

        return decommission_permissions

    if include_decommission and role != "operator":
        raise ValueError("include_decommission is only valid for the operator role")

    if include_old_hub_finalization and role != "operator":
        raise ValueError("include_old_hub_finalization is only valid for the operator role")

    if include_import_secret_read and role != "operator":
        raise ValueError("include_import_secret_read is only valid for the operator role")

    if role == "validator" and argocd_mode == "manage":
        raise ValueError("validator role cannot use argocd_mode=manage")

    cluster_perms = OPERATOR_CLUSTER_PERMISSIONS if role == "operator" else VALIDATOR_CLUSTER_PERMISSIONS
    hub_ns_perms = OPERATOR_HUB_NAMESPACE_PERMISSIONS if role == "operator" else VALIDATOR_HUB_NAMESPACE_PERMISSIONS

    permissions: list[tuple] = []

    # Cluster-scoped
    filtered_cluster = [
        (g, r, v)
        for g, r, v in cluster_perms
        if not (skip_observability and g == OBSERVABILITY_OPEN_CLUSTER_MANAGEMENT_IO)
    ]
    permissions.extend(_expand_permission_list(filtered_cluster))

    # Hub namespace-scoped
    for namespace, ns_perms in hub_ns_perms.items():
        if skip_observability and namespace == OBSERVABILITY_NAMESPACE:
            continue
        permissions.extend(_expand_permission_list(ns_perms, namespace=namespace, name_objects=True))

    # Argo CD
    if argocd_mode in {"check", "manage"}:
        if argocd_install_type != "none":
            permissions.extend(_expand_permission_list(ARGOCD_BASE_CLUSTER_PERMISSIONS))
            if argocd_install_type != "vanilla":
                permissions.extend(_expand_permission_list(ARGOCD_OPERATOR_CLUSTER_PERMISSIONS))
            if argocd_mode == "manage" and role == "operator":
                permissions.extend(_expand_permission_list(ARGOCD_MANAGE_EXTRA_CLUSTER_PERMISSIONS))

    # Decommission extras
    if include_decommission:
        filtered_decommission = [
            (g, r, v)
            for g, r, v in DECOMMISSION_PERMISSIONS
            if not (skip_observability and g == OBSERVABILITY_OPEN_CLUSTER_MANAGEMENT_IO)
        ]
        permissions.extend(_expand_permission_list(filtered_decommission))

        # Same namespace-scoped teardown reads the standalone expansion requires, so the
        # integrated sweep gives the same decommission verdict.
        for namespace, ns_perms in DECOMMISSION_NAMESPACE_PERMISSIONS.items():
            if skip_observability and namespace == OBSERVABILITY_NAMESPACE:
                continue
            permissions.extend(_expand_permission_list(ns_perms, namespace=namespace, name_objects=True))

    if include_import_secret_read:
        permissions.extend(_expand_permission_list(IMPORT_SECRET_READ_PERMISSIONS))

    if include_old_hub_finalization and not skip_observability:
        permissions.extend(_expand_permission_list(OLD_HUB_FINALIZATION_PERMISSIONS))

    return _deduplicate_permissions(permissions)


def summarize_rbac_results(
    hub: str,
    denied_permissions: list[dict],
    result_id: str | None = None,
    failure_message: str | None = None,
    success_message: str | None = None,
    recommended_action: str | None = None,
) -> dict:
    result_id = result_id or f"preflight-rbac-{hub}"
    failure_message = failure_message or f"missing required RBAC permissions on {hub} hub"
    success_message = success_message or f"all required RBAC permissions validated on {hub} hub"
    recommended_action = (
        recommended_action or "Grant the documented collection RBAC role before running preflight again"
    )

    if denied_permissions:
        result = ValidationResult(
            id=result_id,
            severity="critical",
            status="fail",
            message=failure_message,
            details={"denied_permissions": denied_permissions},
            recommended_action=recommended_action,
        ).to_dict()
        return {
            "passed": False,
            "critical_failures": len(denied_permissions),
            "results": [result],
        }

    result = ValidationResult(
        id=result_id,
        severity="info",
        status="pass",
        message=success_message,
    ).to_dict()
    return {"passed": True, "critical_failures": 0, "results": [result]}


def main() -> None:
    module = AnsibleModule(
        argument_spec={
            "hub": {"type": "str", "required": True},
            "role": {
                "type": "str",
                "default": "operator",
                "choices": list(VALID_ROLES),
            },
            "include_decommission": {"type": "bool", "default": False},
            "include_old_hub_finalization": {"type": "bool", "default": False},
            "include_import_secret_read": {"type": "bool", "default": False},
            "decommission_only": {"type": "bool", "default": False},
            "scope": {
                "type": "str",
                "default": "hub",
                "choices": list(VALID_SCOPES),
            },
            "managed_cluster_namespaces": {"type": "list", "elements": "str", "required": False},
            "skip_observability": {"type": "bool", "default": False},
            "argocd_mode": {
                "type": "str",
                "default": "none",
                "choices": list(VALID_ARGOCD_MODES),
            },
            "argocd_install_type": {"type": "str", "default": "unknown"},
            "denied_permissions": {"type": "list", "elements": "dict", "default": []},
            "result_id": {"type": "str", "required": False, "default": None},
            "failure_message": {"type": "str", "required": False, "default": None},
            "success_message": {"type": "str", "required": False, "default": None},
            "recommended_action": {"type": "str", "required": False, "default": None},
        },
        supports_check_mode=True,
    )

    try:
        permissions = expand_rbac_requirements(
            role=module.params["role"],
            include_decommission=module.params["include_decommission"],
            include_old_hub_finalization=module.params["include_old_hub_finalization"],
            skip_observability=module.params["skip_observability"],
            argocd_mode=module.params["argocd_mode"],
            argocd_install_type=module.params["argocd_install_type"],
            decommission_only=module.params["decommission_only"],
            scope=module.params["scope"],
            include_import_secret_read=module.params.get("include_import_secret_read", False),
            managed_cluster_namespaces=module.params.get("managed_cluster_namespaces"),
        )
    except ValueError as exc:
        module.fail_json(msg=str(exc))
        return

    summary = summarize_rbac_results(
        hub=module.params["hub"],
        denied_permissions=module.params["denied_permissions"],
        result_id=module.params["result_id"],
        failure_message=module.params["failure_message"],
        success_message=module.params["success_message"],
        recommended_action=module.params["recommended_action"],
    )
    module.exit_json(changed=False, permissions=permissions, **summary)


if __name__ == "__main__":
    main()
