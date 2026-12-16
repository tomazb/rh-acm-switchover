# Enable Backups on New Hub

Guide the operator through enabling BackupSchedule on the newly activated hub to resume regular backups.

> **Reference**: [docs/ACM_SWITCHOVER_RUNBOOK.md — Steps 11-12](../../../docs/ACM_SWITCHOVER_RUNBOOK.md#step-11-enable-backupschedule-on-new-active-hub)

---

## Conversation Flow

### 1. Identify ACM Version

Ask: **"What ACM version is running on your new primary hub?"**

```bash
oc get multiclusterhub -A -o jsonpath='{.items[0].status.currentVersion}' --context "${SECONDARY_CONTEXT:?Set the verified destination context}"
```

Continue only for ACM 2.14 (2.14.2 or later in that stream), 2.15, 2.16, 2.17 and 5.0. Record the UTC time before enabling backups.

---

## Enable backups on the new primary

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
[BackupSchedule collision repair](../../../docs/operations/usage.md#backupschedule-collision-repair).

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
[Step 12](../../../docs/ACM_SWITCHOVER_RUNBOOK.md#step-12-verify-backup-integrity).
Investigate missing or conflicting evidence.

## Step 12: Verify Backup Integrity

Run [Step 12](../../../docs/ACM_SWITCHOVER_RUNBOOK.md#step-12-verify-backup-integrity)
with the recorded `ENABLED_AT` and verified `INTERVAL_MINUTES`. Require a
recent, error-free `Completed` Backup from the new primary at or after enablement
for each of `acm-credentials-schedule`, `acm-resources-schedule`,
`acm-resources-generic-schedule` and `acm-managed-clusters-schedule`.
Confirm the latest starts, producer and logs for all four. Stop if any evidence
is missing or uncertain. `acm-validation-policy-schedule` never counts.

---

## ⚠️ Critical Warning: Old Hub Thanos

> **DO NOT re-enable Thanos Compactor or Observatorium API on the old hub!**

Both hubs share the same object storage. Re-enabling on old hub will cause:
- Data corruption (two compactors writing to same storage)
- Write conflicts
- Split-brain scenarios

**Note:** The MCO operator will **re-scale Thanos and Observatorium back to defaults within minutes**, so manual scaling is not durable. If keeping the old hub as a secondary, you **must** delete the MCO object — see [verify-switchover.skill.md](verify-switchover.skill.md) "Optional: Disable Observability on Old Hub".

**Only re-enable when:**
1. You are switching BACK to that hub as primary
2. You have stopped Thanos on the current active hub first
3. As part of a complete rollback procedure

---

## What If...

### "BackupSchedule shows Phase=BackoffLimit"

Check events for error details:
```bash
oc describe backupschedule.cluster.open-cluster-management.io "${DESTINATION_SCHEDULE:?Verify the destination schedule}" \
  -n open-cluster-management-backup --context "${SECONDARY_CONTEXT:?Set the verified destination context}"
```

Common issues:
- OADP operator issues
- Storage backend connectivity
- Missing secrets

### "Velero pod not running"

```bash
oc get pods -n open-cluster-management-backup --context "${SECONDARY_CONTEXT:?Set the verified destination context}" | grep velero
```

If not running, check OADP operator:
```bash
oc get pods -n openshift-adp --context "${SECONDARY_CONTEXT:?Set the verified destination context}"
oc get dataprotectionapplication -n open-cluster-management-backup --context "${SECONDARY_CONTEXT:?Set the verified destination context}" -o yaml
```

### "First backup is taking very long"

Check backup progress:
```bash
oc describe backup.velero.io "${BACKUP_NAME:?Set the verified Backup name}" -n open-cluster-management-backup --context "${SECONDARY_CONTEXT:?Set the verified destination context}"
```

First backup after switchover may take longer due to volume of changed resources.

---

## Confirmation

- [ ] The expected schedule is active with no collision or error.
- [ ] BackupSchedule is enabled (not paused)
- [ ] BackupSchedule shows Phase=Enabled
- [ ] All four data schedules passed Step 12 with verified start times, source and logs.
- [ ] Old hub Observability: MCO deleted (if keeping as secondary) or scaled to 0 during decommission window

---

## Next Steps

- Notify stakeholders (Step 13) - switchover complete
- Consider [decommission.skill.md](decommission.skill.md) for old hub (Step 14)
- Or keep old hub available for rollback (24-48 hours recommended)
