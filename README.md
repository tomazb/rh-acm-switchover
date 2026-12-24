# ACM Hub Switchover Automation

**Version 1.7.10** (2026-05-12)

Automated, idempotent tool for switching over Red Hat Advanced Cluster Management (ACM) from a primary hub to a secondary hub cluster. Available in two form factors:

- **Python CLI** (`acm_switchover.py`) — standalone script with full phase orchestration, state persistence, and rich CLI surface.
- **Ansible Collection** (`tomazb.acm_switchover`) — production-ready collection for `ansible-core` CLI and Ansible Automation Platform (AAP), with roles and playbooks covering the full switchover workflow (see [`ansible_collections/tomazb/acm_switchover/`](ansible_collections/tomazb/acm_switchover/)).

## Features

- ✅ **Idempotent execution** - Resume from last successful step
- ✅ **Comprehensive validation** - Pre-flight and post-flight checks for safety
- ✅ **RBAC enforcement** - Least privilege access control with validation
- ✅ **ArgoCD support (production-ready)** - Pause/resume ACM-touching Applications with automatic API discovery
- ✅ **Data protection** - Verifies `preserveOnDelete` on ClusterDeployments
- ✅ **Auto-detection** - Automatically detects ACM Observability and version
- ✅ **Dry-run mode** - Preview actions without making changes
- ✅ **Validate-only mode** - Run all validations without execution
- ✅ **State tracking** - JSON state file for resume capability
- ✅ **Two methods supported** - Continuous passive restore (Method 1) or one-time full restore (Method 2)
- ✅ **Restore-only mode** - Restore managed clusters from S3 backups onto a new hub when the old hub is gone
- ✅ **Multi-deployment support** - RBAC via direct manifests, Helm, ACM Policies, or Ansible bootstrap

## Production Resilience Hardening In 1.7.10

- Kubernetes API calls, polling waits, and Python/collection klusterlet worker batches are bounded so stalled APIs fail with actionable results instead of hanging indefinitely.
- Observability checks are blocking by default unless explicitly skipped with `--skip-observability-checks` or `acm_switchover_features.skip_observability_checks`.
- Argo CD managed pause fails closed for ApplicationSet-managed child Applications, child Applications whose parent Application can restore auto-sync, unknown Application impact, and failed post-patch pause verification.
- Post-activation enforces preflight-derived ManagedCluster expectations when `--min-managed-clusters` is omitted and fails if klusterlet probing/remediation does not converge. After remediation, the post-remediation klusterlet probe waits up to 300 seconds (polling every 10 seconds) for the klusterlet-updated hub kubeconfig secret to converge before failing persistent wrong-hub results. Python also requires a fresh complete ManagedCluster inventory matching the selected names, UIDs and normalized API URLs before dispatching any klusterlet remediation worker; drift refuses the whole batch. See [endpoint identity](docs/operations/usage.md).
- Release parity guardrails cover switchover, restore-only, decommission, RBAC/bootstrap, checkpoint, and report artifacts across the Python CLI and Ansible collection where practical.

---

## Current normal two-hub safety

A normal two-hub switchover rejects identical context names and fails closed
when the hubs resolve to the same physical Kubernetes cluster. Before any
mutation-capable phase, each form factor reads the live `kube-system` Namespace
UID for both hubs and requires distinct non-empty values. Restore-only remains
secondary-only, and standalone decommission remains outside this two-hub guard.

---

## ✅ ArgoCD Support Is Production-Ready

ArgoCD integration is fully available and stable in the switchover workflow.

- Automatic read-only Argo CD discovery checks whether the Application API is served.
  Discovery errors and invalid inventories produce advisory warnings.
- Managed pause with `--argocd-manage` skips an unserved Application API and stops if the cluster-wide inventory cannot be verified.
- Resume-only mode is available through `--argocd-resume-only` (after updating Git for the new hub)
- Managed pause blocks unsafe cases instead of patching child Applications that a parent ApplicationSet or Application can revert, or Applications whose ACM impact cannot be determined from the resource list Argo CD last reported

For full ArgoCD behavior, constraints, and examples, see [Detailed Usage Guide](docs/operations/usage.md) and [Scripts README](scripts/README.md).

---

## 🔒 RBAC Security Model

The ACM Switchover tool uses a **least-privilege RBAC model** with two distinct roles:

| Role | Purpose | Access Level |
|------|---------|--------------|
| **Operator** | Execute switchovers | Full read/write to ACM resources |
| **Validator** | Pre-flight validation, dry-runs | Read-only access |

### Quick RBAC Setup

Use the collection bootstrap described in the deployment guide for hubs without
Observability. The raw manifests below include the Observability Roles and RoleBindings.

```bash
# Deploy RBAC to both hubs (requires cluster-admin)
kubectl --context primary-hub apply -f deploy/rbac/
kubectl --context secondary-hub apply -f deploy/rbac/

# Deploy managed cluster RBAC via ACM Policy (optional, for klusterlet operations)
kubectl --context primary-hub apply -f deploy/acm-policies/policy-managed-cluster-rbac.yaml

# Validate RBAC permissions
python check_rbac.py --context primary-hub --role operator
python check_rbac.py --context secondary-hub --role operator

# Validate managed cluster RBAC
python check_rbac.py --context prod1 --managed-cluster --role operator
```

📖 **Full Guide:** [RBAC Deployment Guide](docs/deployment/rbac-deployment.md) | [RBAC Requirements](docs/deployment/rbac-requirements.md)

---

## ✅ Pre-flight & Post-flight Validation

Standalone validation scripts ensure safe and successful switchovers:

### Pre-flight Checks (Before Switchover)

```bash
# Auto-discover ACM hubs from kubeconfig
./scripts/discover-hub.sh --auto

# Run comprehensive pre-flight validation
./scripts/preflight-check.sh --primary-context primary-hub --secondary-context secondary-hub
```

**Validates:** ACM versions match, each hub's ACM minor has a pinned controller contract (warning only in this script), backups complete, OADP healthy, passive sync ready, ClusterDeployments protected, ManagedClusters in backup

### Post-flight Checks (After Switchover)

```bash
# Verify switchover completed successfully
./scripts/postflight-check.sh --old-hub-context primary-hub --new-hub-context secondary-hub
```

**Verifies:** ManagedClusters connected, backups running on new hub, Observability healthy, old hub properly configured

📖 **Full Guide:** [Scripts README](scripts/README.md) | [Quick Reference](docs/operations/quickref.md)

---

## Documentation

- **[Quick Reference](docs/operations/quickref.md)** - Command cheat sheet and common tasks
- **[Detailed Usage Guide](docs/operations/usage.md)** - Complete examples and scenarios
- **[RBAC Requirements](docs/deployment/rbac-requirements.md)** - Complete RBAC permissions guide
- **[RBAC Deployment](docs/deployment/rbac-deployment.md)** - Step-by-step RBAC deployment instructions
- **[ACM Switchover Runbook](docs/ACM_SWITCHOVER_RUNBOOK.md)** - Detailed operational procedures
- **[Installation Guide](docs/getting-started/install.md)** - Detailed installation instructions
- **[Architecture](docs/development/architecture.md)** - Design and implementation details
- **[Code Walkthrough](docs/development/code-walkthrough.md)** - Deep explanation of Python, Ansible, and Bash implementation flows
- **[Testing Guide](docs/development/testing.md)** - How to run tests and CI/CD
- **[Contributing](CONTRIBUTING.md)** - Development guidelines

See [docs/README.md](docs/README.md) for complete documentation index.

## Prerequisites

- Python 3.11+
- `kubectl` or `oc` CLI configured for both primary and secondary hubs
- Both hubs on the identical Red Hat Advanced Cluster Management version, z-stream included, from ACM 2.14 (2.14.2 or later), 2.15, 2.16, 2.17 or 5.0. ACM 2.11, 2.12 and 2.13 are no longer supported and are refused at preflight. See [ACM, MCE and OpenShift](ansible_collections/tomazb/acm_switchover/docs/compatibility.md#acm-mce-and-openshift) for the evidence tier
- ACM Backup configured on both hubs
- OADP operator installed on both hubs
- Network access to both Kubernetes clusters
- **RBAC permissions**: Required permissions for switchover operations (see [RBAC Requirements](docs/deployment/rbac-requirements.md))

## Installation

### Option 1: From Source

```bash
# Clone the repository
git clone https://github.com/tomazb/rh-acm-switchover.git
cd rh-acm-switchover

# Install dependencies
pip install -r requirements.txt
```

A plain clone checks out `main`, which is always the latest release. Development happens on the
`ansible` branch; do not run a switchover from it. To install a chosen release, see the
[installation guide](docs/getting-started/install.md#installation-methods).

## Usage

### Basic Switchover (Method 1 - Continuous Passive Restore)

```bash
# Validate everything first
python acm_switchover.py --validate-only \
  --primary-context primary-hub \
  --secondary-context secondary-hub \
  --method passive \
  --old-hub-action secondary

# Dry-run to see what would happen
python acm_switchover.py --dry-run \
  --primary-context primary-hub \
  --secondary-context secondary-hub \
  --old-hub-action secondary \
  --method passive

# Actual execution
python acm_switchover.py \
  --primary-context primary-hub \
  --secondary-context secondary-hub \
  --old-hub-action secondary \
  --method passive
```

### One-Time Full Restore (Method 2)

```bash
python acm_switchover.py \
  --primary-context primary-hub \
  --secondary-context secondary-hub \
  --old-hub-action decommission \
  --method full
```

### ArgoCD-Managed Switchover (Production)

Use this when ArgoCD manages ACM resources and you want the tool to coordinate pause/resume safely.

```bash
python acm_switchover.py \
  --primary-context primary-hub \
  --secondary-context secondary-hub \
  --old-hub-action secondary \
  --method passive \
  --argocd-manage
```

Applications are left paused by default. After updating Git/desired state for the new hub, resume explicitly with `--argocd-resume-only`.

Managed pause fails closed in these cases:
- An Application is owned by an ApplicationSet and touches ACM resources, also when its auto-sync is off.
- An auto-sync Application that touches ACM resources is, or may be, a child of another Application (app-of-apps) that has auto-sync on, or names a parent Application that could not be identified on that hub.
- `status.resources` is missing, empty, or malformed for an auto-sync Application.
- A live re-read shows auto-sync still enabled after patching.

Follow the remedy in the message: it differs by cause. For ApplicationSet-managed apps, pause or update the parent ApplicationSet, generator, or template rather than the generated child Application. For a child of another Application, turning off auto-sync on the parent is not enough when the parent could not be identified. See [Managed pause safety checks](docs/operations/usage.md#argo-cd-detection-and-management) for each cause and remedy, and for what the checks can and cannot see.

### Resume from Previous Run

```bash
# Script automatically resumes from last successful step
python acm_switchover.py \
  --primary-context primary-hub \
  --secondary-context secondary-hub \
  --old-hub-action secondary \
  --method passive \
  --state-file .state/switchover-<primary>__<secondary>.json
```

### Returning to Original Hub

To return to the original hub, perform a reverse switchover by swapping contexts:

```bash
# Swap --primary-context and --secondary-context values
python acm_switchover.py \
  --primary-context secondary-hub \
  --secondary-context primary-hub \
  --method passive \
  --old-hub-action secondary
```

If you later use `--argocd-resume-only` after a reverse switchover, the CLI will reuse the original state file automatically when the swapped-context match is unambiguous. If both context orderings have state files, pass `--state-file` explicitly.

> **Note:** Requires original switchover used `--old-hub-action secondary` to enable passive sync.

### Decommission Old Hub

```bash
python acm_switchover.py --decommission \
  --primary-context primary-hub
```

Decommission tears the old hub down through durable, UID-guarded records: the target UID — and, for
the MultiClusterHub, the ACM operator identity — is persisted before the delete, Pod draining is decided by
operator ownership rather than Pod names, and completion is fail-closed and re-proved live on a later
run. Refreshed RBAC is required — earlier manifests do not grant the reads this path now performs.
See [decommission usage](docs/operations/usage.md#decommission-old-hub) and
[RBAC requirements](docs/deployment/rbac-requirements.md).

### Restore-Only (Single Hub — No Primary Needed)

When the old hub is gone and you need to restore managed clusters from existing S3 backups:

```bash
# Validate new hub readiness
python acm_switchover.py --restore-only --validate-only \
  --secondary-context new-hub

# Dry-run to preview planned actions
python acm_switchover.py --restore-only --dry-run \
  --secondary-context new-hub

# Execute the restore
python acm_switchover.py --restore-only \
  --secondary-context new-hub
```

> **Note:** Requires ACM installed on the new hub with a BackupStorageLocation pointing to the same S3 bucket as the old hub's backups.

## Command Line Options

| Option | Description |
|--------|-------------|
| `--primary-context` | Kubernetes context for primary hub (required) |
| `--secondary-context` | Kubernetes context for secondary hub (required for switchover) |
| `--method` | Switchover method: `passive` or `full` (required unless `--decommission`, `--setup`, `--restore-only` or `--argocd-resume-only`) |
| `--activation-method` | Activation option for passive method: `patch` (default) or `restore` |
| `--min-managed-clusters` | Minimum restored non-local `ManagedCluster` count to enforce after activation; omitted derives the expected names/count from primary preflight, and restore-only omitted defaults to `1`. An explicit value is an additional floor: the derived names stay enforced, so explicit `0` allows an empty hub only when no name is expected |
| `--skip-managed-cluster-expectations` | Request an audited waiver of the expected `ManagedCluster` name check only (never the count floor); requires `--managed-cluster-expectation-waiver-scope {activation,post_activation,both}`, `-actor` and `-reason`, with an optional `-request-id` |
| `--repair-migration-cleanup` | Acknowledge a journaled Restore cleanup in `recovery_required` after inspection; requires `--cleanup-repair-actor`, `--cleanup-repair-reason`, one or more `--cleanup-repair-evidence`, and the `--cleanup-repair-run-id` and `--cleanup-repair-operation-id` the error names |
| `--old-hub-action` | Action for old hub: `secondary` (**recommended** - enables reverse switchover), `decommission`, or `none` (required unless `--decommission`, `--setup`, `--restore-only` or `--argocd-resume-only`) |
| `--validate-only` | Run validation checks only, no changes |
| `--dry-run` | Show planned actions without executing |
| `--state-file` | Path to state file (default: `.state/switchover-<primary>__<secondary>.json`) |
| `--decommission` | Decommission old hub (interactive) |
| `--restore-only` | Restore managed clusters from S3 backups onto a single hub (no primary needed; implies `--method full`) |
| `--manage-auto-import-strategy` | Temporarily set ImportAndSync on destination hub (ACM 2.14+) |
| `--skip-observability-checks` | Explicitly bypass Observability-related steps even if detected |
| `--disable-observability-on-secondary` | Deprecated compatibility flag; `--old-hub-action secondary` now deletes MCO automatically |
| `--acknowledge-observability-not-migrated` | Proceed with deleting old-hub observability even though the destination hub is proven to have none (metrics continuity ends). Only valid with `--old-hub-action decommission`; never overrides an unverifiable destination |
| `--skip-rbac-validation` | Skip hub and managed-cluster RBAC validation during preflight |
| `--argocd-manage` | Pause ACM-touching ArgoCD Applications during switchover (left paused by default) |
| `--argocd-resume-only` | Resume previously paused ArgoCD Applications (standalone; after updating Git for the new hub) |
| `--verbose` | Enable verbose logging |

## How It Works

### Workflow Steps

1. **Pre-flight Validation**
   - Verify backup completion and status
   - Check ACM version matching between hubs
   - Refuse an ACM minor with no pinned controller contract (`unknown_acm_minor`), for example 2.13 or 5.1, or a hub without exactly one MultiClusterHub; primary preparation and activation decide this again at every entry, so a resumed run is refused before their own writes (a retry's Argo CD re-pause after a failure rescue is not gated); see [accepted ACM minors](docs/reference/validation-rules.md#8-acm-minor-controller-contract)
   - Validate OADP operator and DataProtectionApplication
   - **Verify all ClusterDeployments have `spec.preserveOnDelete=true`**
   - **Verify all ManagedClusters are included in latest backup**
   - Verify spoke RBAC for managed clusters with a context selected by API URL in the validated kubeconfig
   - For those clusters, verify the new hub grants the opt-in import Secret read that klusterlet verification needs
   - Check passive sync status (Method 1 only)

2. **Primary Hub Preparation**
   - Pause BackupSchedule through `spec.paused`; a version without it is refused before any BackupSchedule write
   - Add disable-auto-import annotations to ManagedClusters
   - Scale down Thanos compactor (if Observability detected; failures block unless `--skip-observability-checks` is set)

3. **Secondary Hub Activation**
   - Before any activation write, refuse a recorded migration journal that is invalid, was frozen on another ACM minor than the destination now runs, or records another activation method; post-activation and finalization prove the journal and the minor the same way before their own writes (see [usage](docs/operations/usage.md#a-recorded-journal-must-belong-to-this-run))
   - Verify latest passive restore (Method 1) or create full restore (Method 2)
   - Durably journal the Backups the restore controller will use (the migration journal) before any Restore mutation
   - Activate managed clusters on secondary hub (guarded patch, or create `restore-acm-activate`; Method 2 creates `restore-acm-full` with concrete Backup names)
   - Poll until the restore and its Velero child Restores complete, then journal the completion evidence
   - Remove a stale `disable-auto-import` annotation from the secondary hub's non-local ManagedClusters and read them back (the old primary keeps it; on a switch-back it can still be on this hub)
   - Apply `immediate-import` annotations when `autoImportStrategy=ImportOnly` (ACM 2.14+)

4. **Post-Activation Verification**
   - Monitor ManagedCluster connection status (5-10 minutes) and journal the name check (or audited waiver) and, last, post-activation completion
   - Wait up to 10 minutes for the Observability workloads to exist (if Observability detected), then scale them up if needed
   - Restart observatorium-api deployment (if Observability detected; failures block unless `--skip-observability-checks` is set)
   - Verify Observability pod health (blocking by default)
   - Check metrics collection

5. **Finalization**
   - Prove the recorded journal against the destination's live ACM minor, then delete the journaled Restore through the durable Restore-cleanup transaction (recoverable; see [usage](docs/operations/usage.md#migration-evidence))
   - Enable BackupSchedule on new hub, after a fresh read proves the journaled Restore gone
   - Repair the BackupSchedule only if a fresh read shows `BackupCollision` (delete and re-create); a healthy schedule is left alone
   - Prove Backup creation after the retained enable boundary and clean completion from current strict reads
   - Re-prove historical finalization and completed-state Backup evidence before accepting old markers; see [the candidate contract and acceptance hold](docs/operations/usage.md#backup-continuity-and-historical-checkpoints)
   - Verify backup integrity (status, age, and Velero logs)
   - Handle old hub based on `--old-hub-action`, only after the old-hub migration-evidence gate passes:
     - `secondary`: Set up passive sync restore (**recommended** - enables reverse switchover)
     - `decommission`: Remove ACM components automatically
     - `none`: Leave unchanged for manual handling
   - When `--old-hub-action secondary` is used, delete MultiClusterObservability on the old hub automatically; `--skip-observability-checks` skips this whole step instead (no MCO delete is attempted, and old-hub MCO is left in place), rather than tolerating a failure inside it
   - Both `secondary` and `decommission` gate that MultiClusterObservability delete on fresh proof of the
     destination hub's observability state; `--acknowledge-observability-not-migrated` overrides only a
     destination proven to have none, and is valid only with `--old-hub-action decommission`
   - Generate completion report

### Restore-Only Flow

When using `--restore-only` (no primary hub available), the workflow is simplified:

```mermaid
flowchart LR
    A[PREFLIGHT] --> P{--argocd-manage?}
    P -->|yes| Q[Pause ACM-touching<br/>Argo CD Applications]
    P -->|no| B[ACTIVATION]
    Q -->|Discovery and pause succeed or skip| B
    Q -->|Discovery or pause fails| F[Stop before activation]
    B --> C[POST_ACTIVATION]
    C --> H{Historical Backup evidence?}
    H -->|yes| V[Fresh Backup proof]
    V -->|proved| D[FINALIZATION]
    V -->|unproved| R[Refuse; preserve proof history]
    H -->|fresh entry| D
    D --> E[COMPLETED]
    E --> I[Read-only identity and Backup assessment on rerun]
    style A fill:#e1f5fe
    style E fill:#c8e6c9
```

1. **Preflight** — validates the target hub only, including the synced Backups activation would select
2. **Optional Argo CD pause** — with `--argocd-manage`, pauses ACM-touching Applications on the target hub before activation
3. **Activation** — journals the concrete Backups it will restore, then creates a one-time full Restore naming them
4. **Post-Activation** — waits for ManagedClusters to connect, verifies klusterlet agents, and requires at least one restored non-local ManagedCluster unless `--min-managed-clusters 0` is explicitly set (restore-only has no expected names)
5. **Finalization** — enables BackupSchedule on the new hub when available and proves Backup continuity; fresh restore-only with no schedule keeps its existing exception

### State Management

The script maintains a JSON state file tracking:

- Completed steps
- Current phase
- Timestamp of each operation
- Detected configuration (ACM version, Observability presence)
- The migration journal: the frozen Backups, the activated Restore's identity and completion evidence, and the Restore-cleanup transaction (only `--reset-state` discards it)
- Errors encountered

**Optimized State Persistence:**

The state manager uses intelligent write batching to optimize performance:
- **Non-critical updates** (step completion, configuration) are batched and written only when needed
- **Critical checkpoints** (phase transitions, errors, resets) are immediately persisted
- **Automatic protection**: State is automatically flushed on program termination (SIGTERM/SIGINT/atexit) to prevent data loss

This enables:

- Resume from failure point
- Audit trail of operations
- Context awareness across sessions
- Reduced disk I/O for better performance

## Safety Features

- **Distinct physical hubs**: a normal two-hub run refuses identical contexts,
  equal live `kube-system` Namespace UIDs, or unreadable live UID evidence.
  Restore-only remains secondary-only and standalone decommission is outside
  this two-hub guard.
- **ClusterDeployment Protection**: Mandatory check for `preserveOnDelete=true` prevents accidental cluster destruction
- **Backup State Verification**: Ensures no backups in progress during switchover
- **Migration evidence**: Restores bind to journaled Backups, Restore cleanup is a durable recoverable transaction, and old-hub actions require the complete evidence (see [usage](docs/operations/usage.md#migration-evidence))
- **Progressive Validation**: Validates at each step before proceeding
- **Dry-run Mode**: Preview all actions before execution
- **Reverse Switchover**: Return to original hub by swapping contexts (when using `--old-hub-action secondary`)
- **Auto-detection**: No manual configuration of optional components

## Troubleshooting

### Clusters Stuck in "Pending Import"

Wait 10-15 minutes for auto-import. Check import secrets in managed cluster namespaces.

### No Metrics in Grafana After Switchover

Ensure observatorium-api pods were restarted. Wait 10 minutes for metrics collection to resume.

### Restore Stuck in "Running" Phase

Check Velero restore logs: `oc logs -n open-cluster-management-backup deployment/velero`

### Resume from Specific Step

Edit the state file manually or use `--reset-state` to start fresh. Reset requires the run lock and discards all saved progress, including any migration journal or Argo CD pause register. The CLI rejects reset with `--dry-run` or `--argocd-resume-only`. See [Migration journal on resume](docs/operations/usage.md#migration-journal-on-resume) for recovery that preserves the journal.

## Testing

### Run Tests

```bash
# Run the default local suite (root tests + release-framework helper tests)
./run_tests.sh

# Run release validation framework tests directly
python -m pytest tests/release -q

# Run live release certification with an operator-provided lab profile
python -m pytest tests/release/test_release_certification.py \
  --release-profile /path/to/release-profile.yaml \
  --release-mode certification

# Or run the root test lane only
python -m pytest tests/ --ignore=tests/release --ignore=tests/ansible_engine -v -m "not e2e" --cov=. --cov-report=html
```

### E2E Testing

End-to-end tests validate complete switchover cycles on real clusters:

```bash
# Offline checks of the E2E harness (no cluster needed; root CI runs them too)
pytest -m "not e2e" tests/e2e/

# Real switchover with soak testing controls
pytest -m e2e tests/e2e/test_e2e_switchover.py::TestE2ESwitchover::test_multi_cycle_switchover \
  --primary-context mgmt1 \
  --secondary-context mgmt2 \
  --e2e-cycles 5 \
  --e2e-run-hours 2 \
  --e2e-max-failures 2
```

**Note**: The legacy bash E2E scripts (`quick_start_e2e.sh`, `e2e_test_orchestrator.sh`, `phase_monitor.sh`) were removed in 2.0. Use the pytest commands above; [tests/e2e/MIGRATION.md](tests/e2e/MIGRATION.md) maps each old script invocation to its pytest equivalent.

### Test Coverage

- Unit tests for core utilities and validation modules
- E2E tests with Python orchestrator and JSONL cycle metrics (no resource monitor in 2.0, see #610)
- Code quality checks (flake8, pylint, black, isort)
- Security scanning (bandit, safety)
- Type checking (mypy)
- CI/CD integration with GitHub Actions

See [docs/development/testing.md](docs/development/testing.md) for detailed testing guide.

### CI/CD Pipelines

**Main Pipeline** (`.github/workflows/ci-cd.yml`):

- Runs on every push and pull request
- Tests across Python 3.11-3.14
- Code quality and security checks
- Syntax validation
- Documentation verification

**Security Pipeline** (`.github/workflows/security.yml`):

- Runs daily and on security-related changes
- Dependency vulnerability scanning
- Static security analysis
- Secrets detection
- Container image scanning
- SBOM generation

## Related Resources

- **[Quick Reference](docs/operations/quickref.md)** - Command cheat sheet and examples
- **[Usage Guide](docs/operations/usage.md)** - Detailed usage guide with scenarios
- **[Installation Guide](docs/getting-started/install.md)** - Installation and deployment
- **[Architecture](docs/development/architecture.md)** - Design and implementation details
- **[Testing Guide](docs/development/testing.md)** - Testing strategy and CI/CD
- **[Contributing](CONTRIBUTING.md)** - Development guidelines
- **[Changelog](CHANGELOG.md)** - Version history and changes
- **[PRD](docs/project/prd.md)** - Product Requirements Document
- **[Project Summary](docs/project/summary.md)** - Comprehensive overview
- **[Deliverables](docs/project/deliverables.md)** - Complete project inventory

## References

- [ACM Backup and Restore Documentation](https://access.redhat.com/documentation/en-us/red_hat_advanced_cluster_management_for_kubernetes/)
- Based on: [ACM Switchover Runbook](docs/ACM_SWITCHOVER_RUNBOOK.md)

## Contributing

Contributions are welcome! Please see [CONTRIBUTING.md](CONTRIBUTING.md) for guidelines.

## License

MIT License - See [LICENSE](LICENSE) file for details
