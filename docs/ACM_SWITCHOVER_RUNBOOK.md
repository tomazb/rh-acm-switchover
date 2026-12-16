# ACM 2.14, 2.15, 2.16, 2.17 and 5.0 Switchover Runbook

**Passive (Continuous) and One-Time Full Restore**

**Last Updated:** 2026-02-20

Release 2.0 accepts ACM 2.14 (2.14.2 or later), 2.15, 2.16, 2.17 and 5.0.
**Stop unless both hubs run identical versions, including the patch level.**
Check the 2.14.2 minimum manually. Before fix #1449, full restore recovered
only credentials labelled for activation. These versions are upstream-compatible.
The controller contracts were tested with fixtures against pinned source.
Lab validation is pending, and later patches released after 2026-12-01 may
change behavior without detection. See the [compatibility matrix](../ansible_collections/tomazb/acm_switchover/docs/compatibility.md).

Use Bash with `jq`. Set `PRIMARY_CONTEXT` and `SECONDARY_CONTEXT` to the
verified, distinct original primary and destination contexts. Keep these
assignments through rollback even when the roles change. Run one step at a time.
Stop on any failed command, unexpected result or uncertain hub identity.

---

## Table of Contents

- [Restore Methods Overview](#restore-methods-overview)
- [Common Prerequisites](#common-prerequisites)
- [Step 0: Verify Prerequisites](#step-0-verify-prerequisites-before-starting-switchover)
- [Method 1: Continuous Passive Restore](#method-1-continuous-passive-restore-activation-path)
- [Method 2: One-Time Full Restore](#method-2-one-time-full-restore-no-prior-passive-sync)
- [Post-Activation Common Steps](#post-activation-common-steps-applies-to-both-methods)
- [Rollback Procedure](#rollback-procedure-if-needed)
- [Troubleshooting](#troubleshooting-common-issues)
- [Resources](#good-resources)

---

## ⚠️ CRITICAL SAFETY WARNINGS

> [!CAUTION]
> **BEFORE YOU BEGIN - READ THIS CAREFULLY**
>
> 1. **preserveOnDelete MUST be `true` on ALL ClusterDeployments**
>    - Without this, deleting ManagedClusters will DESTROY your underlying cluster infrastructure
>    - Verify with: `oc get clusterdeployment --all-namespaces -o custom-columns=NAME:.metadata.name,PRESERVE:.spec.preserveOnDelete`
>    - **ALL must show "true"** - if any show "false" or "<none>", STOP and fix them first!
>
> 2. **Test in non-production environment first**
>    - This procedure affects ALL managed clusters simultaneously
>    - Practice the complete workflow in a test environment before production
>    - Verify rollback procedures work in your test environment
>
> 3. **Have a rollback plan ready**
>    - Know how to rollback (see [Rollback Procedure](#rollback-procedure-if-needed))
>    - **Do NOT decommission primary hub** until secondary is fully validated
>    - Keep primary hub accessible for at least 24 hours after switchover
>
> 4. **Coordinate with stakeholders**
>    - Managed clusters will show as "Unknown" during switchover (5-10 minutes)
>    - Plan for a 30-60 minute maintenance window
>    - Notify all teams that depend on ACM observability and cluster management
>
> 5. **Estimated timeline**
>    - Method 1 (Passive Restore): 20-30 minutes
>    - Method 2 (Full Restore): 40-60 minutes
>    - Add 15-20 minutes for validation and verification

---

## Restore Methods Overview

This runbook supports two restore strategies. Choose based on your DR design:

### Method 1 — Continuous Passive Restore *(Recommended)*

Secondary hub continuously restores backups; during switchover you "activate" managed clusters by patching the passive restore to use the latest managed-cluster backup. Fast and minimal data movement.

**Use when:** Passive sync is already running on secondary hub.

### Method 2 — One-Time Full Restore

Perform a single restore of credentials, resources, and managed clusters from the latest backup.

**Use when:** Passive sync is not running or bringing up a new hub.

> **Tip:** Steps 6–12 are POST-ACTIVATION COMMON STEPS for BOTH methods.

### Workflow Diagrams

#### Method 1: Passive Restore Activation Flow

```mermaid
graph TD
    A[Start: Prerequisites Verified] --> B[Step 1: Pause BackupSchedule<br/>on Primary Hub]
    B --> C[Step 2: Prevent Auto-Import<br/>on Primary Hub]
    C --> D[Step 3: Shut Down Thanos Compactor<br/>on Primary Hub]
    D --> E[Step 4: Verify Latest Passive Restore<br/>on Secondary Hub]
    E --> F{Use Step 4b<br/>ImportAndSync override?}
    F -->|Yes| G[Step 4b: Set Auto-Import Strategy<br/>to ImportAndSync]
    F -->|No| H[Step 5: Activate Managed Clusters<br/>on Secondary Hub]
    G --> H
    H --> I[Monitor Restore Status]
    I --> J{Restore<br/>Finished?}
    J -->|No, wait| I
    J -->|Yes| K[Step 6: Verify ManagedClusters<br/>Are Connected]
    K --> L[Step 7: Reset Auto-Import Strategy<br/>to Default if Set]
    L --> M[Step 8: Restart Observatorium API<br/>Gateway Pods]
    M --> N[Step 9: Verify Observability Pods<br/>Are Running]
    N --> O[Step 10: Verify Metrics Collection]
    O --> P{Keeping old primary<br/>as secondary?}
    P -->|Yes| Q[Optional: Disable Observability Permanently<br/>on Old Hub]
    P -->|No| R[Step 11: Enable BackupSchedule<br/>on New Active Hub]
    Q --> R
    R --> S[Step 12: Verify All Four Backup Schedules]
    S --> T[Step 13: Inform Stakeholders]
    T --> U{Decommission<br/>old primary?}
    U -->|Yes| V[Step 14: Decommission<br/>Old Primary Hub]
    U -->|No| W[Complete: Keep Old Hub<br/>as Secondary]
    V --> W
```

#### Method 2: Full Restore Flow

```mermaid
graph TD
    A[Start: Prerequisites Verified] --> B[F1: Pause BackupSchedule<br/>on Primary if Reachable]
    B --> C[F2: Prevent Auto-Import<br/>on Primary if Reachable]
    C --> D[F3: Shut Down Thanos Compactor<br/>on Primary if Reachable]
    D --> E{Use optional F4<br/>ImportAndSync override?}
    E -->|Yes| F[F4: Set Auto-Import Strategy<br/>to ImportAndSync]
    E -->|No| G[F5: Create Full Restore<br/>on Secondary Hub]
    F --> G
    G --> H[Monitor Restore Status]
    H --> I{Restore<br/>Finished?}
    I -->|No, wait| H
    I -->|Yes| J[F6: Continue with<br/>Post-Activation Common Steps]
    J --> K[Step 6: Verify ManagedClusters<br/>Are Connected]
    K --> L[Step 7: Reset Auto-Import Strategy<br/>to Default if Set]
    L --> M[Step 8: Restart Observatorium API<br/>Gateway Pods]
    M --> N[Step 9: Verify Observability Pods<br/>Are Running]
    N --> O[Step 10: Verify Metrics Collection]
    O --> P{Keeping old primary<br/>as secondary?}
    P -->|Yes| Q[Optional: Disable Observability Permanently<br/>on Old Hub]
    P -->|No| R[Step 11: Enable BackupSchedule<br/>on New Active Hub]
    Q --> R
    R --> S[Step 12: Verify All Four Backup Schedules]
    S --> T[Step 13: Inform Stakeholders]
    T --> U{Decommission<br/>old primary?}
    U -->|Yes| V[Step 14: Decommission<br/>Old Primary Hub]
    U -->|No| W[Complete: Keep Old Hub<br/>as Secondary]
    V --> W
```

---

## Common Prerequisites

### Required for Both Methods

- ✅ Most recent backup completed successfully and accessible (shared S3/object storage)
- ✅ Secondary hub ACM version matches the primary hub
- ✅ OADP operator installed and DataProtectionApplication configured on both hubs
- ✅ Both hubs can access the same backup storage backend
- ✅ Required operators/addons mirrored on secondary hub
- ✅ Network connectivity from managed clusters to the secondary hub
- ✅ **ALL Hive ClusterDeployments have `spec.preserveOnDelete=true` BEFORE switchover** (mandatory safety)
- ✅ Shell: commands assume bash/POSIX. On Windows use WSL/Git Bash for loops & JSONPath quoting
- ✅ GitOps and ACM Observability on secondary hub need proper secrets/configuration before switchover
  - Use external syncing mechanisms (e.g., GitOps) to ensure ArgoCD and Observability have correct access details post-switchover
  - Or label those objects with `cluster.open-cluster-management.io/backup: cluster-activation` so they are included in the activation restore
- ✅ **(ACM 2.14+)** Verify `autoImportStrategy` is set to the default `ImportOnly` unless there's a documented reason for `ImportAndSync`
  - If changed to `ImportAndSync`, ensure this is intentional and temporary (e.g., for recovery scenarios)
  - Check with: `oc get configmap import-controller-config -n multicluster-engine -o yaml` (if configmap doesn't exist, default `ImportOnly` is in use)
  - See [Customizing the automatic import strategy](https://docs.redhat.com/en/documentation/red_hat_advanced_cluster_management_for_kubernetes/2.14/html-single/clusters/index#custom-auto-import-strat) for details

### Additional Prerequisites for Method 1

- ✅ Secondary hub is already running continuous passive restore (`restore-acm-passive-sync`)
- ✅ Passive sync shows `Phase="Enabled"` and is up-to-date with recent backups

---

## Step 0: Verify Prerequisites Before Starting Switchover

> **💡 Automated Validation Available**
> 
> Use the automated pre-flight validation script to check all prerequisites:
> ```bash
> ./scripts/preflight-check.sh \
>   --primary-context <primary> \
>   --secondary-context <secondary> \
>   --method passive
> ```
> This script will verify all items below and provide a detailed report.

### Pre-Switchover Verification

- [ ] Verify the latest required Backups completed without errors. Check freshness by start time. Stop if a start time is missing.
  ```bash
  oc get backup.velero.io -n open-cluster-management-backup --context "${PRIMARY_CONTEXT:?Set the verified original primary context}" \
    -o custom-columns=NAME:.metadata.name,PHASE:.status.phase,START:.status.startTimestamp,ERRORS:.status.errors
  ```
- [ ] No Backup is in `New`, `Queued`, `ReadyToStart`, `InProgress`, `WaitingForPluginOperations` or `Finalizing`. Stop if the phase is missing or unknown.
- [ ] Confirm identical ACM versions on both hubs, including the patch level.
- [ ] Confirm OADP operator installed on both hubs
- [ ] Verify DataProtectionApplication configured on both hubs
- [ ] Check access to same S3 storage location from both hubs
- [ ] BackupStorageLocation shows "Available" on both hubs
  ```bash
  oc get backupstoragelocation.velero.io -n open-cluster-management-backup \
    -o custom-columns=NAME:.metadata.name,PHASE:.status.phase
  ```
- [ ] DataProtectionApplication reports Ready/Available
  ```bash
  oc get dataprotectionapplication.oadp.openshift.io -n open-cluster-management-backup \
    -o custom-columns=NAME:.metadata.name,CONDITION:.status.conditions[-1:].type,STATUS:.status.conditions[-1:].status
  ```
- [ ] Validate all operators from primary are installed on secondary
- [ ] Ensure network connectivity between managed clusters and new hub
- [ ] Nodes should be in ready state and cluster should be healthy
- [ ] **If using Method 1:** Verify passive sync restore is running and up-to-date on secondary hub:
  ```bash
  oc get restore.cluster.open-cluster-management.io restore-acm-passive-sync -n open-cluster-management-backup
  # Expected: Phase="Enabled", Message="Velero restores have run to completion..."
  ```
- [ ] **(ACM 2.14+)** Verify `autoImportStrategy` is default `ImportOnly` (if configmap doesn't exist, default is in use):
  ```bash
  oc get configmap import-controller-config -n multicluster-engine -o yaml 2>/dev/null || echo "ConfigMap not found - using default ImportOnly"
  ```
- [ ] Inform stakeholders of planned switchover and expected downtime

### ⚠️ MANDATORY: Set preserveOnDelete on ALL Hive ClusterDeployments

> **CRITICAL:** This MUST be done BEFORE switchover to prevent accidental cluster destruction!

**Check current status:**
```bash
oc get clusterdeployment.hive.openshift.io --all-namespaces \
  -o custom-columns=NAME:.metadata.name,NAMESPACE:.metadata.namespace,PRESERVE:.spec.preserveOnDelete
```

**For ANY ClusterDeployment showing "false" or "<none>", patch it immediately:**
```bash
# Example: Patch a single ClusterDeployment
oc patch clusterdeployment.hive.openshift.io <cluster-deployment-name> -n <namespace> \
  --type='merge' -p '{"spec":{"preserveOnDelete":true}}'

> **⚠️ Automation fail-closed behavior:** When the decommission tool cannot
> read the Hive `ClusterDeployment` API (CRD missing, API discovery failure,
> or permission denied), it **refuses to proceed** rather than assuming "no
> Hive = nothing to protect". The tool also requires explicit cluster-ID
> matches between ManagedClusters and ClusterDeployments; plausible-but-
> unverified MC↔CD relationships are treated as unverified and block
> decommission. On non-Hive clusters, run decommission with the documented
> non-Hive flow rather than expecting silent skip.

# Example: Batch update all ClusterDeployments with preserveOnDelete set to false or missing
for cd in $(oc get clusterdeployment.hive.openshift.io --all-namespaces \
  -o json | jq -r '.items[] | select(.spec.preserveOnDelete != true) | 
  "\(.metadata.namespace)/\(.metadata.name)"'); do
  namespace=$(echo "$cd" | cut -d/ -f1)
  name=$(echo "$cd" | cut -d/ -f2)
  echo "Patching ClusterDeployment $name in namespace $namespace"
  oc patch clusterdeployment.hive.openshift.io "$name" -n "$namespace" \
    --type='merge' -p '{"spec":{"preserveOnDelete":true}}'
done
```

**Verify all show "true" before proceeding with switchover.**

> **WITHOUT THIS:** Deleting ManagedClusters from old hub will DESTROY the underlying cluster infrastructure!

---

### Automation State File — Hub Identity Binding (Python CLI)

The Python CLI persists a state file per switchover (e.g.
`.state/switchover-<primary>__<secondary>.json`) so it can resume from the
last successful phase. In 2.0, the state file records each
hub's live cluster UID (the `kube-system` namespace UID) alongside its
context name.

On resume, the tool re-reads the live UIDs and **fails closed before any
mutation** if a recorded UID no longer matches the cluster behind the same
context name, if hub identities are missing for an in-progress switchover,
or if the live UID is unreadable.

Recovery:
- `--reset-state` — the context now legitimately points at a different
  cluster (e.g., you re-pointed kubeconfig). Discards the state file.
- `--force` — legacy state file without recorded UIDs. Use only after
  manually re-verifying which clusters the contexts now reach.

See `docs/operations/usage.md` "Hub identity binding on resume".

If an earlier build recorded a migration journal for a minor that 2.0 no longer
accepts, stop. Recover with the original build only while the destination is still
on the recorded minor. Otherwise inspect the Restores, schedules and cluster
placement before considering a full reset. Never edit the journal by hand.
Follow [Migration Evidence](operations/usage.md#migration-evidence).

Before switching between manual and automated recovery, review
[which Restores the automation deletes or replaces](operations/usage.md#restores-the-tool-deletes-or-replaces).
Inventory both hubs and check names, sync settings and creation times before proceeding.

---

### Optional: Pause Argo CD Auto-Sync (when GitOps manages ACM resources)

If Argo CD (or OpenShift GitOps) manages ACM resources (BackupSchedule, Restore, ManagedCluster, MCO, etc.), auto-sync can revert switchover steps. Pause auto-sync for ACM-touching Applications **before** Step 1 and resume only **after** Git/desired state has been updated for the new hub.

**Detection (preflight):**
```bash
# Bash: Argo CD detection runs automatically when CRD is found
./scripts/preflight-check.sh --primary-context <primary> --secondary-context <secondary> --method passive

# Python: validation-only (Argo CD detection is automatic)
# Set PRIMARY_CONTEXT and SECONDARY_CONTEXT to the verified hub contexts.
python acm_switchover.py --validate-only --primary-context "$PRIMARY_CONTEXT" --secondary-context "$SECONDARY_CONTEXT" --method passive --old-hub-action secondary
```

Note: GitOps marker detection is heuristic. The generic label `app.kubernetes.io/instance` is flagged as `UNRELIABLE` when present and should not be treated as a definitive GitOps signal.

**Pause (before starting switchover steps):**
- **Automated (Python)** — During primary preparation, `--argocd-manage` pauses auto-sync on ACM-touching Applications on both hubs. Run it separately from `--validate-only`.
- **Ansible:** Enable Argo CD management in the collection workflow so `argocd_manage` runs during `switchover.yml` or `restore_only.yml` before activation.

**Resume (only after Git/desired state reflects the new hub):**
- **Standalone (Python):** `python acm_switchover.py --argocd-resume-only --primary-context <p> --secondary-context <s>`
- **Ansible:** `ansible-playbook tomazb.acm_switchover.argocd_resume`

If you do not pause, GitOps may re-apply Git state and undo pause-backup, disable-auto-import, or activation changes. Do not resume until Git is updated for the new primary; otherwise Argo CD can revert the switchover.

---

## Method 1: Continuous Passive Restore (Activation Path)

> **Note on Step Numbering:** Method 1 uses sequential numbering (Step 1, 2, 3...) for the main switchover path. Method 2 uses "F" prefixed numbering (F1, F2, F3...) to distinguish its full-restore approach from the continuous passive restore path.

### Step 1: Pause BackupSchedule on Primary Hub

Pause the BackupSchedule resources on the current primary hub to prevent new backups during switchover.

Look up exactly one BackupSchedule on the original primary. Stop if the
lookup fails. Confirm the name and record the spec, including `veleroSchedule`
and `veleroTtl`, for Step 11.

```bash
set -o pipefail
PRIMARY_SCHEDULE=$(oc get backupschedule.cluster.open-cluster-management.io -n open-cluster-management-backup \
  --context "${PRIMARY_CONTEXT:?Set the verified original primary context}" -o json |
  jq -er '.items | if type == "array" and length == 1 then
    .[0].metadata.name | select(type == "string" and length > 0)
    else error("Expected exactly one BackupSchedule") end') &&
oc get backupschedule.cluster.open-cluster-management.io "${PRIMARY_SCHEDULE:?Check the original schedule}" \
  -n open-cluster-management-backup --context "${PRIMARY_CONTEXT:?Set the verified original primary context}" -o yaml
```

Pause that schedule in place. Require `true` from the read-back and check for
Backups still running. Wait for them to finish before proceeding.

```bash
oc patch backupschedule.cluster.open-cluster-management.io "${PRIMARY_SCHEDULE:?Verify the schedule name}" \
  -n open-cluster-management-backup --context "${PRIMARY_CONTEXT:?Set the verified original primary context}" \
  --type=merge -p '{"spec":{"paused":true}}' &&
oc get backupschedule.cluster.open-cluster-management.io "${PRIMARY_SCHEDULE:?Verify the schedule name}" \
  -n open-cluster-management-backup --context "${PRIMARY_CONTEXT:?Set the verified original primary context}" -o json |
  jq -e '.spec.paused == true'
```

```bash
oc get backup.velero.io -n open-cluster-management-backup --context "${PRIMARY_CONTEXT:?Set the verified original primary context}" \
  -o custom-columns=NAME:.metadata.name,PHASE:.status.phase,START:.status.startTimestamp,ERRORS:.status.errors
```

No Backup is in `New`, `Queued`, `ReadyToStart`, `InProgress`, `WaitingForPluginOperations` or `Finalizing`. Stop if the phase is missing or unknown.

---

### Step 2: Prevent Auto-Import on Primary Hub

Add the `disable-auto-import` annotation to ALL ManagedCluster objects on the primary hub. This ensures the old hub won't try to recover clusters after they move to the new hub.

**Single cluster:**
```bash
oc annotate managedcluster.cluster.open-cluster-management.io <managed-cluster-name> \
  import.open-cluster-management.io/disable-auto-import=''
```

**Batch command (all except local-cluster):**
```bash
for cluster in $(oc get managedcluster.cluster.open-cluster-management.io -o name | grep -v local-cluster); do
  oc annotate $cluster import.open-cluster-management.io/disable-auto-import=''
done
```

**Verify:**
```bash
oc get managedcluster.cluster.open-cluster-management.io \
  -o custom-columns=NAME:.metadata.name,DISABLE-IMPORT:.metadata.annotations.import\\.open-cluster-management\\.io/disable-auto-import
```

---

### Step 3: Shut Down Thanos Compactor on Primary Hub

Stop the Thanos compactor to prevent write conflicts on shared object storage while the secondary hub is being activated.

> **Defaults (RHACM 2.3–2.14):** `observability-thanos-compact` runs as a StatefulSet with **1** replica by default, and `observability-observatorium-api` runs as a Deployment with **2** replicas for high availability.
>
> **IMPORTANT:** Scaling these components down is a **temporary mitigation during the active switchover window only**. The MCO operator will **automatically revert replica counts back to defaults within minutes**, making manual scaling unreliable for anything beyond the immediate switchover. For any hub that will remain as a secondary, Observability must be disabled by **deleting the `MultiClusterObservability` (MCO) object** on that hub. See [Optional: Disable Observability Permanently on Old Secondary Hub](#optional-disable-observability-permanently-on-old-secondary-hub-non-decommission-case). The MCO object is included in ACM backups and will be restored correctly when that hub is promoted again during a future switchover.

```bash
oc scale statefulset observability-thanos-compact \
  -n open-cluster-management-observability --replicas=0
```

**Verify compactor is stopped:**
```bash
oc get pods -n open-cluster-management-observability -l app.kubernetes.io/name=thanos-compact \
  --field-selector=status.phase=Running --no-headers 2>/dev/null | wc -l
# Should return: 0
```

> **Automation note (2.0)** — When scaling Thanos via the Python
> CLI or the Ansible collection, the scale-down is followed by **bounded
> polling** until the rollout is stable (no Running compact pods within
> the configured timeout budget). A normal polling delay is expected;
> only a timeout raises a clear error. Do not interpret a brief polling
> wait as a hang.

**Optional (to avoid write contention): Pause Observatorium API on OLD hub during the switchover window. Re-enable both only if you roll/switch back.**
```bash
oc scale deployment observability-observatorium-api \
  -n open-cluster-management-observability --replicas=0
```

---

### Step 4: Verify Latest Passive Restore on Secondary Hub

Before activation, ensure the secondary hub has received and restored the latest backup data from the primary hub.

> **💡 Tip:** If your passive restore has a different name, discover it with:
> ```bash
> oc get restore.cluster.open-cluster-management.io -n open-cluster-management-backup
> ```
> Look for a restore with `syncRestoreWithNewBackups: true` in its spec.

> **⚠️ Hard requirement (automation):** The Python CLI and the Ansible
> collection require a passive Restore whose `spec.syncRestoreWithNewBackups`
> is `true`. The legacy name-based fallback to `restore-acm-passive-sync` was
> removed: preflight and activation **fail closed** if no sync-enabled
> passive Restore is found, regardless of the resource name. If you run a
> custom-named passive Restore, ensure the spec flag is set; the tool
> discovers it by spec, not by name.
>
> **Benign `FinishedWithErrors` rule:** before activation, the automation
> treats the passive sync Restore as ready in `FinishedWithErrors` only when
> every message matches the exact pattern `ManagedCluster <name> already
> available`. The activation completion proof never accepts
> `FinishedWithErrors`: the activated Restore must reach `Finished` (a patched
> passive sync Restore may also be `Enabled`) and every required Velero child
> Restore must be `Completed`.

**On SECONDARY HUB, verify passive sync status:**
```bash
oc get restore.cluster.open-cluster-management.io restore-acm-passive-sync -n open-cluster-management-backup
```

**Expected output:**
```
NAME                        PHASE     MESSAGE
restore-acm-passive-sync    Enabled   Velero restores have run to completion, restore will continue to sync with new backups
```

**Check the Velero child Restores used by passive sync (restore name, `spec.backupName`, and phase):**
```bash
(
  set -o pipefail
  names=$(oc get restore.cluster.open-cluster-management.io restore-acm-passive-sync \
    -n open-cluster-management-backup --context "${SECONDARY_CONTEXT:?Set the verified destination context}" -o json |
    jq -er '[
      ["credentials", (.status.veleroCredentialsRestoreName // "")],
      ["resources", (.status.veleroResourcesRestoreName // "")],
      ["generic-resources", (.status.veleroGenericResourcesRestoreName // "")]
    ][] | if (.[1] | type) == "string" then @tsv else error("Malformed restore status") end') || exit 1
  printf '%s\n' "$names" | while IFS=$'\t' read -r kind rname; do
    if [ -z "$rname" ]; then
      printf '%s\tNONE\tNONE\tNONE\n' "$kind"
    else
      oc get restore.velero.io "$rname" -n open-cluster-management-backup --context "$SECONDARY_CONTEXT" -o json |
        jq -er --arg k "$kind" '[ $k, .metadata.name, (.spec.backupName // "MISSING_BACKUP"), (.status.phase // "UNKNOWN") ] | @tsv' || exit 1
    fi
  done
)
```

**Verify each child Restore's `spec.backupName` and `Completed` phase match recent backups from primary:**
```bash
set -o pipefail
oc get backup.velero.io -n open-cluster-management-backup --context "${PRIMARY_CONTEXT:?Set the verified original primary context}" -o json |
  jq -er '
    .items | group_by(.metadata.labels["velero.io/schedule-name"])[] |
    sort_by(.status.startTimestamp // .metadata.creationTimestamp)[] |
    [(.metadata.labels["velero.io/schedule-name"] // "NO_SCHEDULE"), .metadata.name,
     (.status.startTimestamp // "NOT_STARTED"), (.status.phase // "UNKNOWN"),
     (.metadata.labels["cluster.open-cluster-management.io/backup-cluster"] // "UNKNOWN_HUB")] | @tsv'
```

> Compare each child Restore's `spec.backupName` and `Completed` phase above with the latest **started**, `Completed` Backup in each required passive-sync schedule (`acm-credentials-schedule`, `acm-resources-schedule`, and `acm-resources-generic-schedule`). Stop on lag, any `NONE` or non-`Completed` child Restore for a required schedule, missing or tied latest results, incomplete Backups, or any `NOT_STARTED` row. Creation time only positions unstarted rows. A synchronized old Backup can have a new creation time.

#### ACM 2.14+: Immediate Import Annotation for ManagedClusters

Starting with ACM 2.14, the default `autoImportStrategy` is `ImportOnly`. With `ImportOnly`, a `ManagedCluster` that is already known by the hub will **not** be automatically re‑imported after a restore. This behavior is intentional for uncontrolled DR scenarios (for example, when a primary hub comes back unexpectedly after clusters have moved to another hub), but it can be problematic for **planned** failovers or simulations where you expect clusters to be re‑imported.

Before triggering activation or a full restore on the destination hub **when the import strategy is `ImportOnly`** (ConfigMap `import-controller-config` is missing or has `autoImportStrategy: ImportOnly`), add the `immediate-import` annotation to all non‑local `ManagedCluster` objects on that hub:

```bash
# On the destination hub, when autoImportStrategy is ImportOnly
oc get configmap import-controller-config -n multicluster-engine -o yaml 2>/dev/null || echo "ConfigMap not found - using default ImportOnly"

for mc in $(oc get managedcluster.cluster.open-cluster-management.io \
  -o name | grep -v local-cluster); do
  oc annotate "$mc" import.open-cluster-management.io/immediate-import='' --overwrite
done
```

**Behavior details:**

- The annotation **must be present with an empty value** (`''`) in order to trigger the auto‑import process under `ImportOnly`.
- When auto‑import completes successfully, the controller sets the annotation value to `Completed`.
- An annotation with a non‑empty value (such as `Completed`) will **not** trigger another auto‑import attempt. If you need to re‑trigger (for example, during an automated switchover run), clear the annotation and re‑apply it with an empty value; the automation does this automatically.

> **Relationship to Step 4b (ImportAndSync):** For ACM 2.14+, using the per‑cluster `immediate-import` annotation under the default `ImportOnly` strategy is often preferable to flipping the global strategy to `ImportAndSync`. Use the `ImportAndSync` override from [Step 4b](#step-4b-set-auto-import-strategy-to-importandsync-acm-214-with-existing-clusters) only when you intentionally require continuous re‑application from the hub you are promoting and plan to remove the ConfigMap again in [Step 7](#step-7-reset-auto-import-strategy-to-default-acm-214-if-set-on-new-primary-hub).

---

### Step 4b: Set Auto-Import Strategy to ImportAndSync (ACM 2.14+ with Existing Clusters)

> **Perform this step on your destination hub if it has any non-local-cluster managed clusters and if you plan to switch back to the primary hub in the future.**
>
> **NOTE:** Starting with ACM 2.14, the auto-import strategy was changed to `ImportOnly`. With this option, once a managed cluster joins the hub, the import-controller stops applying the manifests and auto-import operations are skipped. This change was introduced to support situations when the primary hub goes down uncontrolled and comes back again after the clusters have moved to another hub—the default strategy prevents the primary hub from trying to recover the managed clusters. What this means for you is that after the restore of managed clusters to the new hub, those clusters will be imported once but will not be continuously synced unless you change the strategy to `ImportAndSync`.

**On the destination hub**, update the import strategy to `ImportAndSync` by creating this ConfigMap:

```yaml
apiVersion: v1
kind: ConfigMap
metadata:
  name: import-controller-config
  namespace: multicluster-engine
data:
  autoImportStrategy: ImportAndSync
```

**Apply the ConfigMap:**
```bash
oc apply -f - <<EOF
apiVersion: v1
kind: ConfigMap
metadata:
  name: import-controller-config
  namespace: multicluster-engine
data:
  autoImportStrategy: ImportAndSync
EOF
```

**Verify:**
```bash
oc get configmap import-controller-config -n multicluster-engine -o yaml
```

> **Cross-reference:** This ConfigMap will be removed in [Step 7](#step-7-reset-auto-import-strategy-to-default-acm-214-if-set-on-new-primary-hub) after activation to restore the default `ImportOnly` behavior.
>
> Clarification: The ConfigMap affects only the hub where you create it. Use `ImportAndSync` only when you intentionally need continuous re-application on the hub you are promoting (typically for temporary switchback scenarios), and remove it after activation (see Step 7). If the ConfigMap does not exist, the hub uses the default `ImportOnly` behavior.
> **IMPORTANT:** Do not perform this step if your destination hub has no existing managed clusters, as it is unnecessary.

---

### Step 5: Activate Managed Clusters on Secondary Hub

> **CRITICAL:** Since you're using continuous passive restore, you must either DELETE the existing `restore-acm-passive-sync` and create an activation restore, OR patch the existing restore to trigger activation.

**CHOOSE ONE OF THE FOLLOWING OPTIONS:** Option A is preferred.

#### Option A: Patch Existing Restore *(Simpler - In-place activation)*

Activate by patching `veleroManagedClustersBackupName` to `'latest'`:

```bash
oc patch restore.cluster.open-cluster-management.io restore-acm-passive-sync \
  -n open-cluster-management-backup \
  --type='merge' \
  -p '{"spec":{"veleroManagedClustersBackupName":"latest"}}'
```

**Monitor status:**
```bash
# Watch for transition to Finished state
oc get restore.cluster.open-cluster-management.io restore-acm-passive-sync -n open-cluster-management-backup -w
```

**Expected output:**
```
NAME                       PHASE      MESSAGE
restore-acm-passive-sync   Finished   All Velero restores have run successfully
```

**Verify activation completed:**
```bash
oc describe restore.cluster.open-cluster-management.io restore-acm-passive-sync -n open-cluster-management-backup
```

> **NOTE:** When `veleroManagedClustersBackupName` changes to `'latest'`, managed clusters are activated and the restore transitions to "Finished" status. The continuous sync (`syncRestoreWithNewBackups`) is automatically disabled upon activation.

#### Option B: Delete & Create Activation Restore

**Step 5a:** Verify current passive sync restore status:
```bash
oc get restore.cluster.open-cluster-management.io restore-acm-passive-sync -n open-cluster-management-backup
```

**Step 5b:** Delete the existing passive sync restore:
```bash
oc delete restore.cluster.open-cluster-management.io restore-acm-passive-sync -n open-cluster-management-backup
```

> **Important:** Wait until the restore is fully deleted before creating the activation restore.
> The ACM restore controller can briefly treat the deleted restore as still "active" and reject a new restore.

```bash
until ! oc get restore.cluster.open-cluster-management.io restore-acm-passive-sync \
  -n open-cluster-management-backup >/dev/null 2>&1; do
  echo "Waiting for restore deletion to propagate..."
  sleep 2
done
```

**Step 5c:** Create activation restore manifest (`restore-acm-activate.yaml`):
```yaml
apiVersion: cluster.open-cluster-management.io/v1beta1
kind: Restore
metadata:
  name: restore-acm-activate
  namespace: open-cluster-management-backup
spec:
  cleanupBeforeRestore: CleanupRestored
  veleroManagedClustersBackupName: latest  # This activates managed clusters
  veleroCredentialsBackupName: skip        # Already restored by passive sync
  veleroResourcesBackupName: skip          # Already restored by passive sync
```

**Step 5d:** Apply the activation restore:
```bash
oc apply -f restore-acm-activate.yaml
```

**Step 5e:** Monitor activation progress:
```bash
# Watch restore status (Ctrl+C to exit)
oc get restore.cluster.open-cluster-management.io restore-acm-activate -n open-cluster-management-backup -w

# Check for completion
oc get restore.cluster.open-cluster-management.io restore-acm-activate -n open-cluster-management-backup
# Expected: Phase should transition to "Finished"

# If Phase=FinishedWithErrors, the controller may still see the old restore as active.
# Ensure the passive restore is fully deleted, then re-create restore-acm-activate.
# Note: the automation refuses a restore-acm-activate it did not record creating and records
# concrete Backup names; finish a manual activation manually, or delete the manually created
# restore-acm-activate and then start a fresh run with --reset-state.

# Check for any errors
oc describe restore.cluster.open-cluster-management.io restore-acm-activate -n open-cluster-management-backup
# Review Events section for any issues
```

---

## Method 2: One-Time Full Restore (No Prior Passive Sync)

Use when passive sync was NOT running. If the primary hub is still accessible, you may still perform steps 1–3 on the primary (pause backups, disable auto-import, stop Thanos compactor) as pre-restore safety measures.

### F1. (Optional, primary reachable) Pause BackupSchedule on primary hub
Use the patch and verification steps in Step 1. Keep the BackupSchedule in place.

### F2. (Optional) Prevent auto-import on primary hub
Same as [Step 2](#step-2-prevent-auto-import-on-primary-hub)

### F3. (Optional) Shut down Thanos compactor on primary hub
Same as [Step 3](#step-3-shut-down-thanos-compactor-on-primary-hub)

### F4. (Optional) Set Auto-Import Strategy to ImportAndSync on destination hub (ACM 2.14+)
Same as [Step 4b](#step-4b-set-auto-import-strategy-to-importandsync-acm-214-with-existing-clusters)

### F5. Create full restore on SECONDARY hub

Create `restore-acm-full.yaml`:
```yaml
apiVersion: cluster.open-cluster-management.io/v1beta1
kind: Restore
metadata:
  name: restore-acm-full
  namespace: open-cluster-management-backup
spec:
  cleanupBeforeRestore: CleanupRestored
  veleroManagedClustersBackupName: latest
  veleroCredentialsBackupName: latest
  veleroResourcesBackupName: latest
```

**Apply & monitor:**
```bash
oc apply -f restore-acm-full.yaml
oc get restore.cluster.open-cluster-management.io restore-acm-full -n open-cluster-management-backup -w
oc describe restore.cluster.open-cluster-management.io restore-acm-full -n open-cluster-management-backup
```

**Proceed ONLY when `Phase=Finished`.**

> **Note:** the automation refuses a `restore-acm-full` it did not record creating and records
> concrete Backup names instead of `latest`; finish a manual full restore manually, or delete
> the manually created `restore-acm-full` and then start a fresh run with `--reset-state`.

### F6. Continue with POST-ACTIVATION COMMON STEPS below

---

## Post-Activation Common Steps (Applies to Both Methods)

### Step 6: Verify ManagedClusters Are Connected

After the Restore finishes, confirm `SECONDARY_CONTEXT` still points to the
destination. Leave protection on the demoted hub. Even an empty
`disable-auto-import` annotation blocks `immediate-import`. List blocked clusters.

```bash
set -o pipefail
oc get managedcluster.cluster.open-cluster-management.io \
  --context "${SECONDARY_CONTEXT:?Set the verified destination context}" -o json |
  jq -e '[.items[] | select(.metadata.name != "local-cluster")
    | select((.metadata.annotations // {}) | has("import.open-cluster-management.io/disable-auto-import"))
    | .metadata.name]'
```

An empty array means no blocks. Stop on any error or uncertain placement.
For each non-local cluster that belongs here and still needs import, set
`CLUSTER_NAME` to its verified name. **Only for a listed, confirmed stale
block**, remove the annotation. Never clear an intentional block.

```bash
oc annotate managedcluster.cluster.open-cluster-management.io "${CLUSTER_NAME:?Verify the non-local cluster}" \
  --context "${SECONDARY_CONTEXT:?Set the verified destination context}" \
  import.open-cluster-management.io/disable-auto-import-
```

Read back the cluster even if no removal was necessary. Require `true`.

```bash
oc get managedcluster.cluster.open-cluster-management.io "${CLUSTER_NAME:?Verify the non-local cluster}" \
  --context "${SECONDARY_CONTEXT:?Set the verified destination context}" -o json |
  jq -e --arg name "$CLUSTER_NAME" '.metadata.name == $name and $name != "local-cluster" and
    ((.metadata.annotations // {}) | has("import.open-cluster-management.io/disable-auto-import") | not)'
```

Only under `ImportOnly`, for a cluster this destination previously imported
(`ManagedClusterImportSucceeded=True`) that still needs to reconnect, reapply
the empty value after this check. Restore can remove a pre-activation annotation.
Verify availability and join status below before continuing.

```bash
oc annotate managedcluster.cluster.open-cluster-management.io "${CLUSTER_NAME:?Verify the non-local cluster}" \
  --context "${SECONDARY_CONTEXT:?Set the verified destination context}" \
  import.open-cluster-management.io/immediate-import='' --overwrite
```

After activation completes, verify that ManagedClusters are connecting to the new hub.

**Check ManagedCluster status:**
```bash
oc get --context "${SECONDARY_CONTEXT:?Set the verified destination context}" managedcluster.cluster.open-cluster-management.io \
  -o custom-columns='NAME:.metadata.name,AVAILABLE:.status.conditions[?(@.type=="ManagedClusterConditionAvailable")].status'
```

**Check for clusters in Pending Import state:**
```bash
oc get --context "${SECONDARY_CONTEXT:?Set the verified destination context}" managedcluster.cluster.open-cluster-management.io | grep "Pending Import"
# Hive-provisioned clusters should auto-connect
# Manually imported clusters may require reimport
```

**For clusters stuck in Pending Import (if any):**
```bash
# The auto-import mechanism should handle this automatically
# If issues persist after 10-15 minutes, check cluster import secrets:
oc get --context "${SECONDARY_CONTEXT:?Set the verified destination context}" secrets -n "${CLUSTER_NAMESPACE:?Set the verified cluster namespace}" | grep import
```

**Verify cluster join status:**
```bash
oc get --context "${SECONDARY_CONTEXT:?Set the verified destination context}" managedcluster.cluster.open-cluster-management.io \
  -o custom-columns='NAME:.metadata.name,JOINED:.status.conditions[?(@.type=="ManagedClusterJoined")].status'
```

**All clusters should show `AVAILABLE=True` and `JOINED=True` within 5-10 minutes.**

> **Tip (future switchovers):** After you have verified that all clusters are `AVAILABLE=True` on the new hub and that **all Hive ClusterDeployments have `preserveOnDelete=true`**, any stale `ManagedCluster` objects that remain in `Unknown` state on the old hub can later be safely deleted. Cleaning up these `Unknown` entries on the old/secondary hub reduces noise and makes future switchovers or simulated failovers less painful.

---

### Step 7: Reset Auto-Import Strategy to Default (ACM 2.14+) if set on New Primary Hub

After a successful restore with managed clusters properly attached, check if the `import-controller-config` ConfigMap exists on this hub. If this hub previously had `ImportAndSync` set (for example from a prior Step 4b), remove it to restore the default `ImportOnly` behavior:

**On the NEW PRIMARY hub**, check and remove the ConfigMap if present:
```bash
# Check if ConfigMap exists
oc get configmap import-controller-config -n multicluster-engine 2>/dev/null

# If it exists, remove it to restore default ImportOnly behavior
oc delete configmap import-controller-config -n multicluster-engine --ignore-not-found
```

> **NOTE:** This step removes the ConfigMap created in [Step 4b](#step-4b-set-auto-import-strategy-to-importandsync-acm-214-with-existing-clusters) and prevents unintended continuous sync from this hub in the future. Only perform it if you previously set `ImportAndSync` on this hub. If the ConfigMap is absent, the default `ImportOnly` is already in effect.

---

### Step 8: Restart Observatorium API Gateway Pods

> If you use Observability, restart the Observatorium API gateway after restore on every supported version. Verify metrics collection afterwards.

The Observatorium API gateway pods contain stale tenant data after restore because Kubernetes doesn't automatically refresh mounted ConfigMaps. This causes metrics to be rejected and Grafana dashboards to show no data.

```bash
oc rollout restart deployment observability-observatorium-api \
  -n open-cluster-management-observability
```

**Verify pods are restarting:**
```bash
oc get pods -n open-cluster-management-observability | grep observatorium-api
```

**Wait for pods to be Ready (1/1):**
```bash
oc wait --for=condition=Ready pod \
  -l app.kubernetes.io/name=observatorium-api \
  -n open-cluster-management-observability --timeout=5m
```

> **IMPORTANT:** After this restart, wait 5-10 minutes for metrics collection to resume and data to start appearing in Grafana dashboards.

---

### Step 9: Verify Observability Pods Are Running

Check all Observability components are deployed and running:

```bash
oc get pods -n open-cluster-management-observability
```

**Expected pods (all should be Running/Ready):**
- `observability-alertmanager-*`
- `observability-grafana-*`
- `observability-observatorium-api-*`
- `observability-observatorium-operator-*`
- `observability-rbac-query-proxy-*`
- `observability-thanos-compact-*`
- `observability-thanos-query-*`
- `observability-thanos-query-frontend-*`
- `observability-thanos-receive-default-*`
- `observability-thanos-rule-*`
- `observability-thanos-store-shard-*`

**Check for any pods in Error or CrashLoopBackOff state:**
```bash
oc get pods -n open-cluster-management-observability | grep -v Running | grep -v Completed
```

---

### Step 10: Verify Metrics Collection from Managed Clusters

Validate that metrics are flowing from managed clusters to the new hub.

**Access Grafana:**
```bash
# From ACM console, navigate to: Overview > Grafana
# Or get Grafana route:
oc get route grafana -n open-cluster-management-observability -o jsonpath='{.spec.host}'
# If route name differs in your ACM version, list all routes and find grafana:
# oc get routes -n open-cluster-management-observability
```

**In Grafana:**
1. Navigate to "ACM - Clusters Overview" dashboard
2. Verify data is visible for all expected clusters
3. Check that metrics are recent (within last 5 minutes)
4. Verify multiple cluster metrics are populating

**Query metrics from OpenShift console (alternative verification):**
- Navigate to: **Observe > Metrics**
- Query: `acm_managed_cluster_info`
- Should show entries for all managed clusters

**SUCCESS CRITERIA:** Recent metrics (within 5-10 minutes) are visible for all expected managed clusters in Grafana dashboards.

**TROUBLESHOOTING:** If no metrics appear after 10 minutes:
- Verify observatorium-api pods were restarted (Step 8)
- Check metrics-collector pods on managed clusters are running
- Verify network connectivity from managed clusters to hub

---

### Optional: Disable Observability Permanently on Old Secondary Hub (Non-Decommission Case)

If you keep the old primary hub as a warm secondary/DR hub (that is, you **do not** decommission it immediately), Observability on that hub must be fully disabled to avoid dual writers and split‑brain scenarios:

- **Coordinate with GitOps first:** If GitOps manages the `MultiClusterObservability` (MCO) resource, pause or adjust it so that it does **not** continuously recreate the MCO object on the now‑secondary hub.
- **Delete the MCO resource on the secondary hub:**
  ```bash
  # On the OLD/secondary hub
  oc get multiclusterobservability.observability.open-cluster-management.io -A \
    --context "${PRIMARY_CONTEXT:?Set the verified old primary context}"

  oc delete multiclusterobservability.observability.open-cluster-management.io observability \
    --context "${PRIMARY_CONTEXT:?Set the verified old primary context}"

  # Wait for Observability pods to terminate (may take 2-5 minutes):
  oc get pods -n open-cluster-management-observability \
    --context "${PRIMARY_CONTEXT:?Set the verified old primary context}"
  ```
- **Verify no Observability pods remain:**
  ```bash
  oc get pods -n open-cluster-management-observability \
    --context "${PRIMARY_CONTEXT:?Set the verified old primary context}"
  # Should show: No resources found (or only terminating pods)
  ```

> **Behavior note:** The `MultiClusterObservability` object is part of the ACM backup/restore set. Deleting it on the secondary hub is safe for long‑lived secondary scenarios because it will be restored correctly during a future switchover when that hub is promoted again.
>
> **If Observability pods are still running** in `open-cluster-management-observability` after the MCO object has been deleted (and GitOps is not recreating it), this indicates a product bug. Capture details and open a case with Red Hat support.

---

### Step 11: Enable BackupSchedule on New Active Hub

Now that the secondary hub is the active primary, enable the BackupSchedule to resume regular backups.

Keep `SECONDARY_CONTEXT` bound to the destination throughout. Verify the old
hub is paused or fenced. Stop if both hubs could write. Inspect the destination.

```bash
oc get backupschedule.cluster.open-cluster-management.io -n open-cluster-management-backup \
  --context "${SECONDARY_CONTEXT:?Set the verified destination context}" -o yaml
```

Stop on a read error or multiple schedules. Compare the name, cadence
(`veleroSchedule`), retention (`veleroTtl`) and other settings with the original
plan. Choose **one** path. Record `ENABLED_AT` in UTC with the change record.
Never reset this time when retrying verification.

**One paused schedule.** Verify its name and settings, then unpause it.
If already active, establish the actual enablement time from reliable records
and skip both writes. Stop if that time is unknown.

```bash
set -o pipefail
DESTINATION_SCHEDULE=$(oc get backupschedule.cluster.open-cluster-management.io -n open-cluster-management-backup \
  --context "${SECONDARY_CONTEXT:?Set the verified destination context}" -o json |
  jq -er '.items | if type == "array" and length == 1 then
    .[0].metadata.name | select(type == "string" and length > 0)
    else error("Expected exactly one BackupSchedule") end') &&
ENABLED_AT=$(date -u +%Y-%m-%dT%H:%M:%SZ) &&
echo "$ENABLED_AT" &&
oc patch backupschedule.cluster.open-cluster-management.io "${DESTINATION_SCHEDULE:?Verify the schedule name}" \
  -n open-cluster-management-backup --context "${SECONDARY_CONTEXT:?Set the verified destination context}" \
  --type=merge -p '{"spec":{"paused":false}}' &&
oc get backupschedule.cluster.open-cluster-management.io "${DESTINATION_SCHEDULE:?Verify the schedule name}" \
  -n open-cluster-management-backup --context "${SECONDARY_CONTEXT:?Set the verified destination context}" -o json |
  jq -e '(.spec | type == "object") and (.spec | (has("paused") | not) or .paused == false)'
```

**Successful lookup with no schedule.** Prepare `backupschedule.yaml` from
the approved original settings. Copy cadence, retention and other applicable
spec fields. Omit server metadata and status, and leave the new schedule
unpaused. The example values below are illustrative.

```yaml
apiVersion: cluster.open-cluster-management.io/v1beta1
kind: BackupSchedule
metadata:
  name: schedule-rhacm
  namespace: open-cluster-management-backup
spec:
  # Schedule in cron format (this example: every 4 hours)
  veleroSchedule: "0 */4 * * *"
  
  # Retention policy - keep backups for 7 days
  veleroTtl: 168h
  
  # Use a managed service account for backup operations
  useManagedServiceAccount: true
```

Only on the creation path, check the manifest name and namespace first.

```bash
ENABLED_AT=$(date -u +%Y-%m-%dT%H:%M:%SZ) &&
echo "$ENABLED_AT" &&
oc create -f backupschedule.yaml -n open-cluster-management-backup \
  --context "${SECONDARY_CONTEXT:?Set the verified destination context}"
```

**Both paths.** Confirm the single name matches the intended schedule and
the schedule is enabled (unpaused, with no collision or error). Stop on a failed or ambiguous lookup.
If PHASE is `BackupCollision`, follow
[BackupSchedule collision repair](operations/usage.md#backupschedule-collision-repair).

```bash
set -o pipefail
DESTINATION_SCHEDULE=$(oc get backupschedule.cluster.open-cluster-management.io -n open-cluster-management-backup \
  --context "${SECONDARY_CONTEXT:?Set the verified destination context}" -o json |
  jq -er '.items | if type == "array" and length == 1 then
    .[0].metadata.name | select(type == "string" and length > 0)
    else error("Expected exactly one BackupSchedule") end') &&
oc get backupschedule.cluster.open-cluster-management.io "${DESTINATION_SCHEDULE:?Verify the destination schedule}" \
  -n open-cluster-management-backup --context "${SECONDARY_CONTEXT:?Set the verified destination context}" \
  -o custom-columns=NAME:.metadata.name,PAUSED:.spec.paused,PHASE:.status.phase,CADENCE:.spec.veleroSchedule
```

Check after 5–10 minutes. If a scheduled run is pending, recheck up to one
schedule interval plus 10 minutes from enablement. Stop at that deadline if
any required result is missing or incomplete. Stop immediately on read errors,
failed runs or uncertain provenance.

```bash
set -o pipefail
oc get backup.velero.io -n open-cluster-management-backup --context "${SECONDARY_CONTEXT:?Set the verified destination context}" -o json |
  jq -er '
    .items | group_by(.metadata.labels["velero.io/schedule-name"])[] |
    sort_by(.status.startTimestamp // .metadata.creationTimestamp)[] |
    [(.metadata.labels["velero.io/schedule-name"] // "NO_SCHEDULE"), .metadata.name,
     (.status.startTimestamp // "NOT_STARTED"), (.status.phase // "UNKNOWN"),
     (.metadata.labels["cluster.open-cluster-management.io/backup-cluster"] // "UNKNOWN_HUB")] | @tsv'
```

Columns show schedule, Backup name, start, phase and source hub label.
Velero can sync an old Backup with a new creation time. Creation time only
positions unstarted rows. Confirm the new hub produced each required Backup
by comparing the source hub label with this hub's cluster ID, as shown in
[Step 12](#step-12-verify-backup-integrity).
Investigate missing or conflicting evidence.

> **⚠️ CRITICAL - OLD HUB THANOS/OBSERVATORIUM GUIDANCE:**
>
> **DO NOT re-enable Thanos Compactor or Observatorium API on the old hub after switchover!**
>
> Both hubs share the same object storage backend. Re-enabling these components on the old hub while the new hub is active will cause:
> - **Data corruption** - Two Thanos Compactors writing to the same storage
> - **Write conflicts** - Both hubs attempting to manage the same metrics data
> - **Split-brain scenarios** - Inconsistent state between hubs
>
> **Correct sequence for re-enablement:**
> 1. **Only re-enable when switching back** to that hub as the primary
> 2. **Before re-enabling:** Shut down Thanos Compactor on the current active hub (Step 3)
> 3. **Then perform restore** on the target hub to make it the new primary
> 4. **Only after restore completes:** Re-enable Thanos Compactor and Observatorium API on the newly activated hub
>
> **Scaling is not durable:** The MCO operator will **re-scale Thanos and Observatorium back to defaults within minutes**. If you are keeping the old hub as a long-lived secondary, you **must** delete the MCO object — see [Optional: Disable Observability Permanently on Old Secondary Hub](#optional-disable-observability-permanently-on-old-secondary-hub-non-decommission-case). If you are **decommissioning** the old hub (Step 14), the components will be removed during decommissioning.
>
> **For rollback scenarios:** See the [Rollback Procedure](#rollback-procedure-if-needed) which includes the correct sequence for re-enabling components.

---
### Step 12: Verify Backup Integrity

One ACM BackupSchedule produces several Velero schedules. Before manual
decommissioning, require **all four data schedules** listed below. A successful
automated continuity check alone is insufficient. Neither
`acm-validation-policy-schedule` nor an unrelated or on-demand Backup counts.

Use the original `ENABLED_AT` from Step 11. Set `INTERVAL_MINUTES` to the
verified interval in whole minutes for this run, based on the configured
cadence. Stop if the interval or clock is uncertain. This read-only check
selects the latest start per schedule and rejects missing, unstarted,
ambiguous, stale, future, incomplete or errored results. An omitted Velero
error count means zero. Require a start at or after enablement, no more than
10 minutes old for intervals up to 10 minutes, or one interval plus 10 minutes
old for longer intervals. Require a successful exit and four rows together.
Only then does the check record the hub as proven, which Step 14 requires.

Read the new primary's cluster ID first. ACM labels each Backup with the cluster
ID of the hub that wrote it, and Backups from the old hub also appear here. The
check rejects any other or missing ID.

```bash
DESTINATION_ID=$(oc get clusterversion version --context "${SECONDARY_CONTEXT:?Set the verified destination context}" \
  -o jsonpath='{.spec.clusterID}') && echo "${DESTINATION_ID:?Stop: no cluster ID}"
```

```bash
set -o pipefail
unset PROVEN_HUB_ID
oc get backup.velero.io -n open-cluster-management-backup \
  --context "${SECONDARY_CONTEXT:?Set the verified destination context}" -o json |
  jq -e --arg since "${ENABLED_AT:?Use the recorded UTC enablement time}" \
    --arg hub "${DESTINATION_ID:?Read the new primary cluster ID}" \
    --arg minutes "${INTERVAL_MINUTES:?Set the verified schedule interval}" '
    ($since | fromdateiso8601) as $enabled |
    ($minutes | if test("^[1-9][0-9]*$") then tonumber else error("Invalid interval") end) as $interval |
    now as $observed |
    .items as $all |
    ["acm-credentials-schedule", "acm-resources-schedule",
     "acm-resources-generic-schedule", "acm-managed-clusters-schedule"] |
    map(. as $schedule |
      [$all[] | select(.metadata.labels["velero.io/schedule-name"] == $schedule)] as $runs |
      if ($runs | length) == 0 or any($runs[]; .status.startTimestamp == null)
      then error("Missing or unstarted Backup for \($schedule)") else . end |
      ($runs | map(.status.startTimestamp | fromdateiso8601) | max) as $start |
      [$runs[] | select((.status.startTimestamp | fromdateiso8601) == $start)] |
      if length != 1 then error("Ambiguous latest Backup for \($schedule)") else .[0] end |
      if .metadata.labels["cluster.open-cluster-management.io/backup-cluster"] != $hub
      then error("Another hub wrote the latest Backup for \($schedule), or its source is missing")
      elif $start < $enabled or $start > $observed
        or $observed - $start > (if $interval <= 10 then 10 else $interval + 10 end) * 60
        or .status.phase != "Completed" or ((.status | has("errors")) and .status.errors != 0)
        or (.metadata.name | type != "string" or length == 0)
      then error("Check time, phase and errors for \($schedule)")
      else {schedule: $schedule, name: .metadata.name, start: .status.startTimestamp,
            phase: .status.phase, errors: (.status.errors // 0),
            source: .metadata.labels["cluster.open-cluster-management.io/backup-cluster"]}
      end)' &&
PROVEN_HUB_ID=$DESTINATION_ID
```

For **each of the four names**, replace the placeholder and inspect the
read-back and Velero logs for errors. Save all four results. A log line saying
that Velero synced a Backup does not show that this hub wrote it; only the source
ID checked above does. Confirm the old hub stayed paused or fenced. Stop on any
uncertainty, missing logs, error, changed result or incomplete set.

```bash
BACKUP_NAME="<verified-backup-name>"
oc get backup.velero.io "${BACKUP_NAME:?Set the verified Backup name}" \
  -n open-cluster-management-backup --context "${SECONDARY_CONTEXT:?Set the verified destination context}" \
  -o custom-columns=NAME:.metadata.name,PHASE:.status.phase,ERRORS:.status.errors,START:.status.startTimestamp &&
oc logs -n open-cluster-management-backup --context "${SECONDARY_CONTEXT:?Set the verified destination context}" \
  deployment/velero -c velero | grep -F -- "$BACKUP_NAME"
```

**If verification fails**, keep the old hub intact. Check Step 11 progress,
Velero logs, storage connectivity, authentication and capacity on the destination.
After correcting the cause, repeat the four-schedule check and log review.
A diagnostic backup cannot replace a scheduled run.

---

### Step 13: Inform Stakeholders

Notify stakeholders that:
- ✅ Switchover is complete
- ✅ New hub is: `<secondary-hub-name>`
- ✅ All managed clusters are connected and operational
- ✅ Observability is operational (Grafana dashboards showing data)
- ✅ Backup schedule is active on new hub
- ✅ Normal operations can resume

Provide new hub cluster details and any relevant access information.

> **💡 Automated Validation Available**
> 
> Use the automated post-flight validation script to verify switchover success:
> ```bash
> ./scripts/postflight-check.sh \
>   --new-hub-context <new-hub> \
>   --old-hub-context <old-hub>
> ```
> The automated checks supplement the manual four-schedule check in Step 12.

---

### Step 14: Decommission Old Primary Hub *(Optional but Recommended)*

If the old primary hub will no longer be used, remove ACM components to free resources and prevent confusion.

**Stop before Step 14.1 unless all four schedules still pass Step 12.**

> **CRITICAL WARNING:** Step 14.3 requires that ALL Hive ClusterDeployments have `spec.preserveOnDelete=true` (which should have been done in Prerequisites). Without this, deleting ManagedClusters can DESTROY your production clusters.

**Confirm which hub each context reaches.** `PRIMARY_CONTEXT` is the old hub that
you are removing. `SECONDARY_CONTEXT` is the new primary that you are keeping.
Run all of Step 12 again in this shell first, and continue only if its check
passes. It proves that `SECONDARY_CONTEXT` is the hub writing the Backups. Then
require a successful exit below and check that both addresses are the hubs you
expect. Stop otherwise. Every command below names its hub, so the current context
does not matter.

```bash
OLD_HUB_ID=$(oc get clusterversion version --context "${PRIMARY_CONTEXT:?Set the verified old primary context}" \
  -o jsonpath='{.spec.clusterID}') &&
NEW_HUB_ID=$(oc get clusterversion version --context "${SECONDARY_CONTEXT:?Set the verified destination context}" \
  -o jsonpath='{.spec.clusterID}') &&
[ -n "$OLD_HUB_ID" ] && [ "$OLD_HUB_ID" != "$NEW_HUB_ID" ] &&
[ "$NEW_HUB_ID" = "${PROVEN_HUB_ID:?Step 12 has not passed in this shell}" ] &&
OLD_HUB_API=$(oc whoami --show-server --context "$PRIMARY_CONTEXT") &&
NEW_HUB_API=$(oc whoami --show-server --context "$SECONDARY_CONTEXT") &&
[ -n "$OLD_HUB_API" ] && [ -n "$NEW_HUB_API" ] &&
printf 'Delete from: %s\nKeep:        %s\n' "$OLD_HUB_API" "$NEW_HUB_API" ||
{ echo 'STOP: do not delete anything' >&2; false; }
```

#### Step 14.1: Delete MultiClusterObservability resource

If GitOps manages this resource, pause it for the old hub first and keep it paused.

```bash
# Find MCO resource:
oc get multiclusterobservability.observability.open-cluster-management.io -A \
  --context "${PRIMARY_CONTEXT:?Set the verified old primary context}"

# Delete it:
oc delete multiclusterobservability.observability.open-cluster-management.io observability \
  --context "${PRIMARY_CONTEXT:?Set the verified old primary context}"

# Wait for Observability pods to terminate (may take 2-5 minutes):
oc get pods -n open-cluster-management-observability \
  --context "${PRIMARY_CONTEXT:?Set the verified old primary context}"
```

#### Step 14.2: Verify no Observability pods remain

```bash
oc get pods -n open-cluster-management-observability \
  --context "${PRIMARY_CONTEXT:?Set the verified old primary context}"
# Should show: No resources found (or only terminating pods)
```

#### Step 14.3: Delete ManagedClusters from old hub ⚠️ CRITICAL

**PREREQUISITE CHECK:** Verify ALL ClusterDeployments have `preserveOnDelete=true`
```bash
oc get clusterdeployment.hive.openshift.io --all-namespaces --context "${PRIMARY_CONTEXT:?Set the verified old primary context}" \
  -o custom-columns=NAME:.metadata.name,PRESERVE:.spec.preserveOnDelete
# ALL must show "true" - if any show "false" or "<none>", STOP and fix them first!
```

**SAFETY CHECK:** Verify clusters are already managed by NEW hub
```bash
# On NEW HUB:
oc get managedcluster.cluster.open-cluster-management.io \
  --context "${SECONDARY_CONTEXT:?Set the verified destination context}" \
  -o custom-columns='NAME:.metadata.name,AVAILABLE:.status.conditions[?(@.type=="ManagedClusterConditionAvailable")].status'
# All should show AVAILABLE=True on new hub before proceeding
```

**On OLD HUB, check cluster status:**
```bash
oc get managedcluster.cluster.open-cluster-management.io \
  --context "${PRIMARY_CONTEXT:?Set the verified old primary context}"
# Clusters should be in "Unknown" state since they're connected to new hub
```

**Delete ManagedClusters (keep local-cluster):**
```bash
for cluster in $(oc get managedcluster.cluster.open-cluster-management.io -o name \
  --context "${PRIMARY_CONTEXT:?Set the verified old primary context}" | grep -v local-cluster); do
  echo "Deleting $cluster"
  oc delete $cluster --context "${PRIMARY_CONTEXT:?Set the verified old primary context}"
done
```

> **IMPORTANT:** If clusters are still showing "Available" on old hub, STOP. This means they haven't fully moved to new hub. Wait and verify Step 6 succeeded.
>
> **Note (long‑lived secondary hubs):** Once this hub is acting purely as a secondary and all clusters are `AVAILABLE=True` on the new hub, it is safe—and recommended—to delete any remaining `ManagedCluster` objects that are stuck in `Unknown` state on the old hub, even if you plan to keep the old hub as a DR secondary. This cleanup reduces confusion and makes any future switchover back to this hub less painful by avoiding large numbers of stale `ManagedCluster` objects.

#### Step 14.4: Delete MultiClusterHub resource

```bash
# Find MCH resource:
oc get multiclusterhub.operator.open-cluster-management.io -A \
  --context "${PRIMARY_CONTEXT:?Set the verified old primary context}"

# Delete it:
oc delete multiclusterhub.operator.open-cluster-management.io multiclusterhub -n open-cluster-management \
  --context "${PRIMARY_CONTEXT:?Set the verified old primary context}"

# This process can take up to 20 minutes
# Monitor deletion:
oc get multiclusterhub.operator.open-cluster-management.io -A \
  --context "${PRIMARY_CONTEXT:?Set the verified old primary context}"
```

#### Step 14.5: Verify ACM instance pods are removed

```bash
oc get pods -n open-cluster-management \
  --context "${PRIMARY_CONTEXT:?Set the verified old primary context}"
# Operator pods may remain until operator is uninstalled
# Application/controller pods should be gone
```

> **Note:** This decommissioning does NOT delete backup data in object storage, which is now being used by the new hub for continued backups.

---

## Rollback Procedure (If Needed)

If issues occur during switchover and you need to rollback to the primary hub:

### 1. On SECONDARY hub (attempted new primary):

Delete or pause the activation restore:
```bash
oc delete restore.cluster.open-cluster-management.io restore-acm-activate \
  --context "${SECONDARY_CONTEXT:?Set the verified destination context}" \
  -n open-cluster-management-backup --ignore-not-found
# OR
oc delete restore.cluster.open-cluster-management.io restore-acm-passive-sync \
  --context "${SECONDARY_CONTEXT:?Set the verified destination context}" \
  -n open-cluster-management-backup --ignore-not-found
```

> **Note:** If you used METHOD 2 (one-time full restore), delete the full restore instead:
> ```bash
> oc delete restore.cluster.open-cluster-management.io restore-acm-full \
>   --context "${SECONDARY_CONTEXT:?Set the verified destination context}" \
>   -n open-cluster-management-backup --ignore-not-found
> ```
> Then continue below.

**If Observability runs on the destination, remove it before restarting anything on
the original hub.** Both hubs use the same object storage, and two running
compactors corrupt it. Scaling down is not enough: the operator restores the
replicas within minutes.

1. If GitOps manages the `MultiClusterObservability` resource on the destination,
   pause it there first and keep it paused until Git no longer defines the resource
   for that hub. Otherwise the resource and its compactor come back after the check
   below has passed.
2. Confirm that the original hub still has its own resource and compactor
   StatefulSet, and save the destination's copy. Require a successful exit and
   check both addresses. If the original hub has none, for example because it was
   kept as a secondary, do not delete anything: move the service back with Red Hat's
   [Back up and restore the observability service](https://docs.redhat.com/en/documentation/red_hat_advanced_cluster_management_for_kubernetes/2.17/html-single/backup_and_restore/index#backup-restore-obs).
   If only the destination has none, there is nothing to delete: run only the
   verification command below.
3. Delete the resource on the destination and require a successful exit. Stop if
   the delete fails. Then repeat the verification command below until it confirms
   no `MultiClusterObservability` resource and no compactor or Observatorium API
   pods remain (returns `true`). Stop if any read fails.

Metrics already in object storage stay there. Recent metrics that the destination
has not uploaded yet can be lost.

```bash
ORIGINAL_ID=$(oc get clusterversion version --context "${PRIMARY_CONTEXT:?Set the verified original primary context}" \
  -o jsonpath='{.spec.clusterID}') &&
FAILED_HUB_ID=$(oc get clusterversion version --context "${SECONDARY_CONTEXT:?Set the verified destination context}" \
  -o jsonpath='{.spec.clusterID}') &&
[ -n "$ORIGINAL_ID" ] && [ -n "$FAILED_HUB_ID" ] && [ "$ORIGINAL_ID" != "$FAILED_HUB_ID" ] &&
ORIGINAL_API=$(oc whoami --show-server --context "$PRIMARY_CONTEXT") &&
DESTINATION_API=$(oc whoami --show-server --context "$SECONDARY_CONTEXT") &&
[ -n "$ORIGINAL_API" ] && [ -n "$DESTINATION_API" ] &&
oc get multiclusterobservability.observability.open-cluster-management.io observability \
  --context "$PRIMARY_CONTEXT" -o name &&
oc get statefulset observability-thanos-compact -n open-cluster-management-observability \
  --context "$PRIMARY_CONTEXT" -o name &&
MCO_COPY="mco-cr-backup-$(date -u +%Y%m%dT%H%M%SZ).yaml" &&
oc get multiclusterobservability.observability.open-cluster-management.io observability \
  --context "$SECONDARY_CONTEXT" -o yaml > "$MCO_COPY" && [ -s "$MCO_COPY" ] &&
printf 'Remove Observability from: %s\nKeep it on:                %s\nSaved copy:                %s\n' \
  "$DESTINATION_API" "$ORIGINAL_API" "$MCO_COPY" ||
{ echo 'STOP: do not delete anything' >&2; false; }
```

```bash
oc delete multiclusterobservability.observability.open-cluster-management.io observability \
  --context "${SECONDARY_CONTEXT:?Set the verified destination context}" --ignore-not-found ||
{ echo 'STOP: destination Observability deletion failed' >&2; false; }
```

```bash
set -o pipefail
oc get multiclusterobservability.observability.open-cluster-management.io \
  --context "${SECONDARY_CONTEXT:?Set the verified destination context}" -o json |
  jq -e '.items | type == "array" and length == 0' &&
oc get pods -n open-cluster-management-observability --context "${SECONDARY_CONTEXT:?Set the verified destination context}" \
  -l 'app.kubernetes.io/name in (thanos-compact,observatorium-api)' -o json |
  jq -e '.items | type == "array" and length == 0'
```

### 2. On PRIMARY hub (original):

**Remove disable-auto-import annotations from ManagedClusters:**
```bash
for cluster in $(oc get managedcluster.cluster.open-cluster-management.io -o name \
  --context "${PRIMARY_CONTEXT:?Set the verified original primary context}" | grep -v local-cluster); do
  oc annotate $cluster import.open-cluster-management.io/disable-auto-import- \
    --context "${PRIMARY_CONTEXT:?Set the verified original primary context}"
done
```

**Restart Thanos compactor** (only after the destination check above returned `true`):
```bash
oc scale statefulset observability-thanos-compact \
  -n open-cluster-management-observability --context "${PRIMARY_CONTEXT:?Set the verified original primary context}" \
  --replicas=1
```

**Re-enable Observatorium API (only if you paused it in Step 3):**
```bash
oc scale deployment observability-observatorium-api \
  -n open-cluster-management-observability --context "${PRIMARY_CONTEXT:?Set the verified original primary context}" \
  --replicas=2
```

**Unpause BackupSchedule:**
If backups were enabled on the destination, pause its single schedule first.
Require `true` from the read-back and wait for every active Backup to finish.
Stop if you cannot confirm that the destination has stopped writing.

```bash
set -o pipefail
DESTINATION_SCHEDULE=$(oc get backupschedule.cluster.open-cluster-management.io -n open-cluster-management-backup \
  --context "${SECONDARY_CONTEXT:?Set the verified destination context}" -o json |
  jq -er '.items | if type == "array" and length == 1 then
    .[0].metadata.name | select(type == "string" and length > 0)
    else error("Expected exactly one BackupSchedule") end') &&
oc patch backupschedule.cluster.open-cluster-management.io "${DESTINATION_SCHEDULE:?Verify the schedule name}" \
  -n open-cluster-management-backup --context "${SECONDARY_CONTEXT:?Set the verified destination context}" \
  --type=merge -p '{"spec":{"paused":true}}' &&
oc get backupschedule.cluster.open-cluster-management.io "${DESTINATION_SCHEDULE:?Verify the schedule name}" \
  -n open-cluster-management-backup --context "${SECONDARY_CONTEXT:?Set the verified destination context}" -o json |
  jq -e '.spec.paused == true'
```

```bash
oc get backup.velero.io -n open-cluster-management-backup --context "${SECONDARY_CONTEXT:?Set the verified destination context}" \
  -o custom-columns=NAME:.metadata.name,PHASE:.status.phase,START:.status.startTimestamp,ERRORS:.status.errors
```

Only then resume the original primary. Look up its own schedule again.
Require `true` from the check that `spec.paused` is now false.

```bash
set -o pipefail
PRIMARY_SCHEDULE=$(oc get backupschedule.cluster.open-cluster-management.io -n open-cluster-management-backup \
  --context "${PRIMARY_CONTEXT:?Set the verified original primary context}" -o json |
  jq -er '.items | if type == "array" and length == 1 then
    .[0].metadata.name | select(type == "string" and length > 0)
    else error("Expected exactly one BackupSchedule") end') &&
oc patch backupschedule.cluster.open-cluster-management.io "${PRIMARY_SCHEDULE:?Verify the schedule name}" \
  -n open-cluster-management-backup --context "${PRIMARY_CONTEXT:?Set the verified original primary context}" \
  --type=merge -p '{"spec":{"paused":false}}' &&
oc get backupschedule.cluster.open-cluster-management.io "${PRIMARY_SCHEDULE:?Verify the schedule name}" \
  -n open-cluster-management-backup --context "${PRIMARY_CONTEXT:?Set the verified original primary context}" -o json |
  jq -e '(.spec | type == "object") and (.spec | (has("paused") | not) or .paused == false)'
```

That only confirms the request. Now read the controller's result and require
`Enabled` with a successful exit.

```bash
set -o pipefail
oc get backupschedule.cluster.open-cluster-management.io "${PRIMARY_SCHEDULE:?Verify the schedule name}" \
  -n open-cluster-management-backup --context "${PRIMARY_CONTEXT:?Set the verified original primary context}" -o json |
  jq -e '{paused: .spec.paused, phase: .status.phase, message: .status.lastMessage}, (.status.phase == "Enabled")'
```

`New` or `Paused` can appear briefly. Check again after 5–10 minutes.
`BackupCollision` means that this hub makes no Backups. Expect it on ACM 2.15
and later if the destination wrote Backups or finished an activation. Keep the
destination paused, save this BackupSchedule's spec, delete the BackupSchedule
and create it again from that spec. See
[BackupSchedule collision repair](operations/usage.md#backupschedule-collision-repair).
Rollback is complete only when this hub reports `Enabled` and has completed a
new Backup.

### 3. Wait for managed clusters to reconnect to primary hub (5-10 minutes)

### 4. Verify all clusters show Available status on primary hub

### 5. (Optional) Recreate Passive Sync Restore on SECONDARY Hub for Future DR Readiness

If you want to maintain disaster recovery capability and keep the secondary hub ready for future switchover, recreate the passive sync restore:

**On SECONDARY hub:**
```bash
# Create restore-acm-passive-sync.yaml
cat > restore-acm-passive-sync.yaml <<EOF
apiVersion: cluster.open-cluster-management.io/v1beta1
kind: Restore
metadata:
  name: restore-acm-passive-sync
  namespace: open-cluster-management-backup
spec:
  cleanupBeforeRestore: CleanupRestored
  syncRestoreWithNewBackups: true
  veleroManagedClustersBackupName: skip  # Skip managed clusters in passive mode
  veleroCredentialsBackupName: latest
  veleroResourcesBackupName: latest
EOF

# Apply the passive restore
oc apply -f restore-acm-passive-sync.yaml \
  --context "${SECONDARY_CONTEXT:?Set the verified destination context}"

# Monitor status - should reach Phase="Enabled"
oc get restore.cluster.open-cluster-management.io restore-acm-passive-sync -n open-cluster-management-backup \
  --context "${SECONDARY_CONTEXT:?Set the verified destination context}" -w
```

**Verify passive sync is running:**
```bash
oc get restore.cluster.open-cluster-management.io restore-acm-passive-sync -n open-cluster-management-backup \
  --context "${SECONDARY_CONTEXT:?Set the verified destination context}"
# Expected: Phase="Enabled", Message="Velero restores have run to completion..."
```

> **Note:** This restores the secondary hub to its original passive sync state, continuously receiving and applying backups from the primary hub (except managed clusters) for future switchover readiness.

---

## Troubleshooting Common Issues

### Issue: Managed clusters stuck in "Pending Import"

**Solution:** Check if auto-import secrets exist:
```bash
oc get secrets -n <cluster-namespace> | grep import
```
If missing, clusters may need manual reimport.

---

### Issue: Grafana shows no data after 15 minutes

**Solution:**
1. Verify the "RESTART OBSERVATORIUM API GATEWAY PODS" step was completed (restart observatorium-api pods)
2. Check observatorium-api pod logs:
   ```bash
   oc logs -n open-cluster-management-observability \
     deployment/observability-observatorium-api
   ```
3. Check metrics-collector on managed clusters:
   ```bash
   oc get pods -n open-cluster-management-addon-observability
   ```

---

### Issue: Restore stuck in "Running" state

**Solution:** Check Velero restore logs:
```bash
oc get restore.cluster.open-cluster-management.io -n open-cluster-management-backup
oc describe restore.cluster.open-cluster-management.io <restore-name> -n open-cluster-management-backup
# Check Events section for errors
```

---

### Issue: Passive Restore in "Error" State with Velero Restores in "FailedValidation" (BSL Unavailable)

**Symptoms:**

- The passive restore on the secondary hub (for example, `restore-acm-passive-sync`) shows:
  - `status.phase: Error`
  - `status.lastMessage` similar to:
    - `Velero restore <name> has failed validation or encountered errors`
- The corresponding `restore.velero.io` objects (for example, `restore-acm-passive-sync-acm-resources-schedule-<timestamp>` and `restore-acm-passive-sync-acm-resources-generic-schedule-<timestamp>`) have:
  - `status.phase: FailedValidation`
  - `status.validationErrors` containing messages such as:
    - `the BSL <name> is unavailable, cannot retrieve the backup. please retry the restore after the BSL becomes available`

This typically occurs when the `BackupStorageLocation` (BSL) was temporarily unavailable during a restore attempt.

**Solution:**

1. **Confirm BackupStorageLocation is Available on the Secondary Hub**

   ```bash
   oc --context=<secondary> -n open-cluster-management-backup \
     get backupstoragelocations.velero.io -o wide
   ```

   Ensure the BSL used by ACM backups (for example, `acm-backup-dpa-1`) reports a healthy/Available phase and correct endpoint configuration.

2. **Delete the Failed Velero Restores Related to the Passive Sync Restore**

   Once the BSL is healthy again, delete the specific `restore.velero.io` objects that failed validation. You can delete them explicitly or via a small loop:

   ```bash
   # Option A: Delete known failed restore names
   oc --context=<secondary> -n open-cluster-management-backup \
     delete restore.velero.io restore-acm-passive-sync-acm-resources-schedule-<timestamp>

   oc --context=<secondary> -n open-cluster-management-backup \
     delete restore.velero.io restore-acm-passive-sync-acm-resources-generic-schedule-<timestamp>

   # Option B: Delete all passive-sync restores in FailedValidation phase
   for r in $(oc --context=<secondary> -n open-cluster-management-backup \
     get restore.velero.io -o json | \
     jq -r '.items[] | select(.metadata.name | startswith("restore-acm-passive-sync-")) | select(.status.phase=="FailedValidation") | .metadata.name'); do
     echo "Deleting failed Velero restore $r"
     oc --context=<secondary> -n open-cluster-management-backup delete restore.velero.io "$r"
   done
   ```

3. **Allow the Passive-Sync Controller to Retry**

- Wait for at least one `restoreSyncInterval` period (for example, 10 minutes), **or**
- Force a reconcile by restarting the restore controller pod (per your operational practices).

The passive‑sync controller should recreate new `restore.velero.io` objects that read from the same backups, now that the BSL is available.

4. **Re-check the Cluster Restore and Velero Restores**

   ```bash
   oc --context=<secondary> -n open-cluster-management-backup \
     get restore.cluster.open-cluster-management.io restore-acm-passive-sync

   oc --context=<secondary> -n open-cluster-management-backup \
     get restore.velero.io | grep restore-acm-passive-sync || true
   ```

   - Expected:
     - New Velero restore objects have been created and progress to a successful phase.
     - The passive restore `status.phase` moves back to `Enabled` (continuous passive sync) or `Finished` if you have already activated managed clusters.

> **Why this is safe:** The failed Velero restore objects in `FailedValidation` never successfully applied data because the BSL was unavailable. Deleting only these failed restore CRs allows the passive‑sync controller to retry from the same underlying backups once storage is reachable again; it does not roll back or delete any already‑restored resources.

---

### Issue: Clusters showing "Unknown" on both hubs

**Solution:** This indicates clusters haven't connected to either hub
- Check network connectivity from managed clusters
- Verify klusterlet pods are running on managed clusters
- Check for certificate issues in klusterlet logs

---

## Good Resources

- **Official Red Hat Documentation on ACM Custom Auto-Import Strategy:**  
  <https://docs.redhat.com/en/documentation/red_hat_advanced_cluster_management_for_kubernetes/2.14/html-single/clusters/index#custom-auto-import-strat>

- Installation and removal — [ACM 2.14](https://docs.redhat.com/en/documentation/red_hat_advanced_cluster_management_for_kubernetes/2.14/html/install) and [ACM 5.0](https://docs.redhat.com/en/documentation/red_hat_advanced_cluster_management_for_kubernetes/5.0/html/get_started)
- Backup and restore — [ACM 2.14](https://docs.redhat.com/en/documentation/red_hat_advanced_cluster_management_for_kubernetes/2.14/html/business_continuity) and [ACM 5.0](https://docs.redhat.com/en/documentation/red_hat_advanced_cluster_management_for_kubernetes/5.0/html/backup_and_restore)
- Troubleshooting — [ACM 2.14](https://docs.redhat.com/en/documentation/red_hat_advanced_cluster_management_for_kubernetes/2.14/html/troubleshooting) and [ACM 5.0](https://docs.redhat.com/en/documentation/red_hat_advanced_cluster_management_for_kubernetes/5.0/html/troubleshooting)

- **Red Hat Blog - ACM HA and DR Part 3 (Active-Passive Configuration):**  
  https://www.redhat.com/en/blog/rhacm-high-availability-and-disaster-recovery-part-3

- Release notes — [ACM 2.14](https://docs.redhat.com/en/documentation/red_hat_advanced_cluster_management_for_kubernetes/2.14/html/release_notes) and [ACM 5.0](https://docs.redhat.com/en/documentation/red_hat_advanced_cluster_management_for_kubernetes/5.0/html/release_notes)

- **GitHub - Cluster Backup Operator:**  
  https://github.com/stolostron/cluster-backup-operator

- **GitHub - Managed Cluster Auto Import Strategy:**  
  <https://github.com/stolostron/managedcluster-import-controller/blob/main/docs/managedcluster_auto_import.md#auto-import-strategy>

---

## Validation Notes

This runbook has been validated against:

- Red Hat ACM official documentation
- Red Hat official HA/DR blog posts
- stolostron/cluster-backup-operator source code and documentation
- OpenShift Hive documentation
