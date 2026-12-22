# Live RBAC Bootstrap Certification

## Overview

The live RBAC bootstrap certification validates applied RBAC permissions end-to-end using SubjectAccessReview against a live or disposable cluster. It confirms that bootstrapped service accounts have the required permissions for switchover, restore-only, decommission, and old-hub finalization flows.

## Opt-In Activation

The certification scenario is **opt-in** via environment variable:

```bash
export ACM_ENABLE_LIVE_RBAC_CERTIFICATION=1
```

Accepted values: `1`, `true`, `TRUE`, `yes`, `YES`

## Release Profile Configuration

Add the `rbac-bootstrap-live` scenario to your release profile:

```yaml
scenarios:
  - id: rbac-bootstrap-live
    required: true
    rbac_certification:
      primary:
        role: operator
        include_decommission: true
        include_old_hub_finalization: true
      secondary:
        role: operator
        include_decommission: false
        include_old_hub_finalization: false
```

Live certification is absent from normal release validation unless the profile declares it or the operator selects `--release-scenario rbac-bootstrap-live`. When explicitly selected, the scenario is treated as blocking: failed live RBAC assertions fail the release run.

## Prerequisites

1. **Bootstrapped RBAC**: The service accounts must already exist on both hubs:
   - `acm-switchover-operator` in the `acm-switchover` namespace

2. **Admin kubeconfig**: The release profile must reference kubeconfig files with sufficient privileges to create SubjectAccessReview resources and impersonate service accounts.

3. **Live cluster access**: The certification requires actual cluster connectivity (not mock/fake fixtures).

## What Gets Validated

### Primary Hub (Profile-Driven Scope)

The certification validates that the `acm-switchover-operator` service account has:

- **Permissions checked without a namespace** (the SubjectAccessReview is issued cluster-wide):
  - Read: namespaces, nodes, clusteroperators, clusterversions, managedclusters, clusterdeployments, multiclusterhubs, multiclusterobservabilities
  - Write: managedclusters (patch)
  - Delete: multiclusterobservabilities (for old-hub finalization, and also part of the decommission
    surface, so `include_old_hub_finalization: true` adds nothing once `include_decommission: true` is
    set — both flag combinations certify the same 67 permissions)
  - Delete: managedclusters, multiclusterhubs (for decommission)

  `multiclusterhubs` is a **namespace-scoped** resource that lives in `open-cluster-management`;
  the MultiClusterHub delete is a namespaced resource operation, not a cluster-scoped one. It is
  listed here because the grant mechanism, not the resource's API scope, is cluster-wide: the
  baseline ClusterRole (`get`, `list`) and the optional decommission-extension ClusterRole
  (`get`, `delete`) are attached with ClusterRoleBindings, which authorize those verbs in every namespace,
  so the certification issues the review without a namespace. `managedclusters`, by contrast, is a
  genuinely cluster-scoped resource.

- **Namespace-scoped permissions**:
  - `open-cluster-management-backup`: backupschedules, restores, backups, pods; no secrets or
    configmaps (#694)
  - `open-cluster-management`: pods; with `include_decommission: true` also clusterserviceversions
    (get, list), deployments (get) and replicasets (get)
  - `open-cluster-management-observability`: statefulsets, deployments, pods, routes, and secrets
    `get` for `thanos-object-storage` only; the SubjectAccessReview names that Secret, because the
    shipped rule carries `resourceNames` and an unnamed review would be denied
  - `multicluster-engine`: configmaps

  The four extra `open-cluster-management` reads are the operator-identity surface that guarded
  teardown exercises: it resolves the ClusterServiceVersion owning the ACM operator Deployment,
  re-reads that Deployment, and walks Pod → ReplicaSet → Deployment ownership while draining the
  namespace. They are certified only when `include_decommission: true`; a baseline run must not
  require them.

The shipped deployment binds the baseline operator ClusterRole and the optional decommission
extension to the SAME service account, so a standalone `--decommission` run normally carries
both. Dual-bound certification therefore sees ManagedCluster `get`/`list` from the baseline
operator surface and ManagedCluster `delete` from the decommission extension (the profile
expansion above); the extension is not a complete standalone inventory role — `list` stays on
baseline. Where an operator instead certifies an identity that carries the decommission
extension alone, the required SubjectAccessReview inventory for that identity additionally
includes the cluster-scoped `get` on both `managedclusters` and `multiclusterobservabilities`:
standalone guarded teardown issues a strict named GET before each UID-preconditioned delete and
again for the final absence proof. The profile-driven certification expansion above covers the
baseline operator role, where those reads are already part of the baseline cluster read surface;
the extension-only identity is the case this paragraph records. Nothing in this section asserts
that a live certification run has been performed. Neither this document nor the local unit tests
in `tests/release/checks/test_rbac_certification.py` are evidence of live certification: they only
pin the permission matrix the certification would submit. Certification evidence exists solely as
the SubjectAccessReview artifacts of an actual gated run against a cluster.

### Secondary Hub (Profile-Driven Scope)

The secondary hub uses the same profile-driven role and extension flags. Baseline certification should leave decommission and old-hub finalization flags disabled; enable them only when those RBAC extensions were intentionally bootstrapped.

### Least-Privilege Checks

In addition to required `allowed` checks, live certification verifies a small deny matrix for dangerous unrelated permissions such as ClusterRoleBinding writes and unrelated namespace secret listing. If those permissions are allowed, certification fails because the service account is over-permissioned.

### Import Secret Read Extension (Not in the Profile)

The opt-in import Secret read extension (`acm-switchover-import-secret-read`, cluster-wide `get`
on `secrets`; see [RBAC requirements](rbac-requirements.md#optional-import-secret-read-extension))
has no release-profile flag yet, so live certification neither requires nor certifies it. A hub
that carries it still passes the deny matrix above: the extension grants `get` only, and the
matrix checks `list` on Secrets in `kube-system`. Until the profile gains a flag, check the grant
on the hub that becomes active with
`python check_rbac.py --include-import-secret-read --role operator --context <secondary-hub>`;
switchover preflight also reviews it there for every mapped managed cluster. Nothing in this
section records a live run.

## Execution Flow

1. Check if `ACM_ENABLE_LIVE_RBAC_CERTIFICATION` is set
2. If not set, skip with status `not_applicable`
3. If set, for each hub:
   - Build permission matrix based on role and flags
   - For each permission:
     - Create a SubjectAccessReview manifest
     - Submit via `oc create -f` with impersonation
     - Parse the `status.allowed` field
     - Record assertion (passed/failed)
4. Run least-privilege deny checks for dangerous unrelated permissions
5. Write certification summary artifact
6. Aggregate results and return status

## Artifacts

The certification produces the following artifacts in the run directory:

```text
scenarios/rbac-bootstrap-live/
├── primary/
│   ├── rbac-certification-primary.json      # Primary hub summary
│   ├── sar-*-request.json                    # Individual SAR request manifests
│   └── sar-*-evidence.json                   # Sanitized SAR response/error evidence
└── secondary/
    ├── rbac-certification-secondary.json    # Secondary hub summary
    ├── sar-*-request.json
    └── sar-*-evidence.json
```

### Summary Artifact Schema

```json
{
  "schema_version": 1,
  "status": "passed",
  "hub": "primary",
  "role": "operator",
  "service_account": "system:serviceaccount:acm-switchover:acm-switchover-operator",
  "include_decommission": true,
  "include_old_hub_finalization": true,
  "include_forbidden_permissions": true,
  "total_permissions": 67,
  "denied_count": 0,
  "forbidden_allowed_count": 0,
  "error_count": 0,
  "failed_count": 0,
  "assertions": [
    {
      "capability": "rbac-certification",
      "name": "cluster.open-cluster-management.io/managedclusters:get@cluster",
      "status": "passed",
      "expected": "allowed",
      "actual": "allowed",
      "evidence_path": "/path/to/sar-cluster-cluster.open-cluster-management.io-managedclusters-get-abc123-evidence.json",
      "message": "Permission allowed for system:serviceaccount:acm-switchover:acm-switchover-operator"
    }
  ]
}
```

## Integration with Release Validation

The live RBAC certification is a **local scenario** (stream: `local`) that executes as part of the main release certification flow:

1. Static gates (formatting, linting)
2. Lab readiness check
3. Baseline check
4. **Stream scenarios** (preflight, switchover, restore-only, etc.)
5. **Live RBAC certification** ← Runs after mutating scenarios
6. Runtime parity
7. Final baseline check

This ensures that RBAC is validated after the actual RBAC bootstrap scenario (`rbac-bootstrap`) has deployed the manifests.

If `ACM_ENABLE_LIVE_RBAC_CERTIFICATION` is not set, the scenario reports `not_applicable`. If the scenario is explicitly selected and enabled, denied required permissions or allowed forbidden permissions are blocking failures.

## Comparison to Static RBAC Parity

| Aspect | Static RBAC Parity | Live RBAC Certification |
|--------|-------------------|------------------------|
| **Scope** | Manifest syntax and structure | Applied permissions |
| **Method** | YAML parsing and comparison | SubjectAccessReview API |
| **Clusters** | None required | Live/disposable cluster required |
| **Always runs** | Yes (part of static-gates) | No (opt-in via env var) |
| **CI-safe** | Yes | No (requires cluster access) |
| **Validation depth** | ClusterRole/Role YAML matches | Actual RBAC allows/denies |

Both are necessary for complete RBAC validation:
- **Static parity** ensures Python and Ansible manifest sets match
- **Live certification** proves the manifests grant the required permissions when applied

## Example Usage

### Local Development

```bash
# Bootstrap RBAC first (using Ansible collection). The shipped inventory loads
# examples/group_vars/all.yml, whose acm_switchover_execution sets mode: execute; a supplied
# acm_switchover_rbac_bootstrap must carry every documented key.
ansible-playbook ansible_collections/tomazb/acm_switchover/playbooks/rbac_bootstrap.yml \
  -i ansible_collections/tomazb/acm_switchover/examples/inventory.yml \
  -e '{"acm_switchover_hubs":{"primary":{"kubeconfig":"/path/to/primary","context":"primary-ctx"}}}' \
  -e '{"acm_switchover_rbac_bootstrap":{"role":"operator","include_decommission":true,"include_import_secret_read":false,"generate_kubeconfigs":false,"validate_permissions":false,"token_duration":"24h","output_dir":"./kubeconfigs"}}'

# Enable live certification
export ACM_ENABLE_LIVE_RBAC_CERTIFICATION=1

# Run release validation with rbac-bootstrap-live scenario
pytest tests/release/test_release_certification.py \
  --release-profile /path/to/release-profile.yaml \
  --release-scenario rbac-bootstrap-live
```

### CI/CD Pipeline (Gated)

```yaml
# In GitHub Actions or similar
- name: Live RBAC Certification
  if: env.RUN_LIVE_RBAC_CERT == 'true'
  env:
    ACM_ENABLE_LIVE_RBAC_CERTIFICATION: 1
  run: |
    pytest tests/release/test_release_certification.py \
      --release-profile profiles/disposable-cluster.yaml \
      --release-scenario rbac-bootstrap-live
```

## Troubleshooting

### Certification skipped (status: not_applicable)

**Cause**: `ACM_ENABLE_LIVE_RBAC_CERTIFICATION` is not set

**Solution**: Export the environment variable with a truthy value before running tests

### Permission denied assertions

**Cause**: Service account does not exist or lacks the expected permissions

**Solution**:
1. Verify the service account exists: `oc get sa -n acm-switchover`
2. Check ClusterRoleBindings: `oc get clusterrolebinding acm-switchover-operator`
3. Inspect SAR evidence files in `scenarios/rbac-bootstrap-live/*/sar-*-evidence.json`
4. Compare manifests in `deploy/rbac/` against applied resources

### Forbidden permission assertions fail

**Cause**: The service account has broader permissions than the release role requires.

**Solution**:
1. Inspect the failed assertion name and evidence file.
2. Check whether an unintended ClusterRoleBinding or wildcard role grants the permission.
3. Remove the broad binding or document and approve the exception before using the run as certification evidence.

### SubjectAccessReview API errors

**Cause**: Kubeconfig lacks privileges to create SubjectAccessReview or impersonate

**Solution**: Ensure the kubeconfig in the release profile has cluster-admin or equivalent permissions

## See Also

- [RBAC Requirements](../deployment/rbac-requirements.md)
- [RBAC Deployment](../deployment/rbac-deployment.md)
- [RBAC Implementation](../development/rbac-implementation.md)
- [Release Validation Guide](../development/release-validation-framework.md)
- [Parity Matrix](../ansible-collection/parity-matrix.md)
