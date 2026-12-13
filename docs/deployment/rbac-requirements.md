# RBAC Requirements for ACM Switchover

**Version**: 1.0.0  
**Last Updated**: May 30, 2026

## Overview

This document details the Role-Based Access Control (RBAC) requirements for the ACM Switchover automation tool. The tool requires specific Kubernetes API permissions to perform hub switchover operations safely and reliably.

## Principle of Least Privilege

The RBAC model is designed following the principle of least privilege:
- **Minimal permissions**: Only permissions required for tool functionality are granted
- **Namespace-scoped when possible**: Permissions are scoped to specific namespaces where applicable
- **Read-only by default**: Write operations are explicitly granted only where needed
- **No wildcard permissions**: All resource types and verbs are explicitly enumerated

Release 1.7.10 keeps RBAC bootstrap parity under automated guardrails: Python
RBAC validation, collection RBAC expansion, root manifests, collection-bundled
manifests, and Helm templates must stay aligned when permissions change.

The bootstrap administrator must be able to read the
`open-cluster-management-observability` Namespace on the target hub. If a
named read confirms it is absent, Bash and collection bootstrap omit that
namespace's Roles and RoleBindings and skip Observability permission validation.

## User Roles

### 1. ACM Switchover Operator
**Purpose**: Full automation service account for executing switchover operations

**Use Cases**:
- Automated switchover execution via CI/CD pipelines
- Container-based deployments running as pods
- Service accounts in production environments

**Permission Level**: Baseline switchover permissions, including old-hub `MultiClusterObservability` cleanup, without `ManagedCluster` or `MultiClusterHub` decommission deletes

### 2. ACM Switchover Validator
**Purpose**: Read-only service account for validation and dry-run operations

**Use Cases**:
- Pre-flight validation checks
- Dry-run mode execution
- Monitoring and health checks
- Compliance verification

**Permission Level**: Read-only access to all required resources

### 3. ACM Administrator (Human User)
**Purpose**: Interactive administration with additional privileges

**Use Cases**:
- Manual switchover execution
- Troubleshooting
- Emergency operations

**Permission Level**: Full operational permissions plus cluster-admin for emergency operations

## Required Kubernetes API Permissions

### Core API Group (v1)

#### Namespaces
- **Resources**: `namespaces`
- **Verbs**: `get`, `list`
- **Scope**: Cluster-wide
- **Purpose**: Validate existence of ACM, backup, and observability namespaces and discover namespace identity during hub validation

#### Nodes
- **Resources**: `nodes`
- **Verbs**: `get`, `list`
- **Scope**: Cluster-wide
- **Purpose**: Read-only cluster health validation before switchover or decommission work

#### Secrets
- **Resources**: `secrets`
- **Verbs**: `get`
- **Resource names**: `thanos-object-storage` only (`resourceNames` on the rule)
- **Scope**: Namespace-scoped (`open-cluster-management-observability`)
- **Purpose**: Verify that the Thanos object storage Secret exists (preflight reads it by name)
- **Not granted**: any Secret in `open-cluster-management-backup`. That namespace holds the Velero/OADP cloud credentials, and no code path reads a Secret there. Releases before #694 granted `get` on every Secret in it.
- **Opt-in, operator only**: `get` cluster-wide through the [import Secret read extension](#optional-import-secret-read-extension), for the `<cluster>-import` read in klusterlet verification after activation. That rule has no `resourceNames`, so an operator who enables it can again read every Secret on the hub, the backup namespace included.

The RBAC preflight and `check_rbac.py` review the observability read with the Secret's name, as Kubernetes requires for a rule with `resourceNames`: an unnamed review of `get` on `secrets` there is denied. A tool from before #694 reviews it unnamed and therefore reports the narrowed grant as missing; update the tool together with the manifests.

#### ConfigMaps
- **Resources**: `configmaps`
- **Verbs**: `get`, `list`, `create`, `patch`, `delete`
- **Scope**: Namespace-scoped (`multicluster-engine`)
- **Purpose**: Read, set and remove the auto-import strategy in the `import-controller-config` ConfigMap. Switchover state is a local file, not a ConfigMap; releases before #694 also granted ConfigMap access in `open-cluster-management-backup`, which nothing used.

#### Pods
- **Resources**: `pods`
- **Verbs**: `get`, `list`
- **Scope**: Namespace-scoped (`open-cluster-management`, `open-cluster-management-backup`, `open-cluster-management-observability`)
- **Purpose**: Monitor ACM, Velero, and observability component health and verify readiness

### OpenShift Config API Group (config.openshift.io)

#### ClusterOperators
- **Resources**: `clusteroperators`
- **Verbs**: `get`, `list`
- **Scope**: Cluster-wide
- **Purpose**: Read-only OpenShift cluster health validation

#### ClusterVersions
- **Resources**: `clusterversions`
- **Verbs**: `get`, `list`
- **Scope**: Cluster-wide
- **Purpose**: Read-only upgrade and cluster version status validation

### Apps API Group (apps/v1)

#### Deployments
- **Resources**: `deployments`
- **Verbs**: `get`, `patch`
- **Scope**: Namespace-scoped (`open-cluster-management-observability`)
- **Purpose**: Restart observatorium-api deployment during post-activation

#### StatefulSets
- **Resources**: `statefulsets`
- **Verbs**: `get`, `patch`
- **Scope**: Namespace-scoped (`open-cluster-management-observability`)
- **Purpose**: Scale Thanos compactor during primary hub preparation

#### Deployments (ACM namespace)
- **Resources**: `deployments`
- **Verbs**: `get`
- **Scope**: Namespace-scoped (`open-cluster-management`), operator role only
- **Purpose**: Decommission operator-identity capture — read the ACM operator `Deployment` named by the owning `ClusterServiceVersion`

#### ReplicaSets
- **Resources**: `replicasets`
- **Verbs**: `get`
- **Scope**: Namespace-scoped (`open-cluster-management`), operator role only
- **Purpose**: Decommission drain ownership classification — walk a Pod's owner chain from its `ReplicaSet` to the operator `Deployment`

#### StatefulSet Scale Subresource
- **Resources**: `statefulsets/scale`
- **Verbs**: `get`, `patch`
- **Scope**: Namespace-scoped (`open-cluster-management-observability`)
- **Purpose**: Scale Thanos compactor during primary hub preparation

### ACM Cluster API Group (cluster.open-cluster-management.io)

#### ManagedClusters
- **Resources**: `managedclusters`
- **Verbs**: `get`, `list`, `patch`
- **Scope**: Cluster-wide
- **Purpose**: 
  - List and monitor managed cluster status
  - Add disable-auto-import annotations during preparation
  - Verify cluster connection post-activation

#### BackupSchedules
- **Resources**: `backupschedules`
- **Verbs**: `get`, `list`, `create`, `patch`, `delete`
- **Scope**: Namespace-scoped (`open-cluster-management-backup`)
- **Purpose**: 
  - Pause/unpause backup schedules
  - Verify backup configuration
  - Fix collision issues
  - Clean up during decommission

#### Restores (ACM)
- **Resources**: `restores`
- **Verbs**: `get`, `list`, `create`, `patch`, `delete`
- **Scope**: Namespace-scoped (`open-cluster-management-backup`)
- **Purpose**: 
  - Create and manage restore operations
  - Monitor restore status
  - Activate managed clusters on secondary hub
  - Set up passive sync for reverse switchover
- **Discovery**: activation requires API discovery to list `restores/status`; that read relies on
  the default `system:discovery` binding, so no additional rule is granted.

### Velero API Group (velero.io)

#### Backups
- **Resources**: `backups`
- **Verbs**: `get`, `list`
- **Scope**: Namespace-scoped (`open-cluster-management-backup`)
- **Purpose**: Verify backup completion and status during pre-flight validation

#### Restores (Velero)
- **Resources**: `restores`
- **Verbs**: `get`, `list`
- **Scope**: Namespace-scoped (`open-cluster-management-backup`)
- **Purpose**: Monitor Velero restore operations

### OADP API Group (oadp.openshift.io)

#### DataProtectionApplications
- **Resources**: `dataprotectionapplications`
- **Verbs**: `get`, `list`
- **Scope**: Namespace-scoped (`open-cluster-management-backup`)
- **Purpose**: Verify OADP operator installation and configuration

### Hive API Group (hive.openshift.io)

#### ClusterDeployments
- **Resources**: `clusterdeployments`
- **Verbs**: `get`, `list`
- **Scope**: Cluster-wide
- **Purpose**: Validate `preserveOnDelete=true` to prevent accidental cluster destruction

### ACM Operator API Group (operator.open-cluster-management.io)

#### MultiClusterHubs
- **Resources**: `multiclusterhubs`
- **Verbs**: `get`, `list` in the baseline ClusterRole; `list` again in the `open-cluster-management` operator Role for namespaced discovery
- **Scope**: `MultiClusterHub` is a namespace-scoped resource living in `open-cluster-management`. The baseline `get`/`list` grant sits in a ClusterRole, which reaches the resource in every namespace without naming one.
- **Purpose**: 
  - Detect ACM version
  - Verify ACM operator installation
  - Discover namespaced `MultiClusterHub` resources before decommission

### OLM API Group (operators.coreos.com)

#### ClusterServiceVersions
- **Resources**: `clusterserviceversions`
- **Verbs**: `get`, `list`
- **Scope**: Namespace-scoped (`open-cluster-management`), operator role only
- **Purpose**: Decommission operator-identity capture — find the `ClusterServiceVersion` owning the `MultiClusterHub` CRD and re-read it by name before the identity is made durable

### Observability API Group (observability.open-cluster-management.io)

#### MultiClusterObservabilities
- **Resources**: `multiclusterobservabilities`
- **Verbs**: `get`, `list`, `delete`
- **Scope**: Cluster-wide
- **Purpose**: 
  - Auto-detect observability component presence
  - Delete old-hub `MultiClusterObservability` during normal finalization when the old hub is kept as secondary

> **Observability RBAC is skipped when MCO is verifiably absent.** When
> preflight detects no `MultiClusterObservability` resources on the hub (a
> successful API lookup returning empty), Observability-scoped RBAC checks —
> including the baseline `MultiClusterObservability` delete validation and the
> Observability namespace-scoped permissions below — are skipped because they
> are not required for that workflow. Detection failure (API/auth errors)
> still fails closed: only a confirmed empty lookup disables the checks.

### Route API Group (route.openshift.io/v1) - OpenShift Only

#### Routes
- **Resources**: `routes`
- **Verbs**: `get`
- **Scope**: Namespace-scoped (`open-cluster-management-observability`)
- **Purpose**: Retrieve route hostnames for connectivity verification

### Argo CD API Groups (validated automatically when Argo CD detection is enabled; additional write permissions required with `--argocd-manage`)

These permissions are validated during preflight when GitOps checks are enabled. The validator first checks for `applications.argoproj.io` to distinguish "no Argo CD installed" from a vanilla install, then uses `argocds.argoproj.io` to detect operator-managed installs. The exact permissions required depend on the Argo CD install type detected on the cluster:

#### All Argo CD installs (vanilla and operator)
- **Resources**: `applications.argoproj.io` (get, list)
- **Resources**: `customresourcedefinitions.apiextensions.k8s.io` (get) — to detect install type
- **Scope**: Cluster-wide

#### Operator-installed Argo CD only (argocds CRD is present)
- **Resources**: `argocds.argoproj.io` (get, list)
- **Scope**: Cluster-wide
- **Purpose**: List Argo CD instances for informational display

#### Additionally required for `--argocd-manage` (operator role only)
- **Resources**: `applications.argoproj.io` (patch)
- **Scope**: Cluster-wide
- **Purpose**: Remove auto-sync from ACM-touching Applications

> **Note**: On vanilla Argo CD installs (no `argocds` CRD), `argocds` permissions are **not** required. When `applications.argoproj.io` is also absent, Argo CD RBAC checks are skipped entirely. The Python CLI and Ansible collection now follow the same install-type detection rules.
> RBAC bootstrap validation checks the permissions shipped by the selected manifests. For the operator role this includes `patch` on `applications.argoproj.io`, because the baseline operator role supports `--argocd-manage`.

## Namespace-Scoped vs Cluster-Scoped Permissions

### Cluster-Scoped Resources
These resources require ClusterRole and ClusterRoleBinding:
- `namespaces` (get/list for validation and discovery)
- `nodes` (read-only health validation)
- `clusteroperators` (read-only health validation)
- `clusterversions` (read-only upgrade/status validation)
- `managedclusters` (ACM-wide operations)
- `multiclusterobservabilities` (auto-detection and old-hub finalization cleanup)
- `clusterdeployments` (safety validation)
- `customresourcedefinitions` (Argo CD install-type detection when GitOps checks are enabled)

`multiclusterhubs` is not in that list: it is a namespace-scoped resource in `open-cluster-management`. Its baseline `get`/`list` grant is still carried by a ClusterRole, which is how one grant reaches the resource in every namespace; a ClusterRole may grant a namespaced resource that way.

### Optional Decommission Extension

Most delete permissions for old-hub teardown are intentionally separated from the default operator role. The baseline operator role includes `delete` on `multiclusterobservabilities` because normal finalization deletes old-hub MCO when observability was detected and the old hub is kept as secondary.
The base deployment binds the baseline operator ClusterRole to the same service account this extension is bound to, so a standalone decommission run still carries it. The extension repeats the `multiclusterobservabilities` read so that it is self-consistent with the calls the standalone teardown makes: a validator or certification run that inspects the extension alone must find that read.

- **ClusterRole**: `acm-switchover-decommission`
- **ClusterRoleBinding**: `acm-switchover-decommission`
- **Additional verbs**:
  - `list` on `clusterdeployments` for the just-in-time `preserveOnDelete` decommission safety check
  - `get`, `delete` on `managedclusters`. `get` is the strict named read the standalone teardown performs before the UID-preconditioned delete and again for absence proof; `list` remains on the baseline operator role
  - `get`, `delete` on `multiclusterhubs`. `get` is the strict named read the standalone teardown performs before the UID-preconditioned delete and again for absence proof; `list` remains on the baseline operator role
  - `get`, `delete` on `multiclusterobservabilities`. `delete` is also present in the baseline operator role for normal finalization. `get` is the strict named read the standalone teardown performs before deletion and again for the final absence proof, listed here so the extension is self-consistent with the calls that teardown makes.

The baseline operator Role in `open-cluster-management` includes `list` on namespaced `multiclusterhubs`, plus the three read-only rules the decommission teardown needs there: `get`, `list` on `clusterserviceversions`, `get` on `deployments` and `get` on `replicasets`. The ClusterServiceVersion and Deployment reads capture the ACM operator identity; the ReplicaSet read classifies Pod ownership during the drain. None of the three is granted by any ClusterRole, and the validator/read-only Role in that namespace carries none of them.
ManagedCluster and MultiClusterHub delete access remains in the opt-in decommission extension so ordinary switchover operators do not receive hub teardown privileges.

Grant this extension only to service accounts that are allowed to run `--decommission`. The baseline operator role covers validation, switchover and finalization without it. Klusterlet verification after activation needs a different opt-in grant when managed clusters are mapped: the [import Secret read extension](#optional-import-secret-read-extension).
Validator/read-only roles must not request this extension.

**Decommission RBAC bootstrap is label-positive:** when applying the decommission extension manifests, the tool selects resources by an explicit decommission-extension label rather than by name pattern. Manifests living alongside the extension that do not carry the label are skipped, so unrelated cluster-scoped Roles or Bindings cannot be applied unintentionally during decommission bootstrap.

### Optional Import Secret Read Extension

Klusterlet verification after activation reads Secret `<cluster>-import` in namespace `<cluster>` on the new hub for every mapped managed cluster. The Python tool maps a cluster when its API URL selects a kubeconfig context; the collection maps the `acm_switchover_managed_clusters` entries that have a `kubeconfig`. The expected hub endpoint comes from that Secret, and a wrong-hub repair applies the manifest it carries. The baseline operator role does not grant this read: its only hub Secret access is the named `thanos-object-storage` read in `open-cluster-management-observability`. The namespaces appear on the new hub only with the restore, so no namespaced Role can be created there in advance. A ClusterRole could list each `<cluster>-import` name in `resourceNames`, but that list would have to follow the fleet as clusters are added or removed, and the preflight review of this read asks about `get` on Secrets in each cluster namespace without naming one, so it would report such a narrowed grant as missing. The grant is a separate, opt-in ClusterRole instead:

- **ClusterRole**: `acm-switchover-import-secret-read`
- **ClusterRoleBinding**: `acm-switchover-import-secret-read`, bound to the operator service account only
- **Verbs**: `get` on `secrets`, cluster-wide, without `resourceNames`; no `list` or `watch`
- **Manifests**: `deploy/rbac/extensions/import-secret-read/`, also bundled with the collection's `rbac_bootstrap` role
- **Switches, all off by default**: `setup-rbac.sh --include-import-secret-read`, Helm `rbac.includeImportSecretReadClusterRole=true`, and the collection's `acm_switchover_rbac_bootstrap.include_import_secret_read: true`. `check_rbac.py --include-import-secret-read` checks the cluster-wide grant, on the secondary hub only in dual-hub mode

> **Security:** this extension lets the operator service account read any Secret in any namespace of the hub it is applied to, including service-account tokens and other credentials. Without `list` or `watch` it cannot enumerate Secrets; it can read a Secret only by name. Apply it only on the hub that becomes active, only when managed clusters are mapped for klusterlet verification, and consider removing the binding once the switchover is finished.

When managed clusters are mapped, preflight reviews `get` on `secrets` in each mapped cluster's namespace on the secondary hub; an access review answers before that namespace exists. A missing grant is a critical preflight failure that names this extension and how to apply it. With no mapped clusters there is no review and no change. In post-activation, a 403 on the read names the Secret (`<cluster>/<cluster>-import`) and the extension.

The validator role never makes this read and refuses the extension. The ACM policy in `deploy/acm-policies/` carries only the baseline roles and does not include this extension, as it does not include the decommission extension.

RBAC validators construct access reviews using Kubernetes API semantics: resources with subresources, such as `statefulsets/scale`, are checked as `resource=statefulsets` and `subresource=scale`.

### Namespace-Scoped Resources
These resources use Role and RoleBinding for specific namespaces:

#### open-cluster-management-backup
No `secrets` or `configmaps` rule (#694): the namespace holds the Velero/OADP cloud credentials, and nothing reads a Secret or ConfigMap there.
- `pods` (get, list)
- `backupschedules` (get, list, create, patch, delete)
- `restores` (get, list, create, patch, delete)
- `backups` (get, list - velero.io)
- `restores` (get, list - velero.io)
- `backupstoragelocations` (get, list - velero.io)
- `dataprotectionapplications` (get, list)

#### open-cluster-management-observability
- `secrets` (get, `resourceNames: [thanos-object-storage]`)
- `pods` (get, list)
- `deployments` (get, patch)
- `statefulsets` (get, patch)
- `statefulsets/scale` (get, patch)
- `routes` (get)

#### multicluster-engine
- `configmaps` (get, list, create, patch, delete)

#### open-cluster-management (if needed)
- `pods` (get, list)
- `multiclusterhubs` (list - operator.open-cluster-management.io) for namespaced ACM hub discovery
- `clusterserviceversions` (get, list - operators.coreos.com) for decommission operator-identity capture (operator role only)
- `deployments` (get - apps) for decommission operator-identity capture (operator role only)
- `replicasets` (get - apps) for decommission drain ownership classification (operator role only)

### Managed-Cluster (Spoke) RBAC

Managed-cluster klusterlet remediation uses a separate RBAC surface in the `open-cluster-management-agent` namespace on spoke clusters:

- `namespaces` (`get`), the `open-cluster-management-agent` Namespace only, for operator and validator: preflight confirms the namespace exists before it checks the permissions below
- `secrets` (`get`, `create`, `patch`) for operator remediation
- `deployments` (`get`, `patch`) for operator remediation
- `secrets` (`get`) and `deployments` (`get`) for validator/read-only inspection

Spoke RBAC is a separate prerequisite from hub RBAC. Both form factors validate the
operator permissions in preflight. The Collection checks entries in
`acm_switchover_managed_clusters` that include a `kubeconfig`. Python checks non-local clusters
in the primary hub inventory whose API URLs select contexts in the validated `KUBECONFIG`
merge. Python reports clusters with no matching context as skipped and omits the check in
restore-only.

The `namespaces` read is a rule in the Role in `open-cluster-management-agent`, with no
`resourceNames`. A Role there authorizes GET of that one Namespace object, not a list of
namespaces, so no ClusterRole is needed. Keep the rule without `resourceNames`: the access
review for the read names no object, and a rule limited to names denies it.

When the read does not return the Namespace, collection preflight records one denial,
`get namespaces`, with one of three fixed reasons, and skips the access reviews for that
cluster. Any other failure of the read, such as a 401 or a 500, fails the task and is reported
as `preflight-runtime-error` instead.

- `agent_namespace_forbidden`: the read was forbidden (403). A Role that predates the rule is
  the likely cause, not the only one: an identity without the rule gets the same answer when
  the namespace does not exist, because the request is authorized before the Namespace is
  looked up.
- `agent_namespace_missing`: the read returned an empty result. A missing namespace gives
  this, and so does a 400, for which `kubernetes.core` returns an empty result.
- `agent_namespace_api_unavailable`: the Namespace kind was not found in the cluster's API
  discovery, so no read was made. `kubernetes.core` also gives this when the `/api/v1`
  discovery call answers 503, because it reads that answer as an empty resource list.

For the missing and the unavailable outcomes, check that the managed cluster's kubeconfig
points at its API server and that the server's `/api/v1` discovery lists `namespaces` before
you conclude that the namespace is absent.

**Upgrading:** a Role applied before the `namespaces` read was added lacks it. Preflight in
both form factors and `check_rbac.py --managed-cluster` can report `agent_namespace_forbidden`.

Re-apply `deploy/acm-policies/policy-managed-cluster-rbac.yaml` only where the policy on the
hub was deployed as shipped and not changed since: the policy and its templates in `enforce`,
enabled, with the shipped placement. The file sets all of these, so re-applying it resets a
policy changed in any of them, for example templates set to `inform` or `InformOnly`, a
disabled policy or a narrowed placement. To see what re-applying would change, run this on the
hub that governs the managed clusters. It changes nothing, and it exits 1 when it finds a
difference:

```bash
kubectl --context <governing-hub> diff -f deploy/acm-policies/policy-managed-cluster-rbac.yaml
```

- If the only differences are the `namespaces` rule added to the two Role templates and the
  policy's description annotation, apart from bookkeeping fields such as
  `metadata.generation`, re-apply the file on that hub with
  `kubectl --context <governing-hub> apply -f` and the same path. The policy then adds the rule
  to the existing Roles on every placed cluster.
- Otherwise (the policy was changed, runs in inform mode, or the Roles were created by hand),
  do not re-apply the shipped file. Add the rule, without `resourceNames`, through the
  configuration you already maintain, such as your own copy of the policy, or by hand on each
  managed cluster to the Roles `acm-switchover-operator` and `acm-switchover-validator` in
  `open-cluster-management-agent`: `apiGroups: [""]`, `resources: ["namespaces"]`,
  `verbs: ["get"]`.

A rule added only by hand is not in the policy's own template. A `musthave` template keeps
rules it does not list, so the policy leaves the added rule in place and its compliance does
not change, but it does not check that rule or restore it if it is removed.

## Security Considerations

### Mitigations for Security Risks

1. **Credential Exposure**
   - **Risk**: Service account tokens could be exposed
   - **Mitigation**: 
     - Use short-lived tokens with token request API
     - Bind RBAC to specific namespaces where possible
     - Audit service account usage regularly
     - Use Pod Security Standards to restrict token mounting

2. **Privilege Escalation**
   - **Risk**: Compromised service account could modify cluster-wide resources
   - **Mitigation**: 
     - No wildcard permissions granted
     - No access to RoleBindings or ClusterRoleBindings
     - Read-only validator role for non-destructive operations
     - The automation only patches documented `ManagedCluster` annotations, but Kubernetes RBAC cannot restrict `patch` to specific JSON paths, fields, annotations, or subfields. Use admission policy and audit controls if your environment requires field-level enforcement.

3. **Data Deletion**
   - **Risk**: Accidental or malicious deletion of critical resources
   - **Mitigation**: 
     - `ManagedCluster` and `MultiClusterHub` delete permissions are isolated in an opt-in decommission-only role
     - Baseline `MultiClusterObservability` delete is required for normal old-hub finalization and is validated only when observability was detected; verified absence avoids the requirement
     - Pre-flight checks verify `preserveOnDelete=true` on ClusterDeployments
     - State tracking prevents repeat destructive operations
     - Dry-run mode available for validation

4. **Secret Access**
   - **Risk**: Unauthorized access to sensitive credentials
   - **Mitigation**: 
     - Baseline hub Secret access is one named `get`: `thanos-object-storage` in `open-cluster-management-observability`
     - No baseline role can read a Secret in `open-cluster-management-backup`, where the Velero/OADP cloud credentials live
     - The cluster-wide Secret `get` needed by klusterlet verification is isolated in the opt-in import Secret read extension, off by default and never granted to the validator role
     - Managed-cluster operator remediation requires `get`, `create`, and `patch` only for the klusterlet bootstrap secret workflow
     - Secrets not logged or exposed in output
     - Read-only validator role has no secret write access; managed-cluster validator checks use `get` only

5. **Cluster-Wide Impact**
   - **Risk**: Operations affecting entire cluster
   - **Mitigation**: 
     - Cluster-scoped permissions limited to specific resource types
     - On managed clusters, the `namespaces` read is a Role rule in `open-cluster-management-agent`: it reads that one Namespace and lists none. On OpenShift, project visibility follows `get` on `namespaces`, so both service accounts also see the `open-cluster-management-agent` project in their project list
     - No write access to critical cluster resources; nodes are read-only for health validation and CSRs are not granted
     - Validation-only mode for risk assessment
     - Comprehensive logging and audit trails

### Edge Cases

1. **Multi-Hub Environments**
   - Service account needs permissions on both primary and secondary hubs
   - Separate ServiceAccount per cluster recommended
   - Use different contexts/kubeconfig for each hub

2. **Namespace Customization**
   - Default namespaces may differ in some environments
   - RoleBindings must be adjusted if custom namespaces are used
   - Validate namespace existence before operations

3. **ACM Version Differences**
   - Different ACM versions may have different API versions
   - RBAC must grant permissions for all supported API versions
   - Version detection logic requires MultiClusterHub read access

4. **Observability Optional**
   - Observability components may not be installed
   - RBAC includes observability permissions for when it's present
   - Leave the Observability namespace absent on hubs without the feature. Both
     form factors treat an empty namespace created by hand as an Observability signal.

5. **OADP Installation Variations**
   - OADP namespace might be customized
   - DataProtectionApplication permissions must match installation

## Testing RBAC Permissions

### Validation Commands

```bash
# Test as service account
kubectl auth can-i get managedclusters --as=system:serviceaccount:acm-switchover:acm-switchover-operator

# Test all required permissions
kubectl auth can-i --list --as=system:serviceaccount:acm-switchover:acm-switchover-operator

# Verify ClusterRole exists
kubectl get clusterrole acm-switchover-operator -o yaml

# Verify RoleBindings
kubectl get rolebinding -n open-cluster-management-backup acm-switchover-operator
```

### Integration Testing

1. **Dry-Run Validation**: Execute tool with `--dry-run` using the service account
2. **Read-Only Test**: Use validator service account to ensure no write operations succeed
3. **Full Execution Test**: Complete switchover in test environment
4. **Negative Testing**: Verify operations fail gracefully when permissions are missing

## Compliance and Auditing

### Audit Logging
- All RBAC permission usage is logged via Kubernetes audit logs
- Tool maintains JSON state file with operation history
- Failed permission checks logged with context

### Compliance Standards
- **PCI-DSS**: Least privilege principle satisfied
- **SOC 2**: Access control and segregation of duties
- **NIST 800-53**: AC-6 (Least Privilege), AC-2 (Account Management)

### Regular Review
- Review RBAC permissions quarterly
- Audit service account usage monthly
- Update permissions when tool functionality changes
- Remove unused permissions proactively

## References

- [Kubernetes RBAC Documentation](https://kubernetes.io/docs/reference/access-authn-authz/rbac/)
- [ACM Security Documentation](https://access.redhat.com/documentation/en-us/red_hat_advanced_cluster_management_for_kubernetes/)
- [OpenShift RBAC Best Practices](https://docs.openshift.com/container-platform/latest/authentication/using-rbac.html)
- [NIST 800-53 Access Control](https://nvlpubs.nist.gov/nistpubs/SpecialPublications/NIST.SP.800-53r5.pdf)
