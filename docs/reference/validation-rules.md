# Input Validation Rules and Patterns

This document describes the comprehensive input validation implemented in the ACM switchover automation tool to improve security, reliability, and user experience.

## Table of Contents

- [Overview](#overview)
- [Validation Categories](#validation-categories)
- [Kubernetes Resource Name Validation](#kubernetes-resource-name-validation)
- [Kubernetes Namespace Validation](#kubernetes-namespace-validation)
- [Kubernetes Label Validation](#kubernetes-label-validation)
- [Context Name Validation](#context-name-validation)
- [CLI Argument Validation](#cli-argument-validation)
- [Filesystem Path Validation](#filesystem-path-validation)
- [String Validation](#string-validation)
- [ACM Minor Controller Contract](#8-acm-minor-controller-contract)
- [Observability Object-Storage Secret](#9-observability-object-storage-secret)
- [Managed-Cluster (Spoke) RBAC Preflight](#10-managed-cluster-spoke-rbac-preflight)
- [Activation Backup eligibility](#11-activation-backup-eligibility)
- [Import Secret Read Preflight](#12-import-secret-read-preflight)
- [Error Handling](#error-handling)
- [Security Considerations](#security-considerations)
- [Testing Strategy](#testing-strategy)
- [Usage Examples](#usage-examples)

## Overview

The ACM switchover automation tool implements comprehensive input validation to:

1. **Improve Security**: Prevent path traversal, command injection, and other security vulnerabilities
2. **Enhance Reliability**: Ensure all inputs conform to expected formats before processing
3. **Provide Better User Experience**: Give clear, actionable error messages when validation fails
4. **Maintain Kubernetes Compliance**: Follow Kubernetes naming conventions and best practices

## Validation Categories

### 1. Kubernetes Resource Name Validation

**Pattern**: DNS-1123 subdomain format
**Regex**: `^[a-z]([-a-z0-9]*[a-z0-9])?$|^[a-z]([-a-z0-9]*[a-z0-9])?(\.[a-z]([-a-z0-9]*[a-z0-9])?)*$`
**Max Length**: 253 characters

**Rules**:
- Must contain only lowercase alphanumeric characters (`a-z`, `0-9`)
- May contain hyphens (`-`) and dots (`.`)
- Must start with a lowercase letter (not a digit)
- Must end with an alphanumeric character
- Dots cannot be consecutive or at start/end

**Valid Examples**:
- `my-pod`
- `my-pod-123`
- `my.pod.name`
- `my-pod-name`

**Invalid Examples**:
- `My-Pod` (uppercase)
- `my pod` (spaces)
- `my@pod` (invalid characters)
- `123pod` (starts with number)
- `my-pod-` (ends with hyphen)

### 2. Kubernetes Namespace Validation

**Pattern**: DNS-1123 label format
**Regex**: `^[a-z0-9]([-a-z0-9]*[a-z0-9])?$`
**Max Length**: 63 characters

**Rules**:
- Must contain only lowercase alphanumeric characters (`a-z`, `0-9`)
- May contain hyphens (`-`)
- Must start and end with a lowercase alphanumeric character (digits permitted)
- Cannot contain dots (`.`) - this is for labels only

**Valid Examples**:
- `default`
- `kube-system`
- `my-namespace`
- `my-namespace-123`
- `123namespace`
- `9-team`

**Invalid Examples**:
- `My-Namespace` (uppercase)
- `my namespace` (spaces)
- `my@namespace` (invalid characters)
- `my-namespace-` (ends with hyphen)
- `-my-namespace` (starts with hyphen)
- `bad.ns` (contains dot)

### 3. Kubernetes Label Validation

#### Label Keys

**Pattern**: Label key format
**Regex**: `^[a-zA-Z0-9]([a-zA-Z0-9-_.]*[a-zA-Z0-9])?$|^[a-zA-Z0-9]([a-zA-Z0-9-_.]*[a-zA-Z0-9])?/[a-zA-Z0-9]([a-zA-Z0-9-_.]*[a-zA-Z0-9])?$`
**Max Length**: 63 characters

**Rules**:
- May contain alphanumeric characters (`a-z`, `A-Z`, `0-9`)
- May contain hyphens (`-`), underscores (`_`), and dots (`.`)
- Optional prefix and name separated by slash (`/`)
- Must start and end with alphanumeric character

**Valid Examples**:
- `app`
- `app.kubernetes.io/name`
- `my-label`
- `my-label-123`

#### Label Values

**Pattern**: Label value format
**Regex**: `^[a-zA-Z0-9]([a-zA-Z0-9-_.]*[a-zA-Z0-9])?$`
**Max Length**: 63 characters

**Rules**:
- Same as label keys but cannot contain slashes

### 4. Context Name Validation

**Pattern**: More permissive than Kubernetes names
**Regex**: `^[A-Za-z0-9][A-Za-z0-9_.:\-/]*[A-Za-z0-9]$|^[A-Za-z0-9]$`
**Max Length**: 128 characters

**Rules**:
- May contain alphanumeric characters (`a-z`, `A-Z`, `0-9`)
- May contain hyphens (`-`), underscores (`_`), dots (`.`), colons (`:`), and forward slashes (`/`)
- Must start and end with alphanumeric character
- Accommodates default `oc login` contexts like `admin/api-ci-aws` or `default/api.example.com:6443/admin`

**Valid Examples**:
- `primary-hub`
- `secondary_hub`
- `my-cluster-123`
- `prod.acm.example.com`
- `dev-hub-2024`
- `admin/api-ci-aws`
- `default/api.example.com:6443/admin`
- `system:admin/api-ocp-cluster:6443`

**Invalid Examples**:
- `my cluster` (spaces)
- `my@cluster` (invalid characters)
- `/admin` (starts with slash)
- `admin/` (ends with slash)
- `:6443` (starts with colon)

### 5. CLI Argument Validation

#### Method Validation

**Valid Values**: `["passive", "full"]`

#### Activation Method Validation

**Valid Values**: `["patch", "restore"]`

#### Old Hub Action Validation

**Valid Values**: `["secondary", "decommission", "none"]`

#### Log Format Validation

**Valid Values**: `["text", "json"]`

#### Report Directory Validation

`--report-dir` is optional. When set, it must pass filesystem path validation and point to a writable
directory location for schema-versioned report artifacts. Relative paths are accepted and resolved
from the current working directory. Absolute paths are accepted only under the safe path roots listed
in [Filesystem Path Validation](#6-filesystem-path-validation).

Report artifacts use schema version `1.0` and preserve the shared status/report contract with
collection JSON artifacts. Report types are not field-for-field identical across the Python CLI
and collection because each runtime includes context fields for its own execution model. The CLI
validates the path before writing `preflight-report.json`, `switchover-report.json`,
`restore-only-report.json`, or `decommission-report.json`.

#### Cross-Argument Rules

- `--activation-method=restore` is only valid with `--method passive`
- `--secondary-context` is required for switchover operations (unless `--decommission` or `--setup`)
- `--method` and `--old-hub-action` are required unless `--decommission`, `--setup`, `--restore-only` or `--argocd-resume-only` is set
- `--non-interactive` is only valid with `--decommission`
- `--disable-observability-on-secondary` is deprecated/redundant, but if supplied it still requires `--old-hub-action secondary` and is not valid with `--decommission`
- `--acknowledge-observability-not-migrated` requires `--old-hub-action decommission` (the destination-observability gate runs only where an integrated switchover tears the old hub down)
- `--acknowledge-observability-not-migrated` cannot be used with `--decommission` (standalone decommission has no destination hub to acknowledge)
- `--acknowledge-observability-not-migrated` cannot be used with `--validate-only` (validation performs no teardown to acknowledge)
- `--acknowledge-observability-not-migrated` cannot be used with `--restore-only` (there is no old hub to tear down)
- `--acknowledge-observability-not-migrated` cannot be used with `--setup` (setup bootstraps prerequisites and tears nothing down)
- `--acknowledge-observability-not-migrated` cannot be used with `--argocd-resume-only` (resuming Argo CD tears nothing down)
- `--argocd-resume-only` requires `--secondary-context` (used to resolve the state file for restoring Argo CD auto-sync)
- `--argocd-resume-only` cannot be used with `--validate-only` (resume performs changes)
- `--argocd-resume-only` cannot be used with `--decommission`
- `--argocd-resume-only` cannot be used with `--setup`
- `--argocd-resume-only` cannot be used with `--reset-state` (resume needs the saved Argo CD pause register)
- `--argocd-manage` has no effect with `--validate-only`; a warning is emitted and validation continues
- `--argocd-manage` cannot be used with `--argocd-resume-only`
- `--argocd-resume-on-failure` requires `--argocd-manage`
- `--argocd-resume-on-failure` cannot be used with `--argocd-resume-only`
- `--argocd-resume-on-failure` cannot be used with `--validate-only`
- `--include-decommission` is only valid with `--setup` when `--role` is `operator` or `both`
- `--restore-only` requires `--secondary-context` (the restore target hub)
- `--restore-only` cannot be used with `--primary-context` (no primary hub needed)
- `--restore-only` requires `--method full` (passive sync needs a live primary); method defaults to `full` if unset
- `--restore-only` cannot be used with `--old-hub-action` (no old hub to manage)
- `--restore-only` cannot be used with `--decommission`
- In `check_rbac.py`, `--include-decommission` is only valid with `--role operator`; combining it with `--role validator` is rejected with an explicit error (decommission permissions are operator-only)
- In `check_rbac.py`, `--include-import-secret-read` is only valid with `--role operator`, and not with `--managed-cluster` (it is a hub grant); either combination is rejected with an explicit error. In dual-hub mode it is checked on the secondary hub only
- In `setup-rbac.sh`, `--include-import-secret-read` is only valid with `--role operator` or `--role both`
- In `check_rbac.py`, `--managed-cluster` cannot be combined with both `--primary-context` and `--secondary-context`; the combination is rejected with an explicit error, because it would check the two hubs and skip the managed cluster. Use `--context <managed-cluster-context>`
- With `--validate-only`, `--argocd-manage` has no effect (management is not performed during validation); a warning is emitted if both are set
- Preflight automatically checks whether the Argo CD Application API is served. `--skip-gitops-check` disables GitOps detection, including Argo CD discovery.
- `--report-dir`, when set, must be a safe filesystem path for schema-versioned JSON report artifacts
- When `--report-dir` is set for a report-writing operation (all modes except `--setup`), the selected report artifact path must not resolve to or alias `--state-file`

### 6. Filesystem Path Validation

**Security Rules**:
- **Path Traversal Prevention**: Blocks `..` as a path component (prevents `../malicious`)
- **Command Injection Prevention**: Blocks `~`, `$`, `{`, `}`, `|`, `&`, `;`, `<`, `>`, backtick characters
- **Absolute Path Allowance**: Permits absolute paths under:
  - `/tmp/` - Temporary files directory
  - `/var/` - Variable data directory
  - Current working directory (workspace root)
  - User home directory (`$HOME`)
- **Empty Path Prevention**: Rejects empty or whitespace-only paths

**Valid Examples**:
- `state-file.json`
- `.state/switchover-state.json`
- `relative/path/to/file`
- `/tmp/valid-file`
- `/tmp/acm-switchover/report.json`
- `/var/log/app.log`
- `/home/user/workspace/config.json` (under home)
- `/path/to/workspace/data.json` (under cwd)
- `my_file_123.txt`

**Invalid Examples**:
- `../malicious` (path traversal)
- `~/home/user` (tilde expansion blocked)
- `$HOME/file` (environment variable)
- `file|command` (pipe)
- `/etc/passwd` (absolute path outside allowed directories)

**Note**: Relative paths are always permitted and are resolved relative to the current working directory.
For absolute paths that do not exist yet, validation resolves the nearest existing ancestor and
allows new child paths only when that resolved ancestor is under an allowed safe root. Tilde
expansion is intentionally not performed; pass a shell-expanded absolute path instead.

### 7. String Validation

**Rules**:
- Rejects empty strings
- Rejects whitespace-only strings
- Provides clear error messages indicating which field failed validation

### 8. ACM Minor Controller Contract

This is a live preflight check, not an input check. It is listed here because it decides
which ACM releases the tool accepts at all.

**Source of truth**: the `ACM_MINOR_CONTRACTS` table in
[`lib/migration_evidence.py`](../../lib/migration_evidence.py) and its collection mirror in
`ansible_collections/tomazb/acm_switchover/plugins/module_utils/migration_evidence.py`. A minor is
accepted only when it is a key of that table. At this release the keys are `2.14`, `2.15`, `2.16`,
`2.17` and `5.0`; the table, not this list, is authoritative. ACM 2.11, 2.12 and 2.13 are no longer
supported. The evidence tier and the 2.14.2 floor are in
[ACM, MCE and OpenShift](../../ansible_collections/tomazb/acm_switchover/docs/compatibility.md#acm-mce-and-openshift).

**Rules**:
- The decision reads the hub's `MultiClusterHub` inventory in `open-cluster-management`. It must be
  a complete LIST with exactly one `MultiClusterHub`, as ACTIVATION requires; the `major.minor` of
  its `status.currentVersion` is then mapped to the pinned controller contract. Refusal codes:
  - `multiclusterhub_unreadable`: the inventory could not be read completely;
  - `multiclusterhub_not_unique`: none, or more than one, `MultiClusterHub`;
  - `unknown_acm_minor`: the minor is not in the table (for example ACM `2.11.x`, `2.12.x`, `2.13.x`,
    `5.1.x` or any newer release) or the version does not parse.
- **Preflight** decides it on every hub it validates (both hubs for a switchover, the secondary only
  for restore-only) as a **critical** check. On a fresh run the refusal stops the run at preflight,
  before PRIMARY_PREP pauses the BackupSchedule or changes anything else. `--validate-only` and the
  collection's validate mode report the same failure. Python reports it as
  `ACM controller contract (primary|secondary)`; the collection as
  `preflight-acm-controller-contract-primary|secondary` with `details.code`.
- **PRIMARY_PREP** decides it again for both hubs from fresh reads at every entry, before its Argo
  CD pause and BackupSchedule change, because a resumed run does not repeat a completed preflight,
  a hub can be upgraded after preflight, and the collection role can be entered directly. The
  collection's restore-only playbook decides the secondary again before its Argo CD pause; the
  Python CLI reruns preflight at every restore-only resume before that pause. **ACTIVATION** then
  decides the destination again before its first write (the temporary `autoImportStrategy` change
  and the Restore mutation), because a run resumed at `SECONDARY_VERIFY` or `ACTIVATION`, including
  a failure recovery, skips both earlier phases; the collection's activation resolves the live minor
  in its discovery before the same writes. A refusal at any of these entries stops the run before
  that phase's own writes, but does not undo steps an earlier attempt already completed; use the
  rollback procedure for those.
- Not gated: when a failure rescue resumed Argo CD Applications, a retry re-pauses them before any
  phase work (Python `repause_argocd_after_rescue`, collection `argocd_manage` `repause_recovery`).
  That re-pause restores a pause the earlier attempt had made, and it runs before these gates.
- `scripts/preflight-check.sh` reports the same condition as a warning only, and only from the
  first MultiClusterHub's `status.currentVersion`: unlike preflight, it does not refuse an
  inventory with none or several MultiClusterHubs. It reads the accepted minors from
  `ACM_CONTRACT_MINORS` in `scripts/constants.sh`, which a parity test holds equal to the table.

### 9. Observability Object-Storage Secret

This is a live preflight check, not an input check.

**Rules**:
- It runs when the secondary hub has the `open-cluster-management-observability` namespace, for a
  switchover and for restore-only. Without that namespace nothing is read and no result is recorded.
- It is one named read of the Secret `thanos-object-storage` in that namespace on the secondary
  hub. Only existence is used; the collection read returns no Secret content.
- It is **critical**. Present passes (`thanos-object-storage present on secondary hub`). Absent
  fails (`thanos-object-storage missing on secondary hub`). A read that proves neither fails
  (`thanos-object-storage could not be read on secondary hub`); it is never taken as present or
  as absent.
- `--skip-observability-checks` and `acm_switchover_features.skip_observability_checks` do not
  bypass it.
- It runs whenever preflight runs. A run that resumes past a completed preflight does not repeat
  it, in either form factor, as for every other preflight check.
- Python reports it as `Observability object storage secret`; the collection as
  `preflight-observability-object-storage-secret` with `details.read_status`.
- The run identity needs `get` on Secrets in that namespace on the secondary hub. The operator and
  validator roles grant it.
- `scripts/preflight-check.sh` differs today: it checks the Secret only when the primary hub also
  has the observability namespace
  ([#571](https://github.com/tomazb/rh-acm-switchover/issues/571)).

### 10. Managed-Cluster (Spoke) RBAC Preflight

Both form factors read the `open-cluster-management-agent` Namespace on each selected
spoke, then check the operator's permissions with six SelfSubjectAccessReviews. The
reviews cover `namespaces` get, `secrets` get/create/patch and `deployments` get/patch.
The checks run during execution and preview. `--skip-rbac-validation` in Python and
`acm_switchover_features.skip_rbac_validation` in the Collection bypass RBAC checks.

Python selects non-local ManagedClusters from one strict primary inventory read. It
records a separate critical `Kubeconfig load` result for the validated merge. If the
inventory or load fails, the spoke check does not run. Otherwise Python matches
contexts by API URL using the same resolver as post-activation. The Collection checks
only mapped entries with a `kubeconfig`, including in restore-only.

| Outcome | Python result | Collection result |
| --- | --- | --- |
| All reviews allow | Passing `RBAC Permissions (managed clusters)` | Passing `preflight-rbac-managed-clusters` |
| No matching context / no mapped kubeconfig | Names the cluster under `Skipped (no kubeconfig context)` | Omits the cluster |
| Restore-only | Passing `no_inventory` | Checks mapped clusters |
| Namespace GET returns 404 or 403 | Critical `agent_namespace_missing` or `agent_namespace_forbidden` | Critical `agent_namespace_missing` or `agent_namespace_forbidden`, respectively |
| Namespace discovery does not serve the kind | Direct Namespace GET with no discovery step | Critical `agent_namespace_api_unavailable` |
| Review denies or returns no usable result | Critical `permission_denied` or `review_failed` | Critical, counted as denied |
| Unusable kubeconfig or unreachable spoke | Critical, with a fixed reason for each failed cluster | Critical `preflight-runtime-error` when the probe cannot run |
| Batch deadline or credential cleanup failure | Critical `worker_timeout` or `credential_cleanup_failed` | Sequential checks |

Python also fails on a missing or malformed spoke API URL, an ambiguous or near-matching
context, a refused credential or TLS setting, an unproven client endpoint, or an HTTP
failure on the probe or a review. The report names each failed cluster and its reason.
The batch deadline classifies unfinished workers. Python waits for them to exit before
removing its private credential directory and reporting the result.

For the permissions and the upgrade procedure, see
[Managed-Cluster (Spoke) RBAC](../deployment/rbac-requirements.md#managed-cluster-spoke-rbac).

### 11. Activation Backup eligibility

Preflight uses a strict list of the synced Velero Backups on the secondary hub to predict
which Backups activation would freeze. When preflight waits for in-progress primary Backups, both
form factors take that list after the wait, so a generation that syncs during the wait is judged.
Both form factors use the destination ACM minor's controller contract and the same selection
and eligibility rules that activation uses for passive patch, passive restore, and full restore
(including restore-only). Preflight applies the check in validate and dry-run modes.

The controller's direct `latest` prediction uses `status.startTimestamp`. If two candidates of
the same type tie for newest, preflight and activation refuse the prediction. Selected Backups
must have phase `Completed`, zero errors, and a valid `status.completionTimestamp`. Full restore
also requires its three concrete Backup names to come from the same schedule run. Preflight
reports ineligible selections by type, name, and reason before primary preparation.

The critical result is `Activation backup eligibility` in Python and
`preflight-activation-backup-eligibility` in the collection. The existing latest-Backup status
check still covers the primary hub during switchover and the secondary hub during restore-only.
An older failed generation does not block when the relevant predictions select a clean set.
Activation reads the inventory again when it freezes a new journal. If it refuses the Backup
set, unpause the BackupSchedule if paused and wait for a clean set to sync to the destination
hub, or roll back.

### 12. Import Secret Read Preflight

Klusterlet verification after activation reads Secret `<cluster>-import` in namespace
`<cluster>` on the new hub. The baseline operator role does not grant that read; the opt-in
import Secret read extension does (#628). When managed clusters are mapped, preflight
reviews `get` on `secrets` in each mapped cluster's namespace on the secondary hub, with one
SelfSubjectAccessReview per cluster. The review answers before that namespace exists. The
mapped clusters are the ones the spoke RBAC check above selects: in Python, the non-local
ManagedClusters whose API URL selects a kubeconfig context; in the Collection, the
`acm_switchover_managed_clusters` entries with a `kubeconfig`.

| Outcome | Python result | Collection result |
| --- | --- | --- |
| No mapped cluster | No result, no review | No result, no review |
| Every review allows | Passing `RBAC Permissions (import Secret read)` | Passing `preflight-rbac-import-secret-read` |
| A review denies | Critical; names the namespaces, ClusterRole `acm-switchover-import-secret-read` and how to apply it | Critical; the same message, the denied namespaces in `details.denied_permissions`, and the apply steps in `recommended_action` |
| A review cannot complete | Critical, with the review error | Critical, counted as denied |
| Restore-only, skipped RBAC, failed inventory or kubeconfig load | Not run, as for the spoke RBAC check | Restore-only checks mapped clusters; `skip_rbac_validation` skips it |

In post-activation, a 403 on the read fails klusterlet verification for that cluster and
names `Secret <cluster>/<cluster>-import`, the 403 and the extension, in both form factors.
Other failures of that read keep their existing report.

## Error Handling

### Exception Hierarchy

```
ConfigurationError (base)
├── ValidationError (general validation failures)
└── SecurityValidationError (security-related failures)
```

### Error Message Format

All validation errors follow a consistent format:

1. **General Validation Errors**: Clear description of what's wrong and how to fix it
   - Example: `"Invalid context name 'my context'. Must consist of alphanumeric characters, '-', '_', or '.', and must start and end with an alphanumeric character"`

2. **Security Validation Errors**: Prefixed with "SECURITY:" and provide detailed explanation
   - Example: `"SECURITY: Invalid characters in test path '../malicious'. Path contains unsafe characters that could be used for path traversal or command injection. Only alphanumeric characters, hyphens, underscores, dots, and forward slashes are allowed."`

## Security Considerations

### Path Traversal Protection

- Blocks common path traversal patterns (`../`, `~/`, etc.)
- Prevents access to sensitive system directories
- Restricts absolute paths to safe directories only

### Command Injection Protection

- Blocks shell metacharacters (`|`, `&`, `;`, etc.)
- Prevents environment variable expansion (`$`, `{}`)
- Sanitizes all filesystem operations

### Kubernetes API Safety

- Validates all resource names before API calls
- Prevents invalid names from reaching Kubernetes API
- Provides early failure with clear error messages

## Testing Strategy

### Test Coverage

The validation module includes comprehensive test coverage:

1. **Positive Testing**: Valid inputs that should pass validation
2. **Negative Testing**: Invalid inputs that should fail validation
3. **Edge Case Testing**: Boundary conditions (max lengths, empty strings, etc.)
4. **Security Testing**: Path traversal attempts, command injection patterns
5. **Integration Testing**: End-to-end validation in real usage scenarios

### Test Categories

- **CLI Argument Validation Tests**: Context names, methods, actions, formats
- **Kubernetes Resource Validation Tests**: Names, namespaces, labels
- **Filesystem Validation Tests**: Path security, traversal prevention
- **String Validation Tests**: Empty/whitespace detection
- **Error Handling Tests**: Exception types, message formats
- **Integration Tests**: Full CLI argument validation workflows

## Usage Examples

### Basic Validation

```python
from lib.validation import InputValidator, ValidationError

try:
    # Validate a Kubernetes resource name
    InputValidator.validate_kubernetes_name("my-pod")

    # Validate a context name
    InputValidator.validate_context_name("primary-hub")

    # Validate a filesystem path
    InputValidator.validate_safe_filesystem_path("config.yaml", "config-file")

except ValidationError as e:
    print(f"Validation failed: {e}")
    # Handle validation error appropriately
except SecurityValidationError as e:
    print(f"Security validation failed: {e}")
    # Handle security error - may require logging and termination
```

### CLI Argument Validation

```python
from lib.validation import InputValidator

# Parse CLI arguments (using argparse)
args = parser.parse_args()

# Validate all arguments comprehensively
try:
    InputValidator.validate_all_cli_args(args)
except ValidationError as e:
    print(f"Error: {e}")
    sys.exit(1)
```

### Cross-Argument Rules

- Distinct normal hubs: a normal two-hub invocation rejects identical primary
  and secondary context names. Before mutation it must prove they are not the
  same physical Kubernetes cluster by reading fresh live `kube-system`
  Namespace UIDs for both roles. It fails closed if they are equal, missing,
  malformed, or unreadable. This is additive to per-role resume identity
  binding; force and checkpoint reset controls do not bypass it.
- Secondary context requirement: `--secondary-context` is required for switchover operations unless `--decommission` or `--setup` is set.
- Non-interactive constraint: `--non-interactive` can only be used together with `--decommission`.
- Managed cluster threshold: `--min-managed-clusters` must be a non-negative integer. Omitted values derive the expected names and count from preflight; restore-only defaults to at least one restored non-local ManagedCluster because no primary inventory exists. An explicit value is an additional count floor and never clears the derived names; explicit `0` permits an empty destination only when no name is expected.
- Expected-name waiver: `--managed-cluster-expectation-waiver-*` options require `--skip-managed-cluster-expectations`, which in turn requires a scope (`activation`, `post_activation`, or `both`) and a non-empty actor and reason; a supplied request ID cannot be empty (`malformed_waiver`). The waiver is rejected with `--validate-only`, `--decommission`, `--setup`, and `--argocd-resume-only` (`waiver_not_applicable`), with `--restore-only` in every scope because restore-only records no expected name, and at preflight or a resumed phase entry when no expected name is recorded to waive (`waiver_expected_names_empty`).
- Cleanup repair: `--cleanup-repair-*` options require `--repair-migration-cleanup`, which requires a non-empty actor and reason, at least one non-empty `--cleanup-repair-evidence`, and UUID run and operation IDs (`malformed_repair`). It is rejected with `--validate-only`, `--decommission`, `--setup`, and `--argocd-resume-only` (`repair_not_applicable`). Input validation does not check the IDs against the journal; finalization accepts the repair only in `recovery_required`, for the journal's exact IDs, and only after a fresh read proves the journaled Restore absent.
- The collection applies the same waiver and repair rules to `acm_switchover_operation.skip_managed_cluster_expectations`, `managed_cluster_expectation_waiver`, and `migration_cleanup_repair` (shared fixture `tests/fixtures/validation_parity_cases.yml`), refusing them in `validate` mode and for the standalone decommission playbook.
- Argo CD flags: `--argocd-resume-only` requires `--secondary-context` and cannot be combined with `--validate-only`, `--decommission`, or `--setup`. `--argocd-manage` is allowed with `--validate-only` but has no effect and emits a warning.
- Setup RBAC extension: `--include-decommission` is only valid during `--setup`, and only with `--role operator` or `--role both`.
- Observability bypass on a resume: a resume past preflight without `--skip-observability-checks`, of a run that started with it while Observability was detected on either hub, is refused before the first phase runs (preflight did not validate the Observability permissions for that run). The collection refuses the same resume without `acm_switchover_features.skip_observability_checks`, except in `validate` mode. Adding the flag on a resume is allowed and honoured from the resumed phase on; see [Usage](../operations/usage.md#scenario-2-force-skip-observability-checks).
- Scope exclusion: restore-only needs only the secondary hub and standalone
  decommission remains outside the normal two-hub distinctness predicate.

### Utilities

- Context sanitization: `InputValidator.sanitize_context_identifier(value)` returns a filesystem-friendly identifier derived from a context string.

### Integration with Existing Code

The validation is integrated throughout the codebase:

1. **Main Entry Point** (`acm_switchover.py`):
   - Validates all CLI arguments before processing
   - Provides early failure with clear error messages

2. **Kubernetes Client** (`lib/kube_client.py`):
   - Validates all resource names and namespaces before API calls
   - Prevents invalid inputs from reaching Kubernetes API

3. **Preflight Validators** (`modules/preflight/`):
   - Validates context names and namespaces during preflight checks
   - Ensures all validation happens before critical operations

## Best Practices

### When to Validate

1. **Early Validation**: Validate inputs as early as possible
2. **Fail Fast**: Provide immediate feedback when validation fails
3. **Comprehensive Coverage**: Validate all external inputs
4. **Clear Messages**: Provide actionable error messages

### Validation Placement

1. **CLI Arguments**: Validate immediately after parsing
2. **API Parameters**: Validate before making API calls
3. **Filesystem Operations**: Validate paths before file operations
4. **Configuration Values**: Validate configuration file contents

### Error Handling

1. **Catch Specific Exceptions**: Handle `ValidationError` and `SecurityValidationError` separately
2. **Log Security Issues**: Security validation failures should be logged for audit
3. **User-Friendly Messages**: Provide clear guidance on how to fix validation errors
4. **Graceful Degradation**: Fail gracefully with appropriate exit codes

## Performance Considerations

- **Pattern Compilation**: Regex patterns are compiled once at module load
- **Early Validation**: Prevents expensive operations on invalid inputs
- **Minimal Overhead**: Validation adds negligible overhead to normal operations
- **Caching**: Consider caching validation results for repeated operations

## Future Enhancements

1. **Custom Validation Rules**: Allow configuration of validation patterns
2. **Internationalization**: Support for localized error messages
3. **Performance Optimization**: Benchmark and optimize validation performance
4. **Additional Security Checks**: Expand security validation coverage
5. **Validation Reporting**: Generate reports on validation failures and trends

## References

- [Kubernetes Naming Conventions](https://kubernetes.io/docs/concepts/overview/working-with-objects/names/)
- [OWASP Path Traversal Prevention](https://cheatsheetseries.owasp.org/cheatsheets/Path_Traversal_Prevention_Cheat_Sheet.html)
- [Python Input Validation Best Practices](https://docs.python.org/3/howto/doanddont.html#input-validation)
