# Preflight Validation

Guide the operator through ACM switchover pre-flight validation with interactive checks and go/no-go decision points.

> **Reference**: [docs/ACM_SWITCHOVER_RUNBOOK.md — Step 0](../../../docs/ACM_SWITCHOVER_RUNBOOK.md#step-0-verify-prerequisites-before-starting-switchover)

---

## Conversation Flow

### 1. Gather Context

Ask the operator:

1. **"Which switchover method are you using?"**
   - **Method 1 (Passive Sync)**: Secondary hub has continuous passive sync running
   - **Method 2 (Full Restore)**: No passive sync, performing one-time full restore

2. **"What are your kubeconfig contexts?"**
   - Primary hub context name (e.g., `hub1-admin`)
   - Secondary hub context name (e.g., `hub2-admin`)

3. **"Is the primary hub accessible?"**
   - If NO and using Method 2: Proceed with secondary-only checks
   - If NO and using Method 1: ⚠️ Consider Method 2 instead

---

## Pre-Flight Checklist

### Critical Safety Check: preserveOnDelete

> ⚠️ **BLOCKER** — This MUST pass before proceeding

```bash
oc get clusterdeployment.hive.openshift.io --all-namespaces \
  -o custom-columns=NAME:.metadata.name,NAMESPACE:.metadata.namespace,PRESERVE:.spec.preserveOnDelete
```

**Decision Tree:**
- ✅ ALL show `true` → Proceed
- ❌ ANY show `false` or `<none>` → **STOP** — Fix with:
  ```bash
  oc patch clusterdeployment.hive.openshift.io <name> -n <namespace> \
    --type='merge' -p '{"spec":{"preserveOnDelete":true}}'
  ```

---

### Backup Verification (Primary Hub)

```bash
oc get backup.velero.io -n open-cluster-management-backup --context "${PRIMARY_CONTEXT:?Set the verified original primary context}" \
  -o custom-columns=NAME:.metadata.name,PHASE:.status.phase,START:.status.startTimestamp,ERRORS:.status.errors
```

**Check:**
- [ ] The latest required Backups show `Completed` with no errors and have start times. Stop on missing data or failed reads.
- [ ] No Backup is in `New`, `Queued`, `ReadyToStart`, `InProgress`, `WaitingForPluginOperations` or `Finalizing`. Stop if the phase is missing or unknown.
- [ ] Verify freshness from `status.startTimestamp`. A copy synchronized from storage can have a new creation time.

**If backups are failing:** See [troubleshooting/restore-stuck.skill.md](../troubleshooting/restore-stuck.skill.md)

---

### ACM Version Match

```bash
# On primary
oc get multiclusterhub -A --context "${PRIMARY_CONTEXT:?Set the verified original primary context}" -o custom-columns=NAME:.metadata.name,VERSION:.status.currentVersion

# On secondary
oc get multiclusterhub -A --context "${SECONDARY_CONTEXT:?Set the verified destination context}" -o custom-columns=NAME:.metadata.name,VERSION:.status.currentVersion
```

**Decision Tree:**
Stop on a missing or ambiguous version.

Release 2.0 accepts ACM 2.14 (2.14.2 or later), 2.15, 2.16, 2.17 and 5.0.
**Stop unless both hubs run identical versions, including the patch level.**
Check the 2.14.2 minimum manually. Before fix #1449, full restore recovered
only credentials labelled for activation. These versions are upstream-compatible.
The controller contracts were tested with fixtures against pinned source.
Lab validation is pending, and later patches released after 2026-12-01 may
change behavior without detection. See the [compatibility matrix](../../../ansible_collections/tomazb/acm_switchover/docs/compatibility.md).

---

### OADP/Velero Status

**Both hubs must have (run on each hub):**

```bash
# BackupStorageLocation available (run on both primary and secondary)
oc get backupstoragelocation.velero.io -n open-cluster-management-backup --context <primary|secondary> \
  -o custom-columns=NAME:.metadata.name,PHASE:.status.phase

# DataProtectionApplication ready (run on both primary and secondary)
oc get dataprotectionapplication.oadp.openshift.io -n open-cluster-management-backup --context <primary|secondary> \
  -o custom-columns=NAME:.metadata.name,CONDITION:.status.conditions[-1:].type,STATUS:.status.conditions[-1:].status
```

**Decision Tree:**
- ✅ Both show `Available`/`True` → Proceed
- ❌ Either shows error → **STOP** — Fix OADP configuration

---

### Method 1 Only: Passive Sync Status

```bash
oc get restore.cluster.open-cluster-management.io restore-acm-passive-sync \
  -n open-cluster-management-backup --context <secondary>
```

**Expected:** `Phase="Enabled"`, Message shows recent sync

**Decision Tree:**
- ✅ Phase=Enabled, recent sync → Proceed with Method 1
- ⚠️ Phase=Enabled but stale → Wait for sync or check storage connectivity
- ❌ No passive sync restore exists → Switch to Method 2

---

### Argo CD / GitOps (optional)

If Argo CD or OpenShift GitOps manages ACM resources (BackupSchedule, Restore, ManagedCluster, MCO, etc.), auto-sync can revert switchover steps. Detect and pause before Step 1; resume only after Git/desired state has been updated for the new hub.

**Detection (preflight):**
```bash
# Bash preflight (Argo CD detection is automatic when CRD is found)
./scripts/preflight-check.sh --primary-context <primary> --secondary-context <secondary> --method passive

# Python validation-only (Argo CD detection is automatic)
# Set PRIMARY_CONTEXT and SECONDARY_CONTEXT to the verified hub contexts.
python acm_switchover.py --validate-only --primary-context "$PRIMARY_CONTEXT" --secondary-context "$SECONDARY_CONTEXT" --method passive --old-hub-action secondary
```

> **Note:** GitOps marker detection is heuristic. The label `app.kubernetes.io/instance` is flagged as `UNRELIABLE` and must not be treated as a definitive GitOps signal. Marker collection or reporting issues should surface as warnings in the report rather than hard blockers, but the presence of GitOps-managed resources is still important for planning the switchover.

**Pause (before starting switchover steps):**
- **Automated (Python)** — During primary preparation, `--argocd-manage` pauses auto-sync on ACM-touching Applications on both hubs. Run it separately from `--validate-only`.
- **Ansible:** Enable Argo CD management in the collection switchover or restore-only workflow so `argocd_manage` runs before activation.

**Resume (only after Git/desired state reflects the new hub):**
- **Standalone (Python):** `python acm_switchover.py --argocd-resume-only --primary-context <p> --secondary-context <s>` (cannot be used with `--validate-only`, `--decommission`, `--setup`, or `--argocd-manage`)
- **Ansible:** `ansible-playbook tomazb.acm_switchover.argocd_resume`

**Decision:** If the report shows ACM-touching Applications → advise pausing before Step 1. If pausing is skipped, warn that GitOps may re-apply Git state and undo pause-backup, disable-auto-import, or activation changes. Do not resume until Git reflects the new primary.

---

### ACM 2.14+: Auto-Import Strategy Check

```bash
oc get configmap import-controller-config -n multicluster-engine -o yaml 2>/dev/null \
  || echo "ConfigMap not found - using default ImportOnly"
```

**Note:** Default `ImportOnly` is correct for most cases. Document if `ImportAndSync` is set.

**If ImportOnly is in effect and you expect clusters to re-import on the destination hub:**
- Prefer **immediate-import** annotations for non-local clusters (per runbook)
- Use `ImportAndSync` only when you plan a future switchback, and remove it after activation

```bash
# Apply immediate-import to all non-local clusters (destination hub)
oc get managedcluster.cluster.open-cluster-management.io -o name --context <secondary> | \
  grep -v '/local-cluster$' | \
  xargs -I{} oc annotate {} import.open-cluster-management.io/immediate-import='' --overwrite --context <secondary>
```

---

## Go/No-Go Decision

Present summary to operator:

| Check | Status | Notes |
|-------|--------|-------|
| preserveOnDelete | ✅/❌ | |
| Backups complete | ✅/❌ | |
| Identical supported ACM versions including patch | ✅/❌ | |
| OADP ready (both hubs) | ✅/❌ | |
| Passive sync (Method 1) | ✅/⚠️/❌ | |

**Final Decision:**
- ✅ All green → **GO** — Proceed with switchover
- ⚠️ Warnings present → **CONDITIONAL GO** — Document risks, get approval
- ❌ Any blocker → **NO-GO** — Resolve issues first

---

## Automated Alternative

Suggest using the automated script:

```bash
./scripts/preflight-check.sh \
  --primary-context <primary> \
  --secondary-context <secondary> \
  --method passive  # or "full" for Method 2
# Argo CD detection runs automatically; use --skip-gitops-check to disable
```

---

## Next Steps

Based on method chosen:
- **Method 1**: Proceed to [pause-backups.skill.md](pause-backups.skill.md)
- **Method 2**: Proceed to [activate-full-restore.skill.md](activate-full-restore.skill.md)
