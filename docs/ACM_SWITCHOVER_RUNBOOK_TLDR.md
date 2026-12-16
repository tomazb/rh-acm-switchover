# ACM Switchover TLDR

**Quick reference for experienced operators. See [full runbook](ACM_SWITCHOVER_RUNBOOK.md) for details.**

---

## ⚠️ Critical Pre-Checks

Quick prerequisites (stop if any are false; use full runbook or preflight script below):
- Require identical versions including patch. Accepted streams are 2.14 (2.14.2 or later), 2.15, 2.16, 2.17 and 5.0.
  Earlier 2.14 patches restore only activation-labelled credentials during full restore.
  [Compatibility evidence](../ansible_collections/tomazb/acm_switchover/docs/compatibility.md)
  covers pinned source and fixtures. Lab validation is pending and later patches may differ.
- OADP and DPA installed on both hubs with access to the same backup storage
- Secondary already running passive sync if using Method 1
- Required operators/add-ons and secrets mirrored on secondary (GitOps/Observability)
- Managed clusters can reach secondary hub (network/DNS/firewall)

```bash
# MANDATORY: Verify preserveOnDelete=true on ALL ClusterDeployments
oc get clusterdeployment.hive.openshift.io --all-namespaces \
  -o custom-columns=NAME:.metadata.name,PRESERVE:.spec.preserveOnDelete
# ALL must show "true" - STOP if any show "false" or "<none>"!

# Verify each latest required Backup completed without errors and has a recent start.
oc get backup.velero.io -n open-cluster-management-backup --context "${PRIMARY_CONTEXT:?Set the verified original primary context}" \
  -o custom-columns=NAME:.metadata.name,PHASE:.status.phase,START:.status.startTimestamp,ERRORS:.status.errors
# Stop on a failed read, missing start, or active, missing or unknown phase.

# Verify BSL available on both hubs
oc get backupstoragelocation.velero.io -n open-cluster-management-backup
```

---

## Method 1: Passive Restore Activation (Recommended)

### On PRIMARY Hub

```bash
# 1. Use runbook Step 1 to record the original schedule and verify the pause.
set -o pipefail
PRIMARY_SCHEDULE=$(oc get backupschedule.cluster.open-cluster-management.io -n open-cluster-management-backup \
  --context "${PRIMARY_CONTEXT:?Set the verified original primary context}" -o json |
  jq -er '.items | if type == "array" and length == 1 then
    .[0].metadata.name | select(type == "string" and length > 0)
    else error("Expected exactly one BackupSchedule") end') &&
oc patch backupschedule.cluster.open-cluster-management.io "${PRIMARY_SCHEDULE:?Verify the schedule name}" \
  -n open-cluster-management-backup --context "${PRIMARY_CONTEXT:?Set the verified original primary context}" \
  --type=merge -p '{"spec":{"paused":true}}' &&
oc get backupschedule.cluster.open-cluster-management.io "${PRIMARY_SCHEDULE:?Verify the schedule name}" \
  -n open-cluster-management-backup --context "${PRIMARY_CONTEXT:?Set the verified original primary context}" -o json |
  jq -e '.spec.paused == true'
```

Stop unless the read-back is `true` and all active Backups have finished.

```bash
# 2. Disable auto-import on all ManagedClusters
for cluster in $(oc get managedcluster.cluster.open-cluster-management.io -o name | grep -v local-cluster); do
  oc annotate $cluster import.open-cluster-management.io/disable-auto-import=''
done

# 3. Stop Thanos compactor (temporary — MCO operator will re-scale within minutes)
oc scale statefulset observability-thanos-compact \
  -n open-cluster-management-observability --replicas=0

# Optional: pause Observatorium API on OLD hub during switchover window
# (also temporary — will be re-scaled by MCO operator within minutes)
oc scale deployment observability-observatorium-api \
  -n open-cluster-management-observability --replicas=0
```

### On SECONDARY Hub

```bash
# 4. Verify passive sync is current
oc get restore.cluster.open-cluster-management.io restore-acm-passive-sync \
  -n open-cluster-management-backup
# Expect Phase=Enabled and latest restores; do not proceed if stale

# 4a. (ACM 2.14+ with ImportOnly) Add immediate-import annotation
for mc in $(oc get managedcluster.cluster.open-cluster-management.io -o name | grep -v local-cluster); do
  oc annotate "$mc" import.open-cluster-management.io/immediate-import='' --overwrite
done

# 4b. (ACM 2.14+, optional) If you need continuous sync for switchback, set ImportAndSync
cat <<EOF | oc apply -f -
apiVersion: v1
kind: ConfigMap
metadata:
  name: import-controller-config
  namespace: multicluster-engine
data:
  autoImportStrategy: ImportAndSync
EOF

# 5. ACTIVATE - Patch restore to latest
oc patch restore.cluster.open-cluster-management.io restore-acm-passive-sync \
  -n open-cluster-management-backup --type='merge' \
  -p '{"spec":{"veleroManagedClustersBackupName":"latest"}}'

# Watch for Finished
oc get restore.cluster.open-cluster-management.io restore-acm-passive-sync \
  -n open-cluster-management-backup -w
```

---

## Method 2: Full Restore (No Prior Passive Sync)

### On SECONDARY Hub

```bash
# Create full restore
cat <<EOF | oc apply -f -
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
EOF

# Watch for Finished
oc get restore.cluster.open-cluster-management.io restore-acm-full \
  -n open-cluster-management-backup -w
```

---

## Post-Activation (Both Methods)

### On NEW PRIMARY Hub

```bash
# 6. Follow runbook Step 6 after Restore. Clear only verified stale destination blocks.
# Under ImportOnly, reapply immediate-import for previously imported clusters still waiting.
# Verify clusters connected (wait 5-10 min)
oc get --context "${SECONDARY_CONTEXT:?Set the verified destination context}" managedcluster.cluster.open-cluster-management.io \
  -o custom-columns='NAME:.metadata.name,AVAILABLE:.status.conditions[?(@.type=="ManagedClusterConditionAvailable")].status'

# 7. (ACM 2.14+) Remove ImportAndSync ConfigMap if set in Step 4b
oc delete configmap import-controller-config -n multicluster-engine --ignore-not-found

# 8. Restart Observatorium API (fixes stale tenant data)
oc rollout restart deployment observability-observatorium-api \
  -n open-cluster-management-observability
oc wait --for=condition=Ready pod -l app.kubernetes.io/name=observatorium-api \
  -n open-cluster-management-observability --timeout=5m

# 9. Verify Observability pods
oc get pods -n open-cluster-management-observability

# 10. Verify metrics in Grafana (wait 5-10 min after restart)
oc get route grafana -n open-cluster-management-observability -o jsonpath='{.spec.host}'

```

**11.** Follow [Step 11](ACM_SWITCHOVER_RUNBOOK.md#step-11-enable-backupschedule-on-new-active-hub).
Keep the old hub paused or fenced. Verify the destination schedule independently,
preserve cadence and retention, and record the UTC enablement time.

**12.** Run [Step 12](ACM_SWITCHOVER_RUNBOOK.md#step-12-verify-backup-integrity).
Require all four ACM data schedules (credentials, resources, generic resources
and managed clusters). Each needs a recent, error-free `Completed` Backup from
the new hub started at or after enablement. Validation-policy Backups do not count.

---

## Decommission Old Hub (Optional)

**Stop before decommissioning unless all four schedules pass Step 12.**

WARNING: Do NOT re-enable Thanos compactor or observatorium-api on the OLD hub while the new hub is active.
Scaling is not durable — the MCO operator will re-scale back to defaults within minutes.
If keeping the old hub as a long-lived secondary, you MUST delete MCO there to avoid dual writers.

Confirm which hub each context reaches. `PRIMARY_CONTEXT` is the old hub that you are removing.
First run all of the runbook's Step 12 again in this shell, and continue only if its check passes.
Then require a successful exit and check that both addresses are the hubs you expect. Stop otherwise.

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

```bash
# Safety checks before deleting anything. Stop unless every PRESERVE value is true
# and every cluster is AVAILABLE on the new hub.
oc get clusterdeployment.hive.openshift.io --all-namespaces --context "${PRIMARY_CONTEXT:?Set the verified old primary context}" \
  -o custom-columns=NAME:.metadata.name,PRESERVE:.spec.preserveOnDelete
# On NEW HUB:
oc get managedcluster.cluster.open-cluster-management.io \
  --context "${SECONDARY_CONTEXT:?Set the verified destination context}" \
  -o custom-columns='NAME:.metadata.name,AVAILABLE:.status.conditions[?(@.type=="ManagedClusterConditionAvailable")].status'
```

Only after every check above has passed:

```bash
# On OLD HUB
# 1. Delete MCO. If GitOps manages it, pause that for the old hub first.
oc delete multiclusterobservability.observability.open-cluster-management.io observability \
  --context "${PRIMARY_CONTEXT:?Set the verified old primary context}"

# 2. Delete ManagedClusters (keep local-cluster)
for cluster in $(oc get managedcluster.cluster.open-cluster-management.io -o name \
  --context "${PRIMARY_CONTEXT:?Set the verified old primary context}" | grep -v local-cluster); do
  oc delete $cluster --context "${PRIMARY_CONTEXT:?Set the verified old primary context}"
done

# 3. Delete MCH (takes ~20 min)
oc delete multiclusterhub.operator.open-cluster-management.io multiclusterhub -n open-cluster-management \
  --context "${PRIMARY_CONTEXT:?Set the verified old primary context}"
```

---

## Rollback

### On SECONDARY Hub (failed activation)

```bash
# Delete activation restore
oc delete restore.cluster.open-cluster-management.io restore-acm-activate \
  --context "${SECONDARY_CONTEXT:?Set the verified destination context}" \
  -n open-cluster-management-backup --ignore-not-found
oc delete restore.cluster.open-cluster-management.io restore-acm-passive-sync \
  --context "${SECONDARY_CONTEXT:?Set the verified destination context}" \
  -n open-cluster-management-backup --ignore-not-found

# If you used Method 2 (full restore)
oc delete restore.cluster.open-cluster-management.io restore-acm-full \
  --context "${SECONDARY_CONTEXT:?Set the verified destination context}" \
  -n open-cluster-management-backup --ignore-not-found
```

**If Observability runs on the destination, remove it first.** Two running compactors corrupt the
shared object storage, and scaling down is reverted within minutes. First do the runbook's Rollback
checks: GitOps must be paused for this resource, and the original hub must still have its own
resource and compactor StatefulSet. If it has none, do not delete anything. Require a successful exit
and check that both addresses are the hubs you expect. If only the destination has none, run only the
verification command below. Require a successful exit from the delete (stop if it fails), then repeat
the verification command until it confirms no `MultiClusterObservability` resource and no compactor
or Observatorium API pods remain (returns `true`). Stop if any read fails.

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

### On PRIMARY Hub (restore original state)

```bash
# Remove disable-auto-import annotations
for cluster in $(oc get managedcluster.cluster.open-cluster-management.io -o name \
  --context "${PRIMARY_CONTEXT:?Set the verified original primary context}" | grep -v local-cluster); do
  oc annotate $cluster import.open-cluster-management.io/disable-auto-import- \
    --context "${PRIMARY_CONTEXT:?Set the verified original primary context}"
done

# Restart Thanos compactor
oc scale statefulset observability-thanos-compact \
  -n open-cluster-management-observability --context "${PRIMARY_CONTEXT:?Set the verified original primary context}" --replicas=1

# Re-enable Observatorium API if you paused it in Step 3
oc scale deployment observability-observatorium-api \
  -n open-cluster-management-observability --context "${PRIMARY_CONTEXT:?Set the verified original primary context}" --replicas=2

# Run the full runbook rollback procedure for backups. Pause and verify the destination
# and wait for all writes to finish before looking up and unpausing the original schedule.
# Rollback is complete only when the original hub's schedule reports Enabled (not
# BackupCollision) and that hub has completed a new Backup.

# Optional: re-create passive sync for DR readiness (see full runbook)
```

---

## Quick Troubleshooting

| Issue | Quick Fix |
|-------|-----------|
| Clusters stuck "Pending Import" | Check: `oc get secrets -n <cluster-ns> \| grep import` |
| Grafana no data after 15 min | Restart observatorium-api, check metrics-collector on managed clusters |
| Restore stuck "Running" | Check: `oc describe restore.cluster.open-cluster-management.io <name> -n open-cluster-management-backup` |
| BSL unavailable | Check: `oc get backupstoragelocation.velero.io -n open-cluster-management-backup -o yaml` |

---

## Automation Scripts

```bash
# Pre-flight validation
./scripts/preflight-check.sh --primary-context <primary> --secondary-context <secondary> --method passive

# Post-flight validation
./scripts/postflight-check.sh --new-hub-context <new-hub> --old-hub-context <old-hub>

# Discover hub contexts
./scripts/discover-hub.sh --auto --run
```
