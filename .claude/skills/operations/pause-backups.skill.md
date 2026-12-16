# Pause Backups on Primary Hub

Guide the operator through pausing the primary hub's BackupSchedule without deleting it.

> **Reference**: [docs/ACM_SWITCHOVER_RUNBOOK.md — Step 1](../../../docs/ACM_SWITCHOVER_RUNBOOK.md#step-1-pause-backupschedule-on-primary-hub)

**If Argo CD / GitOps manages the BackupSchedule:** Pause Argo CD auto-sync for ACM-touching Applications first (runbook: "Optional: Pause Argo CD Auto-Sync"), or run the switchover tool with `--argocd-manage` so it pauses those Applications during primary prep. Otherwise GitOps may immediately revert the pause.

---

## Conversation Flow

### 1. Identify ACM Version

Ask: **"What ACM version is running on your primary hub?"**

```bash
oc get multiclusterhub -A -o jsonpath='{.items[0].status.currentVersion}' --context <primary>
```

Continue only for ACM 2.14 (2.14.2 or later in that stream), 2.15, 2.16, 2.17 and 5.0. Stop on an unknown or unsupported version.

---

## Pause and verify the schedule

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

## What If...

### "I can't find any BackupSchedule"

```bash
# Check all namespaces
oc get backupschedule.cluster.open-cluster-management.io -A --context <primary>
```

If none exist:
- Backups may be disabled on this hub
- Check if using external backup mechanism
- Stop and confirm the backup plan before proceeding.

### "BackupSchedule shows error status"

Check events:
```bash
oc describe backupschedule.cluster.open-cluster-management.io "${PRIMARY_SCHEDULE:?Verify the original schedule}" \
  -n open-cluster-management-backup --context "${PRIMARY_CONTEXT:?Set the verified original primary context}"
```

Common issues:
- OADP not configured → Fix before switchover
- Storage backend unavailable → Check BackupStorageLocation

### "I need to verify no backups are running"

```bash
oc get backup.velero.io -n open-cluster-management-backup --context "${PRIMARY_CONTEXT:?Set the verified original primary context}" \
  -o custom-columns=NAME:.metadata.name,PHASE:.status.phase,START:.status.startTimestamp,ERRORS:.status.errors
```

Wait for active backups to finish. Stop on a failed read, a missing phase or an unsuccessful required Backup.

---

## Confirmation

Before proceeding, confirm:
- [ ] The primary BackupSchedule reports `spec.paused: true`.
- [ ] No Backup is in `New`, `Queued`, `ReadyToStart`, `InProgress`, `WaitingForPluginOperations` or `Finalizing`. Stop if the phase is missing or unknown.

---

## Next Step

Proceed to: [activate-passive-restore.skill.md](activate-passive-restore.skill.md) (Step 2: Disable Auto-Import)
