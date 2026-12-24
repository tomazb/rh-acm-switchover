# ACM Switchover - Quick Reference

## Installation

```bash

# Clone repository
git clone https://github.com/tomazb/rh-acm-switchover.git
cd rh-acm-switchover

# Install dependencies
pip install -r requirements.txt

```

### Bash Completions (oc/kubectl)

```bash
# Install for current user
./scripts/install-completions.sh --user

# System-wide (root)
sudo ./scripts/install-completions.sh --system

# Verify install paths
./scripts/install-completions.sh test-completion
```

## Common Commands

### Validation & Dry-Run

```bash

# Validate everything (recommended first step)
python acm_switchover.py \
  --validate-only \
  --primary-context <primary> \
  --secondary-context <secondary> \
  --method passive \
  --old-hub-action secondary

# Dry-run to preview actions
python acm_switchover.py \
  --dry-run \
  --primary-context <primary> \
  --secondary-context <secondary> \
  --old-hub-action secondary \
  --method passive

```

Preflight automatically checks whether the Argo CD Application API is served on each hub. Use `--skip-gitops-check` to disable all GitOps detection including Argo CD deep dive.

In 1.7.10, production safety checks fail closed by default: Observability
verification blocks unless explicitly skipped, Argo CD managed pause blocks
unsafe auto-sync cases, and omitted `--min-managed-clusters` derives the
expected non-local ManagedCluster set from preflight.

### Switchover Execution

```bash

# Method 1: Passive sync (continuous restore)
python acm_switchover.py \
  --primary-context <primary> \
  --secondary-context <secondary> \
  --method passive \
  --old-hub-action secondary \
  --verbose

# Method 2: Full restore (one-time)
python acm_switchover.py \
  --primary-context <primary> \
  --secondary-context <secondary> \
  --method full \
  --old-hub-action decommission \
  --verbose

```

### Resume & Reverse Switchover

```bash

# Resume from interruption (same command as execution)
python acm_switchover.py \
  --primary-context <primary> \
  --secondary-context <secondary> \
  --old-hub-action secondary \
  --method passive

# Reverse switchover (return to original hub)
# Swap --primary-context and --secondary-context values
python acm_switchover.py \
  --primary-context <secondary> \
  --secondary-context <primary> \
  --old-hub-action secondary \
  --method passive

```

### Decommission

```bash

# Interactive decommission
python acm_switchover.py \
  --decommission \
  --primary-context <old-hub>

# Non-interactive (automated)
python acm_switchover.py \
  --decommission \
  --primary-context <old-hub> \
  --non-interactive

```

Decommission re-checks matching Hive `ClusterDeployment` resources immediately
before non-local `ManagedCluster` deletion. Any matching ClusterDeployment
without `spec.preserveOnDelete=true` (unset or `false`) and Hive API lookup
errors, including a missing Hive API/CRD, block deletion; only a successful
lookup with no matching ClusterDeployments is treated as safe.

### Restore-Only (Single Hub)

```bash

# Validate new hub readiness
python acm_switchover.py \
  --restore-only \
  --validate-only \
  --secondary-context <new-hub>

# Dry-run
python acm_switchover.py \
  --restore-only \
  --dry-run \
  --secondary-context <new-hub>

# Execute restore
python acm_switchover.py \
  --restore-only \
  --secondary-context <new-hub>

```

### State Management

```bash

# View current state
cat .state/switchover-<primary>__<secondary>.json | python -m json.tool

# Run a switchover with a custom state file
# (this executes the switchover; add --validate-only or --dry-run to preview)
python acm_switchover.py \
  --state-file .state/custom-state.json \
  --primary-context <primary> \
  --secondary-context <secondary> \
  --method passive \
  --old-hub-action secondary

# Reset state (start fresh)
python acm_switchover.py \
  --reset-state \
  --validate-only \
  --primary-context <primary> \
  --secondary-context <secondary> \
  --method passive \
  --old-hub-action secondary

```

## Workflow Cheat Sheet

```text
1. VALIDATE    →  --validate-only          (2-3 min)
2. DRY-RUN     →  --dry-run                (2-3 min)
3. EXECUTE     →  (no flags)               (30-45 min)
4. VERIFY      →  oc get managedclusters   (manual check)
5. DECOMMISSION → --decommission           (15-20 min)
```

## Pre-Flight Checks (Manual)

```bash
# List contexts
oc config get-contexts

# Check ACM version
oc get multiclusterhub -n open-cluster-management \
  -o jsonpath='{.items[0].status.currentVersion}'

# Check backups
oc get backup -n open-cluster-management-backup

# Check ClusterDeployment preservation
oc get clusterdeployment --all-namespaces \
  -o custom-columns=NAME:.metadata.name,NAMESPACE:.metadata.namespace,PRESERVE:.spec.preserveOnDelete

# Fix missing preserveOnDelete
oc patch clusterdeployment <name> -n <namespace> \
  --type='merge' -p '{"spec":{"preserveOnDelete":true}}'

# Check auto-import strategy (ACM 2.14+)
oc get configmap import-controller-config -n multicluster-engine \
  -o jsonpath='{.data.autoImportStrategy}'
# If not found or returns empty, default (ImportOnly) is in use

# If ImportOnly and secondary hub has existing ManagedClusters, add immediate-import annotation
oc --context <secondary> get managedcluster -o name | grep -v local-cluster | \
  xargs -I{} oc --context <secondary> annotate {} import.open-cluster-management.io/immediate-import='' --overwrite
# Empty value triggers auto-import; controller sets value to Completed
# To re-trigger, clear the annotation and re-apply with an empty value (automation does this)
```

## Post-Switchover Verification

```bash
# Check ManagedClusters on new hub
oc --context <secondary> get managedclusters

# Verify all Available=True
oc --context <secondary> get managedclusters \
  -o custom-columns=NAME:.metadata.name,AVAILABLE:.status.conditions[?(@.type==\"ManagedClusterConditionAvailable\")].status

# Check BackupSchedule
oc --context <secondary> get backupschedule -n open-cluster-management-backup

# Check new backups
oc --context <secondary> get backup -n open-cluster-management-backup \
  --sort-by=.metadata.creationTimestamp

# Check Observability pods (if applicable)
oc --context <secondary> get pods -n open-cluster-management-observability
```

Observability failures are blocking by default when Observability is detected.
Use `--skip-observability-checks` only as an explicit bypass when the operator
will handle Observability separately.

## Argo CD / GitOps

```bash
# Detection only (preflight)
python acm_switchover.py --validate-only --primary-context <p> --secondary-context <s> --method passive --old-hub-action secondary

# Pause ACM-touching Applications during switchover
python acm_switchover.py ... --argocd-manage

# Resume after updating Git for new hub (standalone)
python acm_switchover.py --argocd-resume-only --primary-context <p> --secondary-context <s>
```

Bash: `./scripts/argocd-manage.sh` was removed. Use the Python CLI or Ansible collection instead.

Safety: Managed pause blocks ApplicationSet-managed child Applications, child Applications whose parent, or an Application that may be their parent, has auto-sync on, or whose parent could not be identified on that hub, auto-sync Applications with missing, empty, or malformed `status.resources`, and any Application that still has auto-sync after the pause patch is re-read. Follow the remedy in the message: it differs by cause, and turning off auto-sync on the parent is not always enough. The causes and remedies are listed under [Managed pause safety checks](usage.md#argo-cd-detection-and-management). Applications are judged by the resource list Argo CD last reported.

Note: Resume patches only Applications whose `paused-by` marker exactly matches
the persisted run ID. A missing marker is an idempotent no-op. A different run
ID is left untouched and reported as a mismatch; inspect and explicitly remove
a confirmed stale marker rather than relying on strict resume to delete it.
Resume patches include the observed Application `resourceVersion`; a concurrent
change causes an actionable conflict instead of overwriting new ownership. If
pause was run with `--dry-run`, resume is blocked until a non-dry-run pause is
executed.

## Troubleshooting Commands

```bash
# Check Velero logs
oc logs -n open-cluster-management-backup deployment/velero --tail=100

# Check restore status
oc get restore -n open-cluster-management-backup
oc describe restore <restore-name> -n open-cluster-management-backup

# Check ManagedCluster events
oc describe managedcluster <cluster-name>

# Check import secrets
oc get secret -n <cluster-namespace> | grep import

# Restart observatorium-api manually
oc rollout restart deployment/observability-observatorium-api \
  -n open-cluster-management-observability
```

## Options Reference

| Option | Description |
|--------|-------------|
| `--primary-context` | Kubernetes context for primary hub (required) |
| `--secondary-context` | Kubernetes context for secondary hub (required for switchover) |
| `--method {passive,full}` | Switchover method: `passive` or `full` (required unless `--decommission`, `--setup`, `--restore-only` or `--argocd-resume-only`) |
| `--old-hub-action {secondary,decommission,none}` | Action for old hub after switchover (required unless `--decommission`, `--setup`, `--restore-only` or `--argocd-resume-only`) |
| `--activation-method {patch,restore}` | Activation method for passive restores (default: patch) |
| `--min-managed-clusters N` | Require at least `N` non-local `ManagedCluster` resources after restore. `N` must be non-negative. Omitted: derives the expected names and count from primary preflight (switchover) or defaults to `1` (`--restore-only`). An explicit `N` is an additional floor; the derived names stay enforced, so explicit `0` permits an empty restore target only when no name is expected. |
| `--skip-managed-cluster-expectations` | Audited waiver of the expected `ManagedCluster` name check only (never the count floor). Requires `--managed-cluster-expectation-waiver-scope {activation,post_activation,both}`, `--managed-cluster-expectation-waiver-actor` and `--managed-cluster-expectation-waiver-reason`; `--managed-cluster-expectation-waiver-request-id` is optional |
| `--repair-migration-cleanup` | Acknowledge a Restore cleanup in `recovery_required` after inspection. Requires `--cleanup-repair-actor`, `--cleanup-repair-reason`, one or more `--cleanup-repair-evidence`, and the `--cleanup-repair-run-id` / `--cleanup-repair-operation-id` the recovery error names. Drop these options once the cleanup is repaired |
| `--validate-only` | Run validation checks only, no changes |
| `--dry-run` | Show planned actions without executing or advancing resume state |
| `--decommission` | Decommission old hub (interactive) |
| `--restore-only` | Restore managed clusters from S3 backups onto a single hub (no primary needed; implies `--method full`) |
| `--setup` | Deploy RBAC resources and optionally generate kubeconfigs |
| `--include-decommission` | With `--setup`, also deploy the opt-in decommission RBAC extension |
| `--state-file PATH` | Path to state file (default: .state/switchover-<primary>__<secondary>.json) |
| `--reset-state` | Start fresh under the run lock. Discards the migration journal and Argo CD pause register. Incompatible with `--dry-run` and `--argocd-resume-only` |
| `--manage-auto-import-strategy` | Temporarily set ImportAndSync on destination hub (ACM 2.14+) |
| `--skip-observability-checks` | Explicitly bypass blocking Observability steps even if detected |
| `--disable-observability-on-secondary` | Deprecated compatibility flag; `--old-hub-action secondary` now deletes MCO automatically |
| `--acknowledge-observability-not-migrated` | Proceed with deleting old-hub observability even though the destination hub is proven to have none (metrics continuity ends). Only valid with `--old-hub-action decommission`; rejected with `--decommission`, `--validate-only`, `--restore-only`, `--setup` and `--argocd-resume-only`; never overrides an unverifiable destination |
| `--non-interactive` | Non-interactive mode (only valid with `--decommission`) |
| `--skip-gitops-check` | Disable all GitOps detection including Argo CD deep dive |
| `--argocd-manage` | Pause auto-sync on ACM-touching Argo CD Applications during switchover (left paused by default; with `--validate-only` it is ignored with a warning; not valid with `--argocd-resume-only`) |
| `--argocd-resume-only` | Restore Argo CD auto-sync from state and exit (requires `--secondary-context`; auto-discovers a swapped-context state file when unambiguous; not valid with `--validate-only`, `--argocd-manage`, `--decommission`, `--setup`, or `--reset-state`) |
| `--verbose, -v` | Enable verbose logging |

For `--setup`, `--include-decommission` requires `--role operator` or `--role both`.

> **Note:** When using `--activation-method restore`, ensure the passive restore is fully deleted
> before creating `restore-acm-activate`. The tool deletes it under its UID and resourceVersion and
> waits for deletion to propagate. If the create is then not accepted, the tool does not recreate
> the passive restore: re-run, and the retry re-proves the hub from the migration journal. If done
> manually, create the activation restore only after confirming the old restore is gone.

## Exit Codes

| Code | Meaning |
|------|---------|
| 0 | Success |
| 1 | Failure (validation failed, operation error) |
| 130 | Interrupted by user (Ctrl+C) |

## Important Files

| File | Purpose |
|------|---------|
| `acm_switchover.py` | Main script |
| `.state/switchover-<primary>__<secondary>.json` | State tracking (auto-created) |
| `requirements.txt` | Python dependencies |
| `README.md` | Project overview |
| [usage.md](usage.md) | Detailed examples |
| [../development/architecture.md](../development/architecture.md) | Design documentation |

## Safety Checklist

- [ ] Validated with `--validate-only`
- [ ] Previewed with `--dry-run`
- [ ] All ClusterDeployments have `preserveOnDelete=true`
- [ ] Decommission Hive safety lookup can list ClusterDeployments successfully
- [ ] All ManagedClusters included in latest backup
- [ ] Latest backup completed successfully
- [ ] ACM versions match between hubs
- [ ] Both hubs run an [accepted ACM minor](../reference/validation-rules.md#8-acm-minor-controller-contract) (preflight refuses any other with `unknown_acm_minor`)
- [ ] (ACM 2.14+) Verified `autoImportStrategy` configuration
- [ ] Do not re-enable Thanos/Observatorium on the old hub unless switching back
- [ ] Decided on `--old-hub-action` (secondary/decommission/none)
- [ ] Stakeholders informed of maintenance window
- [ ] Reverse switchover procedure tested in non-production
- [ ] State file location noted for resume

## Support

For issues or questions:

- Review [usage.md](usage.md) for detailed examples
- Check [../development/architecture.md](../development/architecture.md) for design details
- Inspect `.state/switchover-<primary>__<secondary>.json` for progress
- Enable `--verbose` for detailed logging

---

## Container Usage

This section covers using the ACM Switchover container image.

### Published image

Every release from 2.0.0 on publishes a signed container image for `linux/amd64` and
`linux/arm64`. Two registries carry it under the same tags:

- `quay.io/tomazborstnar/acm-switchover`
- `ghcr.io/tomazb/acm-switchover`

| Tag | Example | Points at |
| --- | --- | --- |
| `X.Y.Z` | `2.0.0` | One release. Pin this tag, or the image digest, for a switchover you must be able to repeat or audit. |
| `X.Y` | `2.0` | The most recently published `2.0.z` release. |
| `X` | `2` | The most recently published `2.y.z` release. The examples in this documentation use it. |

The registries also hold `latest` and `sha-<commit>` tags. Even though `main` follows
releases, those tags track unpinned individual workflow builds (including pre-tag `main`
and manual runs) rather than pinned, tag-signed releases; do not run a switchover from
them. Image publishing starts with release 2.0.0. To run an earlier release, build the
image from source.

```bash
podman pull quay.io/tomazborstnar/acm-switchover:2
```

Verify the signature with cosign 2.0 or later. The release workflow of this repository
signs the image through GitHub's identity service, without a stored key. The command
names that workflow and accepts only an image built from a release tag:

```bash
cosign verify \
  --certificate-identity-regexp '^https://github\.com/tomazb/rh-acm-switchover/\.github/workflows/container-build\.yml@refs/tags/v[0-9]+\.[0-9]+\.[0-9]+$' \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com \
  quay.io/tomazborstnar/acm-switchover:2
```

Each [GitHub Release](https://github.com/tomazb/rh-acm-switchover/releases) from 2.0.0 on carries
the image's SBOM as `sbom.spdx.json`.

### Container Basic Commands

#### Help

```bash
podman run --rm quay.io/tomazborstnar/acm-switchover:2 --help
```

#### Validate Only (Container)

```bash
podman run -it --rm \
  -v ~/.kube:/app/.kube:ro \
  quay.io/tomazborstnar/acm-switchover:2 \
  --validate-only \
  --primary-context primary-hub \
  --secondary-context secondary-hub \
  --method passive \
  --old-hub-action secondary
```

#### Prepare the State Directory

The examples below mount `./state`. Podman does not create it, so prepare it once in the directory you
run them from (details: [State Directory](../getting-started/container.md#2-state-directory-read-write)):

```bash
mkdir -p state
chmod g+rwx state
```

#### Dry Run (Container)

```bash
podman run -it --rm \
  -v ~/.kube:/app/.kube:ro \
  -v "$(pwd)/state:/var/lib/acm-switchover" \
  quay.io/tomazborstnar/acm-switchover:2 \
  --dry-run \
  --primary-context primary-hub \
  --secondary-context secondary-hub \
  --method passive \
  --old-hub-action secondary
```

#### Execute Switchover (Container)

```bash
podman run -it --rm \
  -v ~/.kube:/app/.kube:ro \
  -v "$(pwd)/state:/var/lib/acm-switchover" \
  quay.io/tomazborstnar/acm-switchover:2 \
  --primary-context primary-hub \
  --secondary-context secondary-hub \
  --method passive \
  --old-hub-action secondary
```

#### Reverse Switchover (Switch Back to Original Primary)

To switch back to your original primary hub after a successful switchover, perform a reverse switchover by swapping the context values:

```bash
podman run -it --rm \
  -v ~/.kube:/app/.kube:ro \
  -v "$(pwd)/state:/var/lib/acm-switchover" \
  quay.io/tomazborstnar/acm-switchover:2 \
  --primary-context secondary-hub \
  --secondary-context primary-hub \
  --method passive \
  --old-hub-action secondary
```

> **Note**: The `--rollback` flag was removed in v1.3.0. Use a reverse switchover instead.

### Container Volume Mounts

| Mount | Path | Mode | Purpose |
|-------|------|------|---------|
| Kubeconfig | `-v ~/.kube:/app/.kube:ro` | Read-only | Cluster access |
| State | `-v "$(pwd)/state:/var/lib/acm-switchover"` | Read-write | State persistence |

### Container Common Flags

| Flag | Description |
|------|-------------|
| `--validate-only` | Run validations only, no changes |
| `--dry-run` | Preview actions without executing |
| `--method passive` | Use passive sync method (`--method` is required unless `--decommission`, `--setup`, `--restore-only` or `--argocd-resume-only`) |
| `--method full` | Use full restore method (`--method` is required unless `--decommission`, `--setup`, `--restore-only` or `--argocd-resume-only`) |
| `--activation-method {patch,restore}` | Activation option for passive method |
| `--min-managed-clusters N` | Enforce a non-negative minimum restored non-local `ManagedCluster` count, in addition to the expected names. Omitted defaults to `1` in `--restore-only` (and to the derived primary names and count in switchover); explicit `0` permits an empty restore target only when no name is expected. |
| `--old-hub-action` | Action for old hub: `secondary`, `decommission`, or `none` (required unless `--decommission`, `--setup`, `--restore-only` or `--argocd-resume-only`) |
| `--disable-observability-on-secondary` | Deprecated compatibility flag; `--old-hub-action secondary` now deletes MCO automatically |
| `--acknowledge-observability-not-migrated` | Acknowledge a proven-absent destination observability stack and proceed (only with `--old-hub-action decommission`; not valid with `--decommission`, `--validate-only`, `--restore-only`, `--setup` or `--argocd-resume-only`) |
| `--verbose` | Enable debug logging |

### Container Aliases (Optional)

Add to your `~/.bashrc` or `~/.zshrc`:

```bash
alias acm-switchover='podman run -it --rm \
  -v ~/.kube:/app/.kube:ro \
  -v "$(pwd)/state:/var/lib/acm-switchover" \
  quay.io/tomazborstnar/acm-switchover:2'
```

Then use:

```bash
acm-switchover --validate-only --primary-context primary-hub --secondary-context secondary-hub --method passive --old-hub-action secondary
```

### Container Environment Variables

```bash
podman run -it --rm \
  -v /path/to/kubeconfig:/config:ro \
  -e KUBECONFIG=/config/kubeconfig \
  quay.io/tomazborstnar/acm-switchover:2 \
  --help
```

### Container Troubleshooting

#### Check Prerequisites

```bash
podman run --rm --entrypoint sh quay.io/tomazborstnar/acm-switchover:2 \
  -c "oc version --client && jq --version && python3 --version"
```

#### Interactive Shell

```bash
podman run -it --rm \
  -v ~/.kube:/app/.kube:ro \
  --entrypoint /bin/bash \
  quay.io/tomazborstnar/acm-switchover:2
```

#### List Contexts

```bash
podman run --rm \
  -v ~/.kube:/app/.kube:ro \
  --entrypoint oc \
  quay.io/tomazborstnar/acm-switchover:2 \
  config get-contexts
```

### More Container Information

- Full documentation: [Container Usage Guide](../getting-started/container.md)
- Setup guide: [CI/CD Setup](../development/ci.md)
- Source code: [https://github.com/tomazb/rh-acm-switchover](https://github.com/tomazb/rh-acm-switchover)
