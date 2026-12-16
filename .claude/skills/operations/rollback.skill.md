# Rollback Procedure

Guide the operator through rolling back to the primary hub if switchover issues occur.

> **Reference**: [docs/ACM_SWITCHOVER_RUNBOOK.md — Rollback Procedure](../../../docs/ACM_SWITCHOVER_RUNBOOK.md#rollback-procedure-if-needed)

---

## When to Rollback

Consider rollback when:
- Managed clusters not connecting to new hub after 15+ minutes
- Critical observability failures on new hub
- Unexpected application/policy issues after switchover
- Stakeholder decision to abort switchover

**⚠️ Rollback becomes more complex after:**
- Backups have been enabled on new hub
- Old hub has been decommissioned
- Significant time has passed (24+ hours)

---

## Conversation Flow

Ask: **"At which step did the switchover fail or need to abort?"**

**Decision Tree:**
- During activation (main switchover procedure Steps 1–5; see main switchover procedure) → Full rollback possible
- After post-activation (main switchover procedure Steps 6–10; see main switchover procedure) → Rollback with caution
- After decommission (main switchover procedure Step 14; see main switchover procedure) → Rollback NOT possible, forward recovery only
- Which restore method was used? → Affects which restore to delete

---

## Step 1: Delete/Stop Activation on Secondary Hub

### Identify which restore was created

```bash
oc get restore.cluster.open-cluster-management.io -n open-cluster-management-backup --context <secondary>
```

### Delete the activation restore

**If using Method 1 (passive restore activation):**
```bash
# Delete patched passive restore OR new activation restore
oc delete restore.cluster.open-cluster-management.io restore-acm-passive-sync \
  -n open-cluster-management-backup --context <secondary> --ignore-not-found

oc delete restore.cluster.open-cluster-management.io restore-acm-activate \
  -n open-cluster-management-backup --context <secondary> --ignore-not-found
```

**If using Method 2 (full restore):**
```bash
oc delete restore.cluster.open-cluster-management.io restore-acm-full \
  -n open-cluster-management-backup --context <secondary> --ignore-not-found
```

---

## Step 2: Re-enable Primary Hub

### Remove disable-auto-import annotations

```bash
for cluster in $(oc get managedcluster.cluster.open-cluster-management.io -o name --context <primary> | grep -v local-cluster); do
  echo "Removing annotation from $cluster"
  oc annotate $cluster import.open-cluster-management.io/disable-auto-import- --context <primary>
done
```

### Verify annotations removed

```bash
oc get managedcluster.cluster.open-cluster-management.io --context <primary> \
  -o custom-columns=NAME:.metadata.name,DISABLE-IMPORT:.metadata.annotations.import\\.open-cluster-management\\.io/disable-auto-import
# DISABLE-IMPORT column should be empty or <none>
```

---

## Step 3: Restart Thanos Compactor on Primary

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

Then restart the original hub's compactor.

```bash
oc scale statefulset observability-thanos-compact \
  -n open-cluster-management-observability --context <primary> --replicas=1
```

### Verify compactor running

```bash
oc get pods -n open-cluster-management-observability --context <primary> \
  -l app.kubernetes.io/name=thanos-compact
```

---

## Step 4: Re-enable Observatorium API (If Paused)

> Only if you paused it in Step 3 of switchover

```bash
oc scale deployment observability-observatorium-api \
  -n open-cluster-management-observability --context <primary> --replicas=2
```

### Verify API running

```bash
oc get pods -n open-cluster-management-observability --context <primary> \
  -l app.kubernetes.io/name=observatorium-api
```

---

## Step 5: Unpause BackupSchedule on Primary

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
[BackupSchedule collision repair](../../../docs/operations/usage.md#backupschedule-collision-repair).
Rollback is complete only when this hub reports `Enabled` and has completed a
new Backup.

---

## Step 6: Wait for Clusters to Reconnect

```bash
# Watch cluster status (Ctrl+C to exit)
oc get managedcluster.cluster.open-cluster-management.io --context <primary> -w
```

**Timeline:** Clusters should show Available within 5-10 minutes.

### Verify all clusters connected

```bash
oc get managedcluster.cluster.open-cluster-management.io --context <primary> \
  -o custom-columns='NAME:.metadata.name,AVAILABLE:.status.conditions[?(@.type=="ManagedClusterConditionAvailable")].status'
```

---

## Step 7 (Optional): Recreate Passive Sync on Secondary

> If you want to maintain DR readiness for future switchover attempts

```bash
oc apply --context <secondary> -f - <<EOF
apiVersion: cluster.open-cluster-management.io/v1beta1
kind: Restore
metadata:
  name: restore-acm-passive-sync
  namespace: open-cluster-management-backup
spec:
  cleanupBeforeRestore: CleanupRestored
  syncRestoreWithNewBackups: true
  veleroManagedClustersBackupName: skip
  veleroCredentialsBackupName: latest
  veleroResourcesBackupName: latest
EOF
```

### Verify passive sync running

```bash
oc get restore.cluster.open-cluster-management.io restore-acm-passive-sync \
  -n open-cluster-management-backup --context <secondary> -w
# Wait for Phase="Enabled"
```

---

## What If...

### "Clusters not reconnecting to primary after rollback"

Check if annotations were properly removed:
```bash
oc get managedcluster.cluster.open-cluster-management.io --context <primary> -o yaml | grep disable-auto-import
```

If annotations remain, remove them:
```bash
oc annotate managedcluster.cluster.open-cluster-management.io <cluster-name> \
  import.open-cluster-management.io/disable-auto-import- --context <primary>
```

### "Clusters connected to BOTH hubs"

This is a split-brain scenario:
1. Determine which hub should be primary
2. On the hub that should NOT be primary, scale down ACM controllers:
   ```bash
   oc scale deployment -n open-cluster-management --all --replicas=0 --context <wrong-hub>
   ```
3. Wait for clusters to stabilize on correct hub
4. Re-enable controllers on wrong hub OR decommission it

### "Primary hub Thanos shows errors after restart"

Check storage connectivity:
```bash
oc logs -n open-cluster-management-observability statefulset/observability-thanos-compact --context <primary>
```

Common issues:
- Storage backend connectivity
- Object storage bucket permissions
- Compaction conflicts (wait for automatic resolution)

### "Can I rollback after decommissioning?"

**No.** If old hub was decommissioned (Step 14 completed):
- MCH has been deleted
- ManagedClusters have been deleted from old hub
- Recovery requires rebuilding the hub

**Forward recovery options:**
1. Fix issues on new hub
2. Perform new full restore from another backup
3. Rebuild old hub and perform fresh switchover

---

## Rollback Verification Checklist

| Check | Status | Notes |
|-------|--------|-------|
| Activation restore deleted | ✅/❌ | |
| Annotations removed | ✅/❌ | |
| Thanos compactor running | ✅/❌ | |
| Observatorium API running | ✅/❌ | |
| BackupSchedule `Enabled` on the original hub, with a new completed Backup | ✅/❌ | |
| Clusters connected | ✅/❌ | |
| Metrics flowing | ✅/❌ | |
| Passive sync recreated (optional) | ✅/N/A | |

---

## Post-Rollback Actions

1. **Document the failure** — Record what went wrong for future attempts
2. **Investigate root cause** — Check logs, events, and connectivity
3. **Notify stakeholders** — Switchover was rolled back
4. **Plan retry** — Address issues before next attempt
