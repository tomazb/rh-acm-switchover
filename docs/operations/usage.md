# ACM Switchover - Detailed Usage Examples

## Complete Switchover Workflow

### Step 1: Pre-Validation

Before attempting any switchover, always run validation first:

```bash
python acm_switchover.py \
  --validate-only \
  --primary-context primary-acm-hub \
  --secondary-context secondary-acm-hub \
  --method passive \
  --old-hub-action secondary
```

Preflight automatically checks whether the Argo CD Application API is served on each hub. Use `--skip-gitops-check` to disable all GitOps detection including Argo CD deep dive.

Note: `--secondary-context` is required for switchover operations unless you are using `--decommission` or `--setup`.
For `--setup`, `--include-decommission` is only valid with `--role operator` or `--role both`, and should be used only when the generated operator kubeconfig must support teardown workflows.

**What this checks:**
- Primary and secondary context names differ, and their fresh live
  `kube-system` Namespace UIDs prove they are different physical clusters
- ✓ Required namespaces exist on both hubs
- ✓ ACM versions match between hubs
- ✓ Each hub's ACM minor has a pinned controller contract; any other minor (for example 2.13 or
  5.1), or a hub without exactly one MultiClusterHub, fails preflight before any change; primary
  preparation and activation decide it again at every entry, so a resumed run is refused before
  their own writes. A retry's Argo CD re-pause after a failure rescue is not gated and runs first.
  See
  [accepted ACM minors](../reference/validation-rules.md#8-acm-minor-controller-contract)
- ✓ OADP operator installed on both hubs
- ✓ DataProtectionApplication configured correctly
- ✓ Latest backup completed successfully
- ✓ Secondary hub Backups eligible for activation
- ✓ **CRITICAL**: All ClusterDeployments have `preserveOnDelete=true`
- ✓ Passive sync restore is current (Method 1 only)
- ✓ ACM Observability detected (if present)
- ✓ GitOps marker detection warnings for ArgoCD/Flux (unless `--skip-gitops-check`)
- ✓ Automatic Argo CD API discovery and ACM-impact summary on both hubs

Note: GitOps marker detection is heuristic. The generic label `app.kubernetes.io/instance` is flagged as `UNRELIABLE` when present and should not be treated as a definitive GitOps signal.

**Expected output:**
```
Pre-flight Validation Summary: 15/15 checks passed
All critical validations passed!
```

If any critical validations fail, **DO NOT PROCEED** until issues are resolved.

For a normal two-hub run, matching context names fail immediately. Different
context names or kubeconfig files can still address the same physical
Kubernetes cluster. The CLI also fails closed when the fresh live UID values
match or either UID cannot be read. This is not a checkpoint reset control.
Resume continues to validate each stored role identity against its current UID,
and the cross-role guard adds the same-run distinctness check before mutation.
Restore-only remains secondary-only and standalone decommission does not use
this two-hub predicate.

### Step 2: Dry-Run

Preview exactly what the script will do:

```bash
python acm_switchover.py \
  --dry-run \
  --primary-context primary-acm-hub \
  --secondary-context secondary-acm-hub \
  --old-hub-action secondary \
  --method passive
```

**What you'll see:**
- All planned actions (patch, create, delete operations)
- No actual changes will be made
- Python keeps rehearsal state in memory. An existing state file stays byte-for-byte intact
  even if the process is interrupted, and dry-run leaves a missing state file absent.
  The run still uses the state-file lock and can produce a report in `--report-dir`.
- Gives confidence in what will happen

**Sample dry-run output:**
```
[DRY-RUN] Would patch backupschedules/schedule-rhacm with: {'spec': {'paused': True}}
[DRY-RUN] Would patch managedclusters/cluster-1 with annotations
[DRY-RUN] Would scale statefulset observability-thanos-compact to 0 replicas
```

### Step 3: Execute Switchover

When ready, execute the actual switchover:

```bash
python acm_switchover.py \
  --primary-context primary-acm-hub \
  --secondary-context secondary-acm-hub \
  --method passive \
  --old-hub-action secondary \
  --verbose
```

**The `--old-hub-action` parameter is required** (unless `--decommission`, `--setup`, `--restore-only` or `--argocd-resume-only`) and controls what happens to the old primary hub:
- `secondary`: Set up passive sync restore for failback capability (recommended)
- `decommission`: Remove ACM components from old hub automatically
- `none`: Leave unchanged for manual handling

**Destination-observability gate.** Before observability is deleted on the old hub, the tool
re-reads both hubs live and refuses the deletion when the destination hub has no observability
(metrics continuity would end) or when the destination cannot be read at all. The two refusals are
never conflated. `--acknowledge-observability-not-migrated` converts only the first one — a
destination positively proven to have no observability — and is valid only with
`--old-hub-action decommission`; it is rejected with `--decommission`, `--validate-only`,
`--restore-only`, `--setup`, `--argocd-resume-only`, and when the gate would pass anyway. It never overrides an unverifiable or
partially present destination. The gate result is never persisted: every run and every resume
re-proves it live. A dry run evaluates the gate on the `--old-hub-action secondary` observability
teardown; the `--old-hub-action decommission` preview is skipped, so it does not evaluate the gate.
`--old-hub-action secondary`'s observability teardown is gated the same way as decommission's, with no
`--acknowledge-observability-not-migrated` override available on that path — the flag is valid only with
`--old-hub-action decommission`.

**Timeline (typical execution):**
- Pre-flight validation: 2-3 minutes
- Primary preparation: 1-2 minutes
- Activation: 5-15 minutes (waiting for restore)
- Post-activation: 10-15 minutes (cluster connections)
- Finalization: depends on BackupSchedule cadence (typical 5-10 minutes; longer for hourly/daily schedules)
- **Total: ~30-45 minutes**

Kubernetes API requests made by the Python workflow are bounded with explicit
per-call timeouts. The default API request timeout is 30 seconds; transient
5xx/429 and network timeout errors still use the existing retry policy.
Polling waits cap each sleep to the remaining timeout budget, so a final poll
interval cannot overshoot the configured phase deadline.

Release 1.7.10 also adds collection-side klusterlet request and worker future
timeouts, plus release parity guardrails for switchover, restore-only,
decommission, RBAC/bootstrap, checkpoint, and report artifacts.

> **Safety warning:** Do **NOT** re-enable Thanos Compactor or Observatorium API on the old hub after switchover.
> Both hubs share the same object storage backend; re-enabling on the old hub can cause data corruption and split-brain.
> Only re-enable on the old hub if you are switching back and have shut down these components on the current primary first.

**Argo CD / GitOps:** If you use Argo CD to manage ACM resources, enable `--argocd-manage` so the tool pauses auto-sync on ACM-touching Applications during primary prep (on both hubs). Applications are left paused after switchover; resume only after updating Git/desired state for the new hub, using `--argocd-resume-only` as a standalone step. Managed pause fails closed for ApplicationSet-managed child Applications, child Applications whose parent Application can restore auto-sync, auto-sync Applications whose reported `status.resources` cannot show ACM impact, and Applications that still have auto-sync after a post-patch re-read.

Resume treats already-resumed apps (pause marker missing) as idempotent no-op, and fails if an app is still paused by a different run or cannot be restored for other actionable reasons.

In a direct Collection `argocd_manage` resume, set public
`acm_switchover_argocd.mode` to `resume` and pass `_argocd_discover_hub` as
`primary` or `secondary` in the `vars:` of the `include_role` task; supplied as
an extra var it is refused (#517). Direct pause and discovery default to
`primary`. In `execute` mode, entering `roles/argocd_manage/tasks/pause.yml` or
`resume.yml` alone via `tasks_from` without that role entry's own discovery is
refused (#517). For every cluster request, supply both `kubeconfig` and
`context` under the selected entry in `acm_switchover_hubs`.

For the Ansible collection, `playbooks/argocd_resume.yml` can reload the pause
`run_id` from the configured checkpoint. When it does, the playbook validates
the checkpoint's stored hub contexts and live cluster UIDs against freshly read
`kube-system` namespace UIDs before running any resume patch. If both hubs are
provided, normal and explicitly swapped primary/secondary contexts are accepted
only when the stored context and UID pairs match. Its final
`acm_switchover_argocd_resume_result` reports `restored_by_hub` for primary and
secondary plus a once-derived `restored` total; only patch results whose
`changed` value is exactly Boolean `true` are counted.

Collection resume is fail-closed on unresolved obligations (ADR-0001): it
fails when a pause `run_id` is recorded but the Application CRD is not visible
on the hub, and it refuses to patch any Application whose matching pause
marker lacks a recoverable `original-sync-policy` annotation — that is the
signature of a Python-paused Application, which must be resumed with
`acm_switchover.py --argocd-resume-only`.

**State file tracking:**
The script creates `.state/switchover-<primary>__<secondary>.json` tracking progress:
```json
{
  "version": "1.0",
  "current_phase": "post_activation_verification",
  "completed_steps": [
    {"name": "pause_backup_schedule", "timestamp": "2025-11-18T10:15:00Z"},
    {"name": "disable_auto_import", "timestamp": "2025-11-18T10:16:30Z"},
    ...
  ]
}
```

### Step 4: Resume from Interruption

If the script is interrupted (Ctrl+C, network issue, etc.), simply re-run the same command:

```bash
# Same command as Step 3 - it will resume automatically
python acm_switchover.py \
  --primary-context primary-acm-hub \
  --secondary-context secondary-acm-hub \
  --method passive \
  --old-hub-action secondary \
  --verbose
```

The script will:
- Load state from `.state/switchover-<primary>__<secondary>.json`
- Skip already-completed steps
- Continue from the last successful step

**Example resume output:**
```
Step already completed: pause_backup_schedule
Step already completed: disable_auto_import
Step already completed: scale_down_thanos
Continuing with: verify_passive_sync
```

A state file written by an affected pre-fix build can carry a klusterlet verification marker of
unknown provenance. Before resuming such a state at or beyond finalization, read the
[Legacy Python klusterlet checkpoint hold](#legacy-python-klusterlet-checkpoint-hold). The tool
logs a warning when it detects the marker, but it does not stop the run.

#### Hub identity binding on resume

State files record each hub's **live cluster UID** (the UID of the
`kube-system` namespace) in addition to the context name. On every resume the
tool re-reads the live UIDs and compares them to the stored values. Resume
fails closed before any mutation if:

- A stored UID no longer matches the cluster behind the same context name
  (kubeconfig was edited, context was repointed at a different cluster, or
  cluster was rebuilt).
- The state file is missing hub identity data for an in-progress switchover
  (legacy state predating UID binding).
- The live cluster cannot expose a UID (e.g. `kube-system` not readable).

Recovery options:

- **Different cluster on purpose**: re-run with `--reset-state` after manual
  verification to start fresh against the new cluster.
- **Legacy state file**: re-run with `--force` to bind the existing state to
  the current hubs **only after** manually confirming the clusters match the
  intent of the original run.

This protects against silently resuming a partially completed switchover on
the wrong cluster when contexts are reused.

#### Migration journal on resume

Activation records a **migration journal** in the state file (`config.migration_backups`)
before it mutates any Restore. From then on the journal is one fixed migration: every
retry and resume reuses it, re-reads the frozen Backups and the journaled Restore
strictly, and never freezes newer Backups (see [Migration evidence](#migration-evidence)).
A resume refuses when the live ACM minor version or the activation method no longer
matches the journal.

- `--force` never discards a journal. For an active journaled state, a failed state
  with no resumable phase, a context mismatch, or missing contexts refuses the implicit
  reset with a message pointing at `--reset-state`.
- A stale COMPLETED state refuses unchanged, with or without `--force`. The completed
  assessment cannot authorize reset or replay. Preserve it for
  [read-only assessment](#backup-continuity-and-historical-checkpoints).
- `--reset-state` remains the explicit fresh-run boundary. It deletes the journal along
  with the rest of the state; a later run freezes a new migration.
- A resume at finalization whose journal lacks `restore.completed_at` or
  `post_activation.completed_at` refuses with
  `Migration evidence refused (restore_not_completed: …)` or
  `(post_activation_not_completed: …)`. The migration journal is unchanged, and a plain
  re-run refuses again. A recorded Argo CD re-pause marker is honored first: the re-pause
  runs and clears the marker before the refusal, so Argo CD stays paused while you recover.
  The message gives this recovery:

  > The migration journal is unchanged. For missing post-activation completion, set
  > `current_phase` to `post_activation_verification`. For missing Restore completion, set
  > it to `activation` and remove only the `completed_steps` entry named
  > `wait_restore_completion`, if present. Preserve the migration journal, mutation markers,
  > and Argo CD re-pause marker. Re-run with the same arguments; the tool must establish the
  > missing evidence from fresh reads. Do not synthesize completion timestamps or replace
  > frozen Backup identities. Missing accepted-mutation evidence requires operator
  > reconciliation. `--reset-state` deliberately discards the transaction.

  If the message says the journal is invalid, repair the journal in the state file, without
  synthesizing completion timestamps or replacing frozen Backup identities.

⚠️ **`--reset-state` also destroys durable MultiClusterObservability teardown
records.** `--reset-state` removes the whole state file, including the durable
per-resource teardown records (`delete_started` → `cr_absent` → `drain_pending`
→ `drained` → `completed`) that back the guarded MultiClusterObservability
delete. Resetting state between a failed drain and its rerun forfeits the
remembered drain obligation: a post-reset run that finds the resource absent
cannot distinguish "already deleted" from "never attempted" and takes the
clean-skip path. Retry — which resumes the retained record — is the normal
recovery path; reach for `--reset-state` only when deliberately abandoning
those obligations — the same discard the collection's own full
`checkpoint.reset` warning describes later in this document. `--force` does
not discard teardown records.

## Method Comparison

### Method 1: Continuous Passive Restore (Recommended)

**Use when:**
- You have passive sync already configured and running
- You want minimal downtime
- Secondary hub has been continuously syncing backup data

```bash
python acm_switchover.py \
  --primary-context primary-acm-hub \
  --secondary-context secondary-acm-hub \
  --method passive \
  --old-hub-action secondary
```

**Activation options (Method 1):**
- **Default (Option A):** Patch the passive sync restore in place.
- **Option B:** Delete passive sync and create `restore-acm-activate`:

```bash
python acm_switchover.py \
  --primary-context primary-acm-hub \
  --secondary-context secondary-acm-hub \
  --method passive \
  --activation-method restore \
  --old-hub-action secondary
```

> **Note:** The restore controller may briefly treat a deleted passive restore as still active.
> The tool deletes the passive sync Restore under its UID and resourceVersion, waits for the
> deletion to propagate, and only then creates `restore-acm-activate`. If that create is not
> accepted, nothing is rolled back or recreated automatically: the error says whether the
> passive sync Restore was already deleted, and a re-run re-proves the destination hub from
> the migration journal (a `restore-acm-activate` the failed attempt left behind is refused as
> unowned, otherwise the create is repeated). If you run this manually, wait for deletion to
> complete before creating the activation restore.

> **Which Restore is deleted:** the newest sync-enabled Restore, if any, whatever its name
> (reserved names included), and the same applies to `--method full` and `--restore-only`. See
> [Restores the tool deletes or replaces](#restores-the-tool-deletes-or-replaces).

> **Passive Restore requirements (hard fail-closed):** Preflight and activation
> require a sync-enabled passive Restore — one whose
> `spec.syncRestoreWithNewBackups` is `true`. If no such Restore exists on the
> secondary, preflight fails and activation refuses to proceed; there is no
> name-based fallback (a Restore named `restore-acm-passive-sync` without the
> sync flag is **not** sufficient). Create or repair the sync-enabled Restore
> on the secondary before re-running.
>
> Before activation, the passive sync Restore counts as ready in phase `Enabled`,
> `Finished`, `Completed` or `Running`, or in `FinishedWithErrors` **only** when every
> reported error message matches the exact pattern `ManagedCluster <name> already available`.
> That allowance covers only this readiness check. The activation completion proof never
> accepts `FinishedWithErrors` or `Completed`: the activated ACM Restore must reach `Finished`
> (a patched passive sync Restore may also be `Enabled`, and only with the complete Velero
> child proof), and every required Velero child Restore must be `Completed`.
>
> **Note:** `--activation-method` applies only to `--method passive`.
> When `--min-managed-clusters` is omitted, the tool derives the expected non-local
> ManagedCluster names/count from primary preflight and enforces that set after
> activation. Preflight derives that set only from a positively complete, strictly read
> primary ManagedCluster inventory: an unreadable or unserved ManagedCluster API, an incomplete
> read, a ManagedCluster without a name, or a repeated name fails preflight
> (`ManagedCluster inventory`) instead of deriving zero expected clusters. In `--restore-only` mode, omitted `--min-managed-clusters` defaults
> to at least one restored non-local ManagedCluster because no primary inventory is
> available (the collection likewise never derives restore-only names or a count from its
> `acm_switchover_managed_clusters` klusterlet map). An explicit `--min-managed-clusters N` (`N` non-negative) is an
> **additional** count floor: it replaces the derived count, never the derived names,
> which stay enforced. Explicit `0` therefore permits an empty destination only when
> no expected name exists (for example in `--restore-only`). To lift the name check
> itself, use the audited waiver described under [Migration evidence](#migration-evidence).

Python and Collection preflight use that same strict primary inventory to check managed-clusters
backup completion and whether a joined cluster was imported after the latest backup. If the
inventory cannot support those checks, both report a critical validation error. Restore a complete,
readable ManagedCluster inventory on the primary hub and re-run preflight. A confirmed inventory
with no joined non-local clusters passes the backup checks. Restore-only skips the primary checks.

### Legacy Python klusterlet checkpoint hold

The [approved bounded #352 change](https://github.com/tomazb/rh-acm-switchover/issues/352#issuecomment-6216683521)
uses `verify_klusterlet_connections_v2` at both Python post-activation call sites.
On normal entry into `post_activation_verification`, including a failed retry attributed
to that phase, the old `verify_klusterlet_connections` entry cannot skip the current gate.
The tool keeps that historical entry and all unrelated steps. It records the new entry
only after the gate returns successfully. A later retry with the new entry keeps the
existing skip behavior. Neither entry proves a fresh observation on every invocation,
and the documented non-fatal skips below still apply.

Before resuming a checkpoint across this change, preserve a copy and inspect its JSON:

- The pre-fix build logged `Could not load kubeconfig, skipping klusterlet verification`
  when it skipped the check. If the original run's logs are available, that line is the one
  concrete clue that the unversioned marker was written without a real verification. Its
  absence does not prove a genuine pass.

- In `completed_steps`, identify entries whose `name` is
  `verify_klusterlet_connections` and whether `verify_klusterlet_connections_v2` is absent.
  An unversioned entry cannot distinguish a genuine pass from a historical silent skip.
  `tool_version: "1.7.10"` does not distinguish the affected unreleased dev builds.
- Check `current_phase`. If it is `failed`, inspect `errors` to establish the failed
  phase. The automatic recheck applies only when the normal runner enters
  `post_activation_verification`, including forward entry from activation.
- Inspect `config.migration_backups`, its `schema_version`, `restore.completed_at`, and
  `post_activation.completed_at`. A usable schema-2 completed-Restore journal can coexist
  with the unsafe old marker. Journal-free states from released versions through 1.7.10
  already refuse execute-mode entry with `journal_required`; malformed or incomplete
  journals also refuse. Do not manufacture a journal to resume them.

For an applicable post-activation retry with a valid journal, correct kubeconfig and read
access first, retain the journal and step history, and resume with the same arguments.
The current gate may discover a wrong hub and invoke its existing guarded remediation.
It must succeed before the new marker and post-activation completion can be recorded.

**Operator hold for checkpoints beyond post-activation.** If the checkpoint is at
`finalization`, failed at finalization, or `completed`, and the old marker's provenance is
unknown, stop before further operational work and obtain an operator assessment of its
history and current cluster state. This change does not revisit those phases or make
those checkpoints safe. An already recorded `post_activation.completed_at` may itself
have followed a skipped gate; the existing journal barrier does not prove the marker's
provenance. A recent completed run remains a no-op.

Do not remove markers, rewind a phase, reset the state, synthesize evidence, or downgrade
as a generic remedy. Finalization may already have performed cleanup or old-hub actions.
The missing-journal-completion guidance above does not authorize recovery of this
unknown-provenance case. Any phase re-entry or recovery procedure needs a separate
operator decision.

**Runtime warning.** When a run resumes at `finalization` (including a failed state whose
last error was in finalization) or reaches the `completed` no-op banner, and
`completed_steps` has the unversioned `verify_klusterlet_connections` entry without
`verify_klusterlet_connections_v2`, the tool logs one warning that the marker is of unknown
provenance and points to this section. `--validate-only` is not a resume and does not warn. The
warning is informational only. The run then
proceeds exactly as before: the tool does not refuse, rewind, or re-verify the marker, and
there is no automatic re-verification at these phases. The hold above stays in force.
Tracking: [#352](https://github.com/tomazb/rh-acm-switchover/issues/352). The separate [#362 endpoint freshness issue](https://github.com/tomazb/rh-acm-switchover/issues/362)
is outside this change.

**Recognising an affected Collection checkpoint.** The Collection has no per-check marker.
A checkpoint is exposed if it was written by a Collection build earlier than commit
`39e0700e` (R4-06 PR 2, merged 2026-10-15) and `post_activation` is in `completed_phases`.
Before that commit the probe reported an undeterminable expected endpoint as a non-fatal
`skipped` result (`expected_import_secret_missing`), so the phase could complete without a
real wrong-hub check. A completed phase is skipped on resume with no new probe, and the
Collection emits no runtime warning. Treat such a checkpoint under the same hold.

**Preflight managed-cluster RBAC.** During switchover, Python reuses the strict primary hub
inventory and loads the validated `KUBECONFIG` merge. For each non-local ManagedCluster, it
selects a context by API URL and checks the operator's permissions in
`open-cluster-management-agent`. A cluster with no matching context is skipped and named in the
report. An ambiguous context, an unusable URL or kubeconfig, a failed probe, or a denied
permission stops preflight. The checks run with `--dry-run` and `--validate-only`.
`--skip-rbac-validation` skips the hub and spoke RBAC checks. Python restore-only records the
spoke check as skipped because it has no primary inventory. See
[Managed-Cluster (Spoke) RBAC Preflight](../reference/validation-rules.md#10-managed-cluster-spoke-rbac-preflight).

**Post-activation klusterlet remediation:**
After activation, the tool verifies that managed clusters are joined and
available, then checks whether each reachable klusterlet still points at the old
hub. Wrong-hub klusterlets are remediated by re-applying the new hub bootstrap
kubeconfig and restarting the klusterlet deployment. The remediation is then
re-checked; a failed remediation or a klusterlet that still points at the wrong
hub fails post-activation instead of reporting success.

Clusters without a managed-cluster kubeconfig are explicitly skipped for direct
klusterlet probing/remediation. That skip is non-fatal only when the
ManagedCluster readiness checks already passed; if the same cluster remains not
joined or unavailable, the post-activation ManagedCluster gate still fails.
Python post-activation also treats a missing klusterlet hub secret, a hub
kubeconfig without a `server`, and unreadable embedded kubeconfig YAML as
non-fatal skips (the collection reports unreadable embedded YAML as `failed`).
A `server` that is present but empty, not a string, or not a valid URL is
`endpoint_malformed` (below), not a skip. Managed-cluster client construction
failures, non-404 secret API errors, transport failures, and unexpected probe
exceptions fail post-activation.

**Endpoint identity.** Before a managed cluster is inspected, both form factors
prove which cluster they are about to reach and which hub that cluster should
use:

- The cluster's API URL is the first non-empty
  `spec.managedClusterClientConfigs[].url` of its ManagedCluster, read fresh.
  Without a usable URL the cluster fails with `endpoint_unavailable` (or
  `endpoint_malformed`). No context is ever chosen from the cluster's name, and
  nothing is inspected or changed.
- The expected hub is the API server in the cluster's `<cluster>-import`
  bootstrap kubeconfig on the new hub, which is the value remediation writes.
  The Python CLI used to expect the server of `--secondary-context` instead.
  Two consequences: a cluster with no usable import secret now fails with
  `expected_endpoint_unavailable` (or `expected_endpoint_malformed`) instead of
  passing; and a klusterlet that points at a genuinely different host from the
  import secret is remediated, as the collection already did.
- Endpoints are compared as complete normalized URLs: scheme, host
  (case-insensitive, IPv6 in canonical form), port (a default port equals an
  omitted one) and path (a trailing `/` is not significant). A URL with
  userinfo, a query or fragment, an invalid port or host, or a bad percent
  escape is rejected, and rejected values are never echoed in logs or results.
- A klusterlet whose hub differs from the expected hub only in scheme, port or
  path, or that the previous hostname-only comparison treated as the same hub
  (for example two IPv6 literals in the same `2001:` block), is **unverified**,
  with reason `endpoint_mismatch_unverified`. It is never reported verified and
  never remediated automatically: it needs operator review, and there is no
  bypass flag. Only a different host is `wrong_hub` and remediated.
- Every spoke client must be bound to the proven URL before anything is read
  through it; otherwise the cluster is unverified with `client_endpoint_mismatch`.
- Any unverified, failed or timed-out cluster fails the step **before any
  remediation in the run**, so a genuine wrong-hub cluster in the same run is not
  remediated until every cluster is proven. The step is not recorded as
  complete, and a resume re-evaluates every cluster.

Python selects a spoke context from the validated `KUBECONFIG` merge: the
context whose cluster `server` equals the cluster's API URL. Several contexts on
one cluster entry (for example per-role users such as `managed1:operator` and
`managed1:validator`) select the first in `KUBECONFIG` order. Two different
cluster entries with the same server give `context_ambiguous`. A context with
the same host but a different scheme, port or path gives
`endpoint_mismatch_unverified`. No matching context at all remains the
documented non-fatal skip.

Python reads a fresh complete strict ManagedCluster inventory at klusterlet target
selection. If any cluster needs remediation, it reads the complete inventory again
after classification and before dispatching any remediation worker. Every selected
non-local name, UID and normalized API URL must still match, including verified or
skipped peers. Missing identity, added or disappeared clusters, replacement UIDs,
changed endpoints, or an unsuccessful inventory read refuse the whole batch with
zero spoke writes and no completion marker. Retry to discover and verify the current
targets. A run with no remediation does not newly require UIDs. Status,
resourceVersion, list order and normalized-equivalent URL spelling do not cause refusal.
The original context and credential snapshot remain selected throughout the attempt.

This final inventory read establishes a fresh batch boundary. Changes after that
read can still race worker execution; it is not an atomic transaction across the
hub inventory and spoke writes.

The collection never discovers contexts: `acm_switchover_managed_clusters` maps
each cluster to one kubeconfig file and, optionally, a context. Every mapped
file is validated like the Python merge. The selected context's server must equal
the ManagedCluster's API URL, or the cluster fails with
`target_identity_mismatch` (a different host) or `endpoint_mismatch_unverified`.
Other per-cluster failures are `context_missing`, `context_ambiguous` (no context
mapped and no `current-context`), `kubeconfig_duplicate_conflict`,
`kubeconfig_load_failed (<reason>)` and `kubeconfig_path_unsupported` (a mapped
path containing `:`). A mapping alone is never treated as proof of which cluster
a context reaches.

The collection's remediation reads the ManagedCluster URL and re-checks the hub
in the same invocation, and changes only a cluster it has just found
`wrong_hub`. A cluster that cluster verification reports as pending is no longer
remediated for being pending. If any cluster in the batch is unproven, no
cluster is changed: genuine wrong-hub peers report
`remediation_blocked_by_unproven_cluster`.

**Spoke client credentials.** Every client for a managed cluster is built from a
snapshot of the selected kubeconfig context, captured once per run (per module invocation
in the collection) and never re-read, so a credential file replaced or deleted during the
run cannot change who the tool authenticates as:

- every file-backed credential (`certificate-authority`, `client-certificate`,
  `client-key`, `tokenFile`) is read once, when the cluster is selected, and must be a
  regular, non-empty file within the kubeconfig size limit. A credential path that is
  itself a symbolic link (its parent directories resolve normally), a directory, FIFO or
  device, or an empty, oversized or unreadable file is refused (`credential_symlink`,
  `credential_not_regular`, `credential_empty`, `credential_oversized`,
  `credential_unreadable`). Relative paths resolve against the file that defined the entry;
- an inline `token` wins over `tokenFile`. A token file is read as strict UTF-8 with
  trailing whitespace removed. An empty token, an empty `*-data` field, or `*-data` that is
  not valid base64 is refused;
- a user with an `exec` credential plugin or an `auth-provider` is refused
  (`exec_credential_unsupported`, `auth_provider_unsupported`): their credentials are
  produced when the client is built, outside anything that was checked. A context that
  names a user that does not exist, a user without a usable credential (a token, a basic
  username/password pair, or a client certificate with its key), or a malformed basic pair
  is refused (`credential_unsupported`): an anonymous client is never built;
- TLS verification must be provable: `insecure-skip-tls-verify` must be absent or the
  boolean `false` (the Kubernetes client treats the string `"false"` as true), and an `http`
  server, `tls-server-name` or `proxy-url` is refused (`tls_verification_unproven`).

A refused credential makes that cluster unverified before any client exists. The captured
certificates and key are written to `0600` files in a private `0700` temporary directory
for the duration of the step (the collection: of the module invocation) and the directory
is removed afterwards, including on failure, once every worker has finished. The token is
passed in memory. Captured credential content never appears in logs, results or the state
file.

Recovery:

- `endpoint_unavailable`: the ManagedCluster has not registered its API URL yet.
  Check `oc get managedcluster <name> -o jsonpath='{.spec.managedClusterClientConfigs[*].url}'`,
  wait for the klusterlet to report it, and re-run. In the collection you may
  instead remove the cluster's `acm_switchover_managed_clusters` entry: the
  cluster is then skipped, and the ManagedCluster readiness gate still applies.
- `endpoint_mismatch_unverified`: compare the `server` in the klusterlet's
  `hub-kubeconfig-secret` with the one in the `<cluster>-import` bootstrap
  kubeconfig. If they name the same hub, correct whichever is wrong outside this
  tool, then re-run.
- `expected_endpoint_unavailable`: the new hub has no usable import secret for
  the cluster yet. Wait for the import controller to create it, then re-run.
- `import_secret_forbidden`: the new hub refused the read of Secret
  `<cluster>/<cluster>-import` (HTTP 403). The baseline operator role does not grant
  it; apply the opt-in import Secret read extension on the new hub
  (`setup-rbac.sh --include-import-secret-read`, Helm
  `rbac.includeImportSecretReadClusterRole=true`, or `rbac_bootstrap` with
  `include_import_secret_read: true`; see
  [RBAC requirements](../deployment/rbac-requirements.md#optional-import-secret-read-extension)),
  then re-run. Preflight reports the missing grant before the switchover when
  managed clusters are mapped.
- A credential reason (`exec_credential_unsupported`, `tls_verification_unproven`, and
  so on): give the tool a kubeconfig context for that cluster with a static credential
  (a token, or a client certificate and key) and verifiable TLS, then re-run.

The local kubeconfig that Python uses to find managed-cluster contexts is loaded
fail-closed. Every file named in `KUBECONFIG` (or `~/.kube/config` when
`KUBECONFIG` is unset) must exist, be readable, be at most the size limit
(10 MiB; `ACM_KUBECONFIG_MAX_SIZE` can raise or lower it but not disable it),
parse as YAML without duplicate keys, `<<` merge keys, sets or recursive
aliases, and have a valid kubeconfig structure (an absent or `null` section and
an empty `user`/`cluster` in a context are accepted as kubectl writes them).
The `Kubeconfig load` preflight check and the post-activation klusterlet step report
violations as `kubeconfig_load_failed (<reason>)` (reason one of `missing`, `unreadable`, `oversized`, `yaml_invalid`,
`duplicate_yaml_key`, `structure_invalid`). A cluster, context or user name
defined more than once across the whole `KUBECONFIG` chain is used once when
every definition is identical, and fails the step with
`kubeconfig_duplicate_conflict` when they differ; the message locates every
definition by file and position, never by content. The step is not recorded as
complete, so a resume runs it again after you fix the kubeconfig. Remove stale
entries from `KUBECONFIG` rather than relying on them being skipped.

In the Ansible collection, direct klusterlet probes and remediations default to
10 worker threads, 30-second Kubernetes request timeouts, and 180-second
worker future timeout windows for each probe/remediation batch. After remediation,
the post-remediation klusterlet probe waits up to 300 seconds, polling every
10 seconds, for the klusterlet-updated hub kubeconfig secret to converge.
Override these with
`acm_switchover_execution.concurrency.klusterlet_probe_workers`,
`acm_switchover_execution.concurrency.klusterlet_remediation_workers`,
`acm_switchover_execution.timeouts.klusterlet_request_seconds`, and
`acm_switchover_execution.timeouts.klusterlet_worker_seconds`,
`acm_switchover_execution.timeouts.klusterlet_recheck_seconds`, and
`acm_switchover_execution.timeouts.klusterlet_recheck_interval_seconds`.
The two worker counts are capped at 32; a larger value fails the module with an
actionable message.

**Advantages:**
- Faster activation (data already restored)
- Lower risk (passive sync proven working)
- Minimal data loss window

### Method 2: One-Time Full Restore

**Use when:**
- Setting up a new secondary hub
- Passive sync was not previously configured
- You need a complete fresh restore

```bash
python acm_switchover.py \
  --primary-context primary-acm-hub \
  --secondary-context secondary-acm-hub \
  --method full \
  --old-hub-action decommission
```

**Considerations:**
- Longer restore time (all resources restored)
- Needs selectable credentials, resources, and managed-clusters Backups of one generation;
  activation freezes the controller's `latest` choice for each and creates `restore-acm-full`
  with those concrete Backup names, never the `latest` alias
- CleanupBeforeRestore applied
- Deletes the destination's newest sync-enabled Restore, if any, before it creates `restore-acm-full`; see
  [Restores the tool deletes or replaces](#restores-the-tool-deletes-or-replaces)

## Migration Evidence

Activation, post-activation, and finalization share one durable **migration journal**
(`migration_backups`, schema version 2). The Python CLI keeps it in its state file; the
Ansible collection keeps it in checkpoint `operational_data`. The two stores are
independent: each form factor reads and writes only its own journal, and a migration
started by one cannot be resumed by the other. The schema, transitions, reason codes, and
refusals are the same on both sides and are held equal by the root parity tests.

### A recorded journal must belong to this run

Activation, post-activation and finalization prove a recorded journal before any cluster write and
any journal write of the phase. The run's own state file or checkpoint records the phase entry
first, and a pending Argo CD re-pause runs first. The check refuses a journal that:

- is invalid, which includes a journal frozen on a minor this build no longer accepts
  (`malformed_restore`, "restore.acm_minor is invalid") and one whose `controller_contract` is not
  the contract this build's table holds for its minor (`controller_contract_mismatch`);
- was frozen on another ACM minor than the destination hub now runs (`controller_lane_changed`);
- at activation only, records another activation method than this run requests. Post-activation
  and finalization do not compare the activation method.

An invalid journal and a changed minor refuse with the journal validator's code; a method
mismatch names both methods and asks to resume with the original one. A run without a journal is
unaffected.

Which runs make the check:

| Phase | Python CLI | Ansible collection |
| --- | --- | --- |
| Activation | executing runs and dry runs | `execute`, `dry_run` and check mode; `validate` too when the role is called directly |
| Post-activation | executing runs and dry runs | `execute` and check mode; `validate` too when the role is called directly; `dry_run` ends the phase before it reads the hub |
| Finalization | executing runs | executing runs |

A validate-only run (`--validate-only`, or the shipped playbooks in `validate` mode) ends after
preflight and makes no journal check. A finalization preview makes no lane check: its
Restore-cleanup preview reports the predicted step without reading the MultiClusterHub for it.
Other finalization preview steps still read the hub: the CLI lists Restores, and the collection
role reads BackupSchedules and the MultiClusterHub. A preview that refuses writes neither the state
file nor the checkpoint.

In the collection's restore-only playbook, the ordinary Argo CD pause runs only when no journal is
recorded; without one it runs as before. Under a recorded journal it does not run and writes no
pause record; only the re-pause marker of a failure rescue re-pauses the Applications. With no
re-pause marker pending, a retry that turns `argocd.manage` on after the journal exists, or that
follows a manual resume of the Applications, therefore pauses none of them, and the retry goes on
with auto-sync as it is. The CLI's retry does not pause there either: its restore-only pause runs
only at preflight, and a journaled retry does not return there.

To recover, by refusal:

- **Another activation method** (activation only): rerun with the activation method the journal
  records in `restore.mutation_kind`: `passive_patch` is `--method passive`, `passive_restore` is
  `--method passive --activation-method restore`, and `full_restore` is `--method full` or
  `--restore-only` (collection: `acm_switchover_operation.method` and `.activation_method`). No
  reset is needed.
- **A journal frozen on a minor this build no longer accepts:** this build accepts ACM 2.14, 2.15,
  2.16, 2.17 and 5.0, so a journal that a development build froze on ACM 2.12 or 2.13 is refused
  here (`malformed_restore`, "restore.acm_minor is invalid").
  1. Preferred, and only while the destination hub still runs the minor the journal records:
     complete or recover the in-flight migration with the build that froze the journal, then
     upgrade both hubs to a minor this build accepts. Once the hub has been upgraded, that build
     refuses the lane change too, so this option is gone.
  2. Otherwise, including after a hub upgrade: inspect and discard the transaction, below.
- **A destination hub upgraded since the journal was frozen** (`controller_lane_changed`): no build
  resumes the transaction, since the build that froze the journal refuses the lane change too.
  Inspect and discard it, below.

Inspect and discard a transaction:

1. Inspect, by hand, the destination hub's ACM Restore, its Velero Restores, and the
   BackupSchedules on both hubs.
2. Decide where the managed clusters belong. To return them to the original primary hub, follow
   the runbook's [Rollback Procedure](../ACM_SWITCHOVER_RUNBOOK.md#rollback-procedure-if-needed).
3. Discard the transaction with the explicit full reset: Python `--reset-state`, or collection
   `acm_switchover_execution.checkpoint.reset: true`. A collection `reset_from` rewind does not
   help: it refuses an invalid journal and otherwise keeps the journal; only the full reset drops
   it.

Never edit `acm_minor` or `controller_contract` in a journal by hand: that binds frozen evidence to
a controller it was not frozen for.

### What activation freezes

Before any Restore mutation — including the guarded delete of the passive sync Restore for
`--activation-method restore` — activation strictly reads the Velero Backup inventory,
predicts the restore controller's own Backup selection, and durably journals the selected
Backups with their identity and status. What the Restore spec carries depends on the method:

| Method | Restore | Backup fields written |
| --- | --- | --- |
| `--method passive` (patch) | the passive sync Restore, patched under its UID and resourceVersion | ManagedClusters `latest` |
| `--method passive --activation-method restore` | one-shot `restore-acm-activate` | ManagedClusters `latest`; credentials and resources `skip` |
| `--method full` and `--restore-only` | `restore-acm-full` | concrete credentials, resources, and managed-clusters Backup names |

`latest` stays in the spec only where the controller's own selection must run. Every Backup
and Velero child Restore that activation accepts as evidence is concrete and journaled, and
completion re-reads each frozen Backup and fails if it was replaced or its status drifted.
A resume never refreezes: it reuses the journaled Backups even if newer ones exist.

Preflight predicts this Backup selection on the secondary hub and checks the selected Backups
before primary preparation, including in `--validate-only` and `--dry-run`. It reports each
ineligible selection it can identify. If activation refuses the Backup set, unpause the
BackupSchedule if paused and wait for a clean set to sync to the destination hub, or roll back.

On ACM 2.14–2.16 a patched passive sync Restore may also request `CredentialsHive` and
`CredentialsCluster` Velero Restores. Activation predicts both before the patch: reuse of the
frozen credentials Backup (the selector shortcut of the supported Backup schedules) or a
proven "no candidate" is permitted; a selected distinct hive or cluster Backup, or a
prediction that cannot be proven, refuses the patch with no Restore mutation. At completion,
any child Restore of this Restore bound to a dedicated `acm-credentials-hive-schedule` or
`acm-credentials-cluster-schedule` Backup blocks, **including a historical child from before
the patch**. This restricts destination hubs whose passive sync history includes the legacy
three-Backup credentials format: a patch activation cannot complete while such a child of the
passive sync Restore exists.

A resume that finds the Restore mutation recorded but the journal lacking it, or a Restore at
the target name that this run never recorded creating, refuses: the object is never adopted.
Review and delete it, then retry — or start over with `--reset-state` where the message says so.

### Expected ManagedCluster names and the audited waiver

Activation and post-activation each check the expected names derived by preflight and the
count floor (see `--min-managed-clusters` above). `--skip-managed-cluster-expectations`
requests an audited waiver of the **name check only**:

```bash
python acm_switchover.py ... \
  --skip-managed-cluster-expectations \
  --managed-cluster-expectation-waiver-scope both \
  --managed-cluster-expectation-waiver-actor "jane@example.com" \
  --managed-cluster-expectation-waiver-reason "cluster-x retired after preflight" \
  --managed-cluster-expectation-waiver-request-id CHG-1234   # optional
```

- The scope is `activation`, `post_activation`, or `both`; actor and reason must be non-empty.
- A waiver never admits an **empty** destination. With recorded names and
  `--min-managed-clusters 0`, activation and post-activation both refuse a destination that
  has no ManagedCluster at all (`inventory_empty`); a destination with only `local-cluster`
  passes. If the primary genuinely has no clusters left to migrate, re-run preflight so the
  expectation is re-derived from the current primary.
- It is rejected with `--validate-only`, `--decommission`, `--setup`, and
  `--argocd-resume-only`; it is rejected with `--restore-only` in every scope, because restore-only
  records no expected name; and it is rejected when its scope has no expected name to waive.
- It never lifts the count floor, Restore identity, Backup provenance, completion,
  post-activation completion, cleanup recovery or repair, final locator absence, or teardown
  revalidation.
- The waiver is journaled once, when its phase decides the name check (activation journals an
  `activation` or `both` waiver, post-activation a `post_activation` one). A later run must
  repeat the same request or none; a different request is refused.

The collection equivalents are listed in the
[CLI migration map](../../ansible_collections/tomazb/acm_switchover/docs/cli-migration-map.md).

### Finalization order and the Restore-cleanup transaction

Finalization runs in this order on every pass:

1. **Journaled Restore cleanup.** The journal, not a step marker, decides the step. A fresh
   pass revalidates the journaled Restore live (identity, generation, owned spec, cleanup
   policy, child evidence, frozen Backups), records `restore.teardown_revalidated_at`, durably
   records cleanup intent with a new operation ID, then deletes the Restore under its UID and
   the resourceVersion of an immediately preceding strict read. A conflict re-reads and
   retries up to three times. After an accepted delete, absence is polled for at most 300
   seconds of elapsed time, and only a final strict 404 records `completed`.
2. **Old-hub observability teardown** — `--old-hub-action secondary` only, unless observability
   is skipped (`--skip-observability-checks`) or absent; the old-hub evidence gate (below) runs
   first.
3. **BackupSchedule enablement.** Other switchover Restores (other names) keep the existing
   name-based cleanup, but only once the journaled cleanup is terminal; an object at the
   journaled name blocks instead of being deleted. A fresh strict read must prove the
   journaled name absent immediately before the BackupSchedule is enabled. Each proof
   establishes absence only at the instant of the read; it reserves nothing. BackupSchedule
   inventory reads are strict: an unreadable inventory refuses to change BackupSchedules.
4. **BackupSchedule collision repair.** See [below](#backupschedule-collision-repair).
5. Backup and MultiClusterHub verification, auto-import reset.
6. **Old-hub disposition** (`--old-hub-action`), behind the old-hub evidence gate.

### Restores the tool deletes or replaces

Read this before running the tool against hubs that already hold ACM Restores. Both form factors
select Restores by the same rules; where they differ, the difference is stated below. Every
Restore below is in `open-cluster-management-backup`, and the rules go by name, spec and creation
time only: neither form factor checks who created a Restore. For Restores, preflight checks only
that a ready sync-enabled passive Restore exists when the method is passive; it does not look for
Restores that would stop finalization (point 2), so such a Restore is reported only after
activation. List the Restores on each hub first (once per hub context):

```bash
oc get restore.cluster.open-cluster-management.io -n open-cluster-management-backup \
  --context "${HUB_CONTEXT:?Set the verified context for this hub}" \
  -o custom-columns=NAME:.metadata.name,SYNC:.spec.syncRestoreWithNewBackups,PHASE:.status.phase,CREATED:.metadata.creationTimestamp
```

1. **Activation, one-shot paths** (`--method full`, `--restore-only`, and `--method passive
   --activation-method restore`).
   - *Target check.* Activation first reads its own target name (`restore-acm-full`, or
     `restore-acm-activate` for `--activation-method restore`). If a Restore is there, activation
     refuses it as unowned and deletes nothing.
   - *Selection.* It then lists the namespace and selects the newest Restore with
     `spec.syncRestoreWithNewBackups: true` by `creationTimestamp`, whatever its name. Reserved
     names are not excluded: a sync-enabled `restore-acm-activate` or `restore-acm-full` can be the
     selected Restore. The target check and the list are separate reads, so a sync-enabled Restore
     created at the target name between them can also be selected. A tie for the newest timestamp
     refuses before any delete.
   - *Delete.* Before it creates the one-shot Restore, activation reads the selected Restore again
     by name and acts on what that read returns:
     - the listed UID, still `syncRestoreWithNewBackups: true` and in an activation-ready phase
       (see the passive Restore requirements under
       [Method 1](#method-1-continuous-passive-restore-recommended)): it sends a DELETE bound to
       that UID and the resourceVersion of this read. A 404 (the Restore is already gone) counts
       as deleted; a precondition conflict or any other failed DELETE refuses. It then waits
       until the name is absent before the create (another UID appearing there during the wait
       refuses);
     - nothing at the name: it sends no DELETE and continues to the one-shot create;
     - another UID at the name, a sync flag that is no longer `true`, or a phase that is not
       activation-ready: it refuses and sends no DELETE, so that object stays in place;
     - the read fails: it refuses and sends no DELETE.

     With no sync-enabled Restore in the list it sends no DELETE. Restores it does not select on
     this attempt are left in place.
   - *Failure and retry.* If the create then fails, the deleted Restore is **not** recreated. A
     re-run repeats the target check and the selection from the migration journal: it refuses a
     Restore the failed create left at the target name, and otherwise may delete the next newest
     sync-enabled Restore before it creates the one-shot Restore. Once the create is journaled,
     activation deletes nothing more on a resume.
   - The default patch activation (`--method passive`) deletes no Restore at activation.
2. **Finalization on the promoted hub.** Step 1 of the order above deletes the journaled Restore
   through its own transaction (or records an audited repair, see
   [Cleanup recovery and operator repair](#cleanup-recovery-and-operator-repair)): the patched
   passive sync Restore (any name), `restore-acm-activate`, or `restore-acm-full`.
   Then, before BackupSchedule enablement (step 3), finalization lists the namespace. An object at
   the journaled name is never deleted by this cleanup, even when it also matches the rule below:
   it refuses it (`locator_occupied`) before classifying anything. Otherwise finalization
   classifies the Restores it listed: each must be named `restore-acm-passive-sync`,
   `restore-acm-full` or `restore-acm-activate`, or have `spec.syncRestoreWithNewBackups: true`.
   If any listed Restore matches neither, finalization stops with
   `Found unexpected Restore resource(s) blocking BackupSchedule enablement` and sends no DELETE
   in this cleanup; move or delete that Restore, then re-run. If all listed Restores match, it
   deletes each of them [by identity](#deletes-bound-to-the-restore-that-was-read) and waits until
   they are gone. A Restore that could not be deleted does not stop the DELETEs of the others, and
   then stops finalization before the BackupSchedule step.
   - *First pass.* When this stop happens on the first finalization pass, activation and
     post-activation are complete, the journaled Restore cleanup is complete or repaired, and with
     `--old-hub-action secondary` the old hub's observability teardown (step 2) has run where it
     applies. Finalization has not reached its BackupSchedule step or the old-hub disposition on
     this pass. That is not the schedule's live state, which an operator or a controller can
     change: check it with
     `oc get backupschedule -n open-cluster-management-backup --context <new-hub>` before you
     decide how to handle the unexpected Restore.
   - *Later passes.* A retry can find work an earlier pass already did. The Python CLI skips this
     cleanup once BackupSchedule enablement is recorded complete, and skips the old-hub disposition
     once it is recorded complete. The collection repeats this cleanup on every finalization pass
     until finalization completes, so an unmatched Restore that appears before a retry stops that
     pass even when an earlier pass already enabled the BackupSchedule and ran the disposition.
   - *Record.* The Python CLI records the details of each Restore it selects for deletion in this
     step in its state file (`archived_restores`); the collection reports only their names and
     count in its finalization result (`cleanup_restores`).
3. **Old hub kept as `secondary`.** At the old-hub disposition, finalization replaces the old hub's
   `restore-acm-passive-sync` with the standard passive spec (`syncRestoreWithNewBackups: true`,
   `restoreSyncInterval: 10m`, `cleanupBeforeRestore: CleanupRestored`, ManagedClusters `skip`,
   credentials and resources `latest`), whatever the existing object's spec or phase. This step
   deletes and creates that name only; it changes no other Restore on the old hub.
   - *Steps.* Finalization reads the name immediately before it decides; a failed read stops the
     step before any write. If a Restore is there, it deletes it
     [by identity](#deletes-bound-to-the-restore-that-was-read) and waits until it is gone. It then
     sends one create with the standard body and reads the Restore back once. The step succeeds
     only when that read returns the UID of the create's response, no deletion in progress, and
     every field of the standard spec with its requested value; other fields may be present.
     `restoreSyncInterval` may read back as `10m` or `10m0s`: the Restore controller rewrites the
     same duration in its own format.
   - *Failures.* Each of these stops the step with a message that names the reason:
     - *`the name is already taken`*: another client created a Restore after the read. It was
       neither adopted nor changed. Inspect it, and rerun finalization if it may be replaced: the
       rerun deletes it and creates the standard one.
     - *`was not confirmed`*: the create got no definite answer, so the Restore may or may not
       exist. Rerun finalization: it starts from a fresh read and replaces what it finds.
     - *`is not proven after its create`*: the read-back found nothing, another UID, a Restore
       being deleted, or the named fields with other values. Find out what changed the Restore on
       the old hub, then rerun finalization.
   - *Check after every run.* After every switchover with `--old-hub-action secondary`, whatever
     its result, check on the old hub that `restore-acm-passive-sync` exists, that it has
     `spec.syncRestoreWithNewBackups: true`, and which phase it reports:

     ```bash
     oc get restore.cluster.open-cluster-management.io restore-acm-passive-sync \
       -n open-cluster-management-backup \
       --context <old-hub> \
       -o custom-columns=NAME:.metadata.name,SYNC:.spec.syncRestoreWithNewBackups,PHASE:.status.phase
     ```
   - *Resume.* The Python CLI skips this step on a resume once it is recorded complete. The
     collection runs it on every finalization pass until finalization completes, so a re-run also
     replaces a `restore-acm-passive-sync` that an earlier pass created.
   - `--old-hub-action decommission` or `none`, and `--restore-only`, do not run this step.

#### Deletes bound to the Restore that was read

Points 2 (the cleanup before BackupSchedule enablement) and 3 decide from a read. Both form factors
send each DELETE with the UID and resourceVersion of the object they read
([#611](https://github.com/tomazb/rh-acm-switchover/issues/611)), so a Restore that another client
puts at the same name is not deleted. What you see when the Restore changed in between:

| Since the read, the Restore | Finalization | What to do |
|---|---|---|
| was updated, for example its status | reads it again, applies the same rule and retries, at most 4 DELETE attempts | nothing; after 4 conflicts it stops with `changed before each of 4 guarded DELETE attempts`: find out what keeps changing it, then rerun finalization |
| no longer matches the rule of point 2 (its sync flag was turned off) | stops with `Found unexpected Restore resource(s)` and keeps it | move or delete the Restore, then rerun finalization |
| is already gone | continues | nothing |
| was replaced: another UID holds the name, before the DELETE or while finalization waits for the deleted one | stops at once with `was replaced after it was read` and keeps the replacement | inspect the replacement and find out who created it. A rerun reads the hub afresh and applies the same rules to it: it is deleted if it matches point 2, and always in point 3. If you want to keep it, move it before you rerun |

A DELETE without a definite answer (`was not confirmed`) also stops finalization. It was sent once
and is not repeated, also when the API server answered 429 or 503 with `Retry-After`. So does a
failed read (`could not be read`, `Failed to verify deletion`), which includes a reply that names
another Restore or namespace, carries another kind or apiVersion (the object, a list row or the list
itself), has no usable name, UID or resourceVersion, lists one name more than once, or lists the
deleted UID under another name. A redirect of these requests is not followed: it leaves a DELETE or
create unconfirmed and a read failed. If you see one, check that the kubeconfig's `server` is the
API server's own address. None of these counts as deleted. Resolve the cause, then rerun
finalization: it starts from a fresh read.

### BackupSchedule collision repair

Finalization repairs the new hub's BackupSchedule only when it has actually collided
([#341](https://github.com/tomazb/rh-acm-switchover/issues/341)). The Python CLI and the
Collection decide identically from the same declared vectors
(`tests/fixtures/backup_schedule_collision_vectors.json`):

- **The decision reads fresh.** A fresh, strictly complete read of the BackupSchedules on the
  new hub decides. An unreadable inventory fails, and so does a schedule whose `status` is not
  a mapping, whose `status.phase` is not a string, or whose `spec` is not a mapping
  (`backup_schedule_status_malformed`). An unreadable schedule is never treated as "no
  collision".
- **A paused schedule fails** (`backup_schedule_paused`). Finalization needs an enabled
  schedule; unpause it and rerun. A paused schedule is never deleted or re-created.
- **Collision means `status.phase` is exactly `BackupCollision`.** The repair proves the journaled
  Restore name absent, deletes the schedule, waits for the deletion (Python about 30 seconds,
  the Collection about 150 seconds), and re-creates it with the same name, labels, annotations
  and spec. Server-managed metadata and `status` are not copied.
- **The DELETE is guarded by the classified UID.** It carries the UID of the schedule the fresh
  read classified as a UID precondition (Python `delete_custom_resource_preconditioned`, the
  Collection `acm_uid_guarded_delete`). A schedule replaced since that read is never deleted: the
  run fails with "… was not deleted: it is no longer the BackupSchedule classified in
  BackupCollision …; it was left intact. Rerun finalization." Nothing was deleted, so nothing is
  restored and there is no stranded-hub warning.
- **A preview plans only.** Python's dry-run, the Collection's `dry_run` and `validate` modes,
  and native check mode under `execute` read the schedule and report the plan: "Would delete and
  re-create BackupSchedule … (it reports BackupCollision)" or "No BackupSchedule collision
  repair planned: … does not report BackupCollision" (Collection result `planned_action`
  `recreate` or `none`). No delete, wait, write or restoration runs.
  The new hub may have no BackupSchedule before a first switchover. The preview then plans to
  create it from the saved copy of the primary hub's schedule and reports "No BackupSchedule to
  check for BackupCollision" (`planned_action` `none`). Without a saved copy the Collection preview
  of a normal switchover fails. Do not create a schedule on the new hub for the preview: schedules
  enabled on both hubs collide.
- **Any other phase is left alone.** That includes `Enabled`, `New`, `Paused` with
  `spec.paused: false`, `FailedValidation` and a schedule with no status yet: no delete, no
  re-create, no pause/unpause toggle.
- **Every write is create-only and proven by a read-back.** The re-create and the restoration
  use the same write. A fresh strict read of the name comes first, and a schedule still there
  (the deleted original still terminating, or a replacement) is never overwritten. After the
  create, a fresh strict read must show a UID other than the deleted schedule's, no
  `deletionTimestamp`, a phase other than `BackupCollision`, and every saved spec field
  unchanged. Anything else counts as a failed write. The create itself is one POST that is
  never retried, reconciled or turned into an update: a schedule that appears between the
  pre-read and the write makes the POST answer 409, which is a conflict ("the name is already
  taken. It is never adopted."), never an update of that schedule. Python uses
  `KubeClient.create_custom_resource_guarded`; the Collection uses
  `acm_restore_guarded_mutation` with `kind: BackupSchedule`, `action: create`.
- **Every failure after a DELETE that may have deleted goes through one recovery path.** That
  covers a DELETE that failed for any reason other than its UID precondition, a deletion wait
  that fails, times out or sees another schedule, and a failed or unproven re-create. The journaled Restore name is proved absent again, then the saved body
  is written with the same proven write, and the run fails in every case:
  - restoration proven: "The saved BackupSchedule body was restored (uid …); rerun
    finalization";
  - the proof failed: "The restoration was not attempted …", with no write;
  - the restoration failed or is unproven: "Restoring the saved BackupSchedule body also
    failed", including "… is still at the name (…); it was not overwritten" when a schedule is
    there.
- **Failure messages say what to do.** Every failure once the DELETE may have run, except a
  proven restoration, says the new active hub may have no BackupSchedule. It gives the
  `oc get backupschedule` check and the spec to re-create it with. A BackupSchedule spec holds
  no credentials. Python reports API failures by status and reason only; the Collection's
  messages still carry the `kubernetes.core` module text.

Why there is no proactive re-create any more:
- Upstream keeps a schedule in `BackupCollision` until it is deleted and re-created, and has
  already stopped its Velero schedules in that phase.
- Enablement by create already initialises the Velero schedules for this hub.
- On ACM 2.14, unpausing also re-creates them. On 2.15 and later, pause and unpause only
  flip the Velero schedules' `paused` flag.
- An extra pause/unpause, or a re-create of a healthy schedule, therefore buys nothing on the
  default path. On 2.15/2.16 a toggle can even trigger a collision that would otherwise not
  happen.
- The upstream evidence (pinned controller commits) is kept with the 2.0 release evidence for
  #341.

Residual risks:
- **No proactive reset on 2.15/2.16.** A healthy schedule is not reset. If the controller raises a
  collision after finalization has finished, no run repairs it: a completed run does not re-enter
  finalization, and the Python CLI and the Collection do not read the schedule phase afterwards.
  The schedule's Velero schedules are paused by the collision, so backups stop. Only
  `scripts/postflight-check.sh` (and `scripts/discover-hub.sh`) report a schedule in
  `BackupCollision`. Recover by hand as upstream documents and as the postflight check prints:
  delete the BackupSchedule and re-create it from the same spec.
- **A process death between the DELETE and the re-create during a real collision** loses the
  schedule body. The run is resumable but does not re-create it. Re-create it from the old
  hub's schedule. A durable record is tracked in
  [#437](https://github.com/tomazb/rh-acm-switchover/issues/437).

### Backup continuity and historical checkpoints

The [#342 change](https://github.com/tomazb/rh-acm-switchover/pull/369)
requires fresh Backup proof on historical finalization entry and before a successful
completed-state no-op. It preserves the original checkpoint. The separately reviewed
[#367 cadence correction](https://github.com/tomazb/rh-acm-switchover/issues/367)
is integrated. Compatibility acceptance requires the healthy shipped Collection role and
playbook execute paths on both supported Ansible lanes, plus the compatibility
validation and review gates. Local proof-module or completed-no-op results do not
satisfy the shipped execute gate.

Both implementations require a complete strict Velero Backup inventory. An unreadable,
unserved, malformed or incomplete initial inventory refuses before Python can reuse a
recorded name. A positively complete empty inventory is valid. Failed inventory polls
may retry within the existing bound without replacing the validated baseline.

A qualifying ACM-owned Backup has an aware `metadata.creationTimestamp` at or after
the retained enable boundary and no later than the current observation. Start and
completion timestamps cannot establish creation after enablement. Creation alone does not
prove that the Backup ran after enablement either: with shared object storage, Velero's
BackupStorageLocation sync recreates Backups taken elsewhere with a new creation time but
keeps their stored `status`. A Backup's `status.startTimestamp`, when present, must therefore
also be at or after the boundary (#682). Selection skips a Backup that started earlier; a
recorded or selected Backup that started earlier refuses with `backup_predates_enable`. A
`Completed` Backup must have a start time (`invalid_backup_start` otherwise); a pending Backup
that has not started yet has none. Like the creation check, the start check compares cluster
time with the enable boundary recorded on the workstation, with no tolerance. A Backup produced
by the new hub starts after it is created, so the start check refuses nothing the creation check
accepted unless the Velero node's clock is behind the API server's (see #640 for clock skew).
The producing hub's `cluster.open-cluster-management.io/backup-cluster` label is not checked.
Python also refuses a `Completed` Backup that finished longer ago than its cadence-derived age
limit allows (`backup_too_old`); the Collection has no age limit (#375). When the earliest
post-enable Backup (with no recorded name) or a still-existing recorded Backup is proven
ACM-owned, `Completed` with zero errors, and valid in chronology (`creationTimestamp`,
`status.startTimestamp`, and effective completion time all at or after
`backup_schedule_enabled_at`, with completion at or after start) and fails solely that age
threshold, Python rolls forward to the newest qualifying fresh post-enable `Completed` Backup
by effective timestamp and re-verifies it with a strict named read (#238); active finalization
persists the replacement name only after validation succeeds, while entry and completed
assessments stay strictly read-only. A recorded Backup that is missing, unowned, failed,
errored, or carries unparseable or inconsistent chronology still refuses without roll-forward.
Fixed-minute hourly `veleroSchedule` expressions (`<minute> * * * *`, such as `0 * * * *`)
derive a 3600 s interval across Python, the Collection (`4200 s` timeout with completion
grace), and Bash. Each attempt binds
the selected name and UID and rechecks the terminal object for clean `Completed`
status. Pending objects may complete within the existing wait; failure, errors,
disappearance, replacement or unprovable creation refuses. Pending means one of the Velero
Backup phases `New`, `Queued`, `ReadyToStart`, `InProgress`, `WaitingForPluginOperations`
or `Finalizing`: Velero 1.18 (OADP 1.6) queues every Backup in `Queued` and `ReadyToStart`
before it runs. The list follows upstream `backup_types.go` reviewed at Velero v1.18.4 and
recorded in `tests/fixtures/velero_backup_phases.json`. A clean `Completed` is the only
accepted outcome. A selected or recorded Backup in a phase that is neither pending nor
`Completed`, including `FailedValidation` and a status without a phase, is refused with
`backup_not_completed`; one with no status is refused with `invalid_backup_status`. Python
selection skips a Backup in any other phase, including a status without a phase, so
finalization can instead end at the verification timeout; it refuses an ACM-owned Backup with
no status at once with `invalid_backup_status`. Collection selection skips only a Backup
without a phase, which Velero has not started yet, and refuses when the newest other Backup
failed. Preflight waits only for the pending phases;
Bash postflight warns about them and also accepts the legacy `Finished` as complete. Postflight
treats as latest the Backup with the newest `status.startTimestamp`, using the creation timestamp
for a Backup that has not started, and measures its age from that same time, so a freshly synced
old Backup is too old rather than fresh. A missing Backup phase fails the Bash status check, and
the script still evaluates the Backup's age. None of these phase checks establish the UID recorded by an old checkpoint.

Python reads `config.backup_schedule_enabled_at` without converting falsey values to
absence. Only an absent key may use exactly one valid historical
`enable_backup_schedule` step timestamp. That fallback never backfills the key.
`post_switchover_backup_name` (unless active finalization rolls forward from a healthy-but-stale
recorded Backup as above) and old verification markers remain unchanged; the markers
cannot suppress entry proof. A missing recorded object is held rather than replaced
with another Backup. The Collection reads its own
`operational_data.backup_schedule_enabled_at` and has no legacy-step fallback. It
preserves its existing latest-fresh selection and checks the selected object's health.
A historical finalization or failed-finalization retry cannot be treated as fresh
merely because every proof field is absent. A Collection checkpoint already in
finalization with a missing boundary is held even if a runtime variable supplies one,
except for the proven pre-enable cleanup retry and the approved terminal-journal
attempt described below.

An executing Collection finalization entry re-reads the retained physical hub identities
before checkpoint entry or recovery mutations, including a direct role invocation.
The read-only comparison ignores reset directives; they cannot excuse a mismatched hub.
An active retry performs required Argo CD re-pause before Backup proof, then refuses
unproved history before cleanup, schedule changes or old-hub action. Its existing
failure audit may record the failure, but cannot overwrite the historical boundary or
its absence. A genuinely fresh entry may establish a new boundary after enablement.
Fresh restore-only execution with no BackupSchedule retains its existing exception;
current flags cannot turn ambiguous historical state into that exception. In Python,
that fresh no-schedule run records `config.backup_schedule_enabled_at` as the watch
boundary without marking backup enablement or verification steps completed: a rerun of
the resulting completed state is refused read-only until an enabled `BackupSchedule` and
a qualifying post-boundary Backup exist on the secondary hub, after which it returns a
read-only no-op; if finalization failed before completion, a retry after creating the
`BackupSchedule` and Backup proves continuity and records `post_switchover_backup_name`.

A canonical journal with unfinished cleanup (`not_started`, `intent_persisted`,
`delete_accepted` or `recovery_required`) can establish that a retry stopped before
enablement, because enablement requires terminal cleanup. A `not_started` retry must
re-run the controller and teardown checks before creating cleanup intent. Later
states retain the copied Restore identity and completed prerequisites. This narrow
case also requires raw absence of all recorded Backup boundary, name and enable or
verification history. It permits the existing guarded cleanup or acknowledged repair
after the normal identity and Argo CD gates. It does not prove Backup continuity.
The retry must establish a genuinely new enable boundary and fresh Backup proof before
success; restore-only cannot use the no-schedule exception on this historical path.
Terminal journals cannot establish this pre-enable exception. A separately approved
active FINALIZATION recovery may instead use a valid `completed` or `repaired` journal
and raw absence of all Backup history to attempt ordinary enablement and new proof.
This does not establish what happened before the retry. Existing pre-enable operations,
including any owed old-hub observability cleanup, retain their reviewed order and
migration/journal/locator gates. The retry must record a new watch boundary and prove
a qualifying Backup created at or after it before later old-hub handling or success.
A saved boundary is present history. If Python stops after saving it but before the
enable step marker, the next retry proves a Backup against that boundary, re-runs
idempotent enablement and keeps the saved boundary; the Collection likewise keeps a
loaded boundary. Only a retry without a saved boundary records a new one.
It cannot use the restore-only no-schedule exception. Any present Backup history,
malformed journal or completed lifecycle retains the existing assessment/refusal;
COMPLETED always remains read-only.

This bounded new-attempt procedure was [explicitly approved under #342](https://github.com/tomazb/rh-acm-switchover/issues/342#issuecomment-6261269794).
It covers a current failure or interruption after cleanup, including enablement before
the boundary was persisted, without claiming to distinguish that history from an older
history-free terminal journal. Existing journal facts remain intact.

A completed attempt compares retained contexts and physical hub identities against
fresh discovery, then proves Backup continuity before any phase or mutation-capable
rescue. A valid recent Python completed state, or a valid completed Collection
checkpoint, returns a read-only no-op. Unproved history returns non-success without
checkpoint writes, reset, phase replay or error append. Existing Python stale-completed
refusal still applies. Collection completed assessment also refuses active reset or
`reset_from` controls. On a completed checkpoint, Python `--validate-only` and
Collection `mode: validate` perform this read-only completed assessment instead of
replaying preflight. Dry-run, validate and native Ansible check mode cannot promote
checkpoint proof.

Collection proof facts are internal, not operator inputs. Cached assessment facts do
not replace the checkpoint read or current proof. Arbitrary extra-variable overrides
of internal checkpoint/proof facts are outside this supported-input contract.

For read-only assessment, retain the original checkpoint and checksum, exact executable
commit, contexts and physical hub IDs, recorded name and markers, raw boundary presence
and source, migration journal, and sanitized fresh Backup metadata/status. Legitimate
runs may remain held when the object was pruned, a boundary is missing or ambiguous, or
a crash left finalization without proof outside the bounded active procedure above.
No general checkpoint migration or recovery mutation is provided. Do not delete markers,
rewrite timestamps, substitute names, backfill identity,
rewind phases, reset the store or use an older executable as a general repair. Any such
recovery needs a separately approved procedure. A human acknowledgement is not Backup
proof. This assessment does not retroactively prove earlier phases; the independent
[klusterlet marker residual #352](https://github.com/tomazb/rh-acm-switchover/issues/352)
remains separate.

### Old-hub evidence gate

The **old-hub evidence gate** runs immediately before every integrated old-hub action. It
requires `post_activation.completed_at`, a `completed` or `repaired` cleanup, the activation
name check or a waiver covering it, and a fresh strict read proving that nothing occupies the
journaled Restore name. A missing post-activation completion refuses first, with
`post_activation_not_completed`; otherwise missing evidence refuses with the first missing reason
code (`cleanup_not_terminal`, `activation_names_unverified`, or `locator_occupied`) and lists all
of them. A dry-run previews and is not gated. Standalone `--decommission` is outside this
transaction.

### Cleanup recovery and operator repair

The cleanup never treats an unexplained absence as success. A resumed cleanup that finds the
Restore absent without recorded completion (`absent_without_completion`), a different UID at
the name (`replacement_uid`), or a replacement appearing while polling
(`replacement_during_poll`) durably records `recovery_required` and blocks cleanup,
BackupSchedule enablement, and every old-hub action. Nothing at the name is deleted or
adopted. An unreadable or malformed read changes nothing and blocks only the current attempt.
A poll timeout leaves the cleanup resumable.

The error that first records `recovery_required` names the run and operation IDs. A later
retry without repair reports `cleanup_recovery_required`; recover the IDs from the original
error or the retained journal's `run_id` and `cleanup.operation_id`. After inspecting the
destination hub, acknowledge the recovery explicitly:

```bash
python acm_switchover.py ... \
  --repair-migration-cleanup \
  --cleanup-repair-actor "jane@example.com" \
  --cleanup-repair-reason "Restore deleted manually during the incident" \
  --cleanup-repair-evidence "INC-42 audit log" \
  --cleanup-repair-run-id <run ID from the error> \
  --cleanup-repair-operation-id <operation ID from the error>
```

A repair is accepted only in `recovery_required`, only for the exact run and operation IDs,
and only when a fresh strict read proves the journaled name absent; it is recorded as an
audited acknowledgement, never as a delete or absence this run performed. Remove the repair
options on later runs: once the cleanup is `repaired` (or in any state other than
`recovery_required`) a repair request is refused (`repair_not_permitted`). The repair options
are rejected with `--validate-only`, `--decommission`, `--setup`, and `--argocd-resume-only`.

### Argo CD after a failure under a journal

With `--argocd-manage --argocd-resume-on-failure`, a phase failure **before** the journal
exists keeps the previous behavior: Applications are resumed. Before a journal exists,
switchover recovery rewinds to primary preparation. Python restore-only records a retry at
preflight; collection restore-only resumes the secondary Applications without rewinding
checkpoint phases. Once a journal exists (a failure in activation,
post-activation, or finalization), the rescue never rewinds: it first durably records an
Argo CD re-pause marker in the state (outside the journal), then resumes the paused
Applications, and the retry stays at the failed phase. The retry re-pauses the
Applications (both hubs; the secondary hub for `--restore-only`) before any further phase
work, never replays the rest of primary preparation, and clears the marker only after the
re-pause succeeds. If the marker cannot be recorded, no Application is resumed. A failed
resume is reported with the original failure and names `--argocd-resume-only` for manual
recovery; a failed re-pause fails the retry and keeps the marker, so the next retry re-pauses
again.

### Ansible collection specifics

- **No `K8S_AUTH_*` connection overrides.** `kubernetes.core` takes its API server and
  credentials from `K8S_AUTH_*` environment variables in place of the hub kubeconfig and
  context. Every collection entry point that reaches Kubernetes (all but the local-only
  `discovery`) and every client-building collection module refuse a run whose process
  environment, Ansible `environment` keyword or module interpreter environment sets any of them,
  empty values included, before the first Kubernetes request, in check mode too, under every tag
  selection that runs protected Kubernetes work and whatever `ignore_errors` a caller sets
  (#669); the `checkpoint_phase` action refuses names in the process environment and the
  `environment` keyword on every call, and checks the module interpreter's environment before
  each live identity read (not on every call). A keyword that sets them is refused on the controller
  before any module is dispatched. A run refused at its entry check writes no checkpoint and no report. The
  refusal names the variables, never their values. The `environment` keyword must resolve to
  the same variable names for every task of the run: the entry check sees it once, at entry,
  and keywords whose names change between tasks (for example with `item`) are unsupported in
  2.0 (enforcement deferred to 2.1). Unset the variables and put no credentials in `environment` keywords; in Ansible
  Automation Platform do not attach an **OpenShift or Kubernetes API Bearer Token** credential
  to these jobs, and supply the hub kubeconfig files through `acm_switchover_hubs`. At `-vvv`
  Ansible prints the `environment` keyword values of every module command it dispatches, and
  it can print them at normal verbosity when it rejects an invalid keyword; the collection's
  entries dispatch no module while the keyword sets `K8S_AUTH_*`, but other keyword values,
  a caller's own tasks and log capture are outside the collection. `--start-at-task` starts past
  the entry checks and is unsupported in 2.0 (enforcement deferred to 2.1): such a run can change the checkpoint and replace an
  earlier report even though a module refuses. The Python CLI does not use `kubernetes.core` and is unaffected. See
  [Kubernetes connection environment](../../ansible_collections/tomazb/acm_switchover/docs/variable-reference.md#kubernetes-connection-environment-k8s_auth_).
- **No inherited `ignore_errors: true` or `ignore_unreachable: true`.** The same entries refuse a run
  whose caller sets either on the play, a block, a `roles:` entry, `import_role` or the `apply` of
  `include_role`, before the first Kubernetes request and in check mode too (#742): Ansible would
  ignore the roles' safety refusals, or continue after a read that did not reach its host, and run
  the writes that depend on them. To handle a failed run, call the role in a block that has a
  `rescue`. See
  [Inherited `ignore_errors` and `ignore_unreachable`](../../ansible_collections/tomazb/acm_switchover/docs/variable-reference.md#inherited-ignore_errors-and-ignore_unreachable).
- **No templated hub settings or `checkpoint.enabled` in extra vars.** Strictly after the
  `K8S_AUTH_*` and inherited ignore checks, every Kubernetes-reaching entry point, the
  `admit_internal_inputs` lookup, and the `checkpoint_phase`, `acm_decommission_confirm`, and
  `acm_uid_guarded_delete` actions refuse templated `acm_switchover_hubs` (the whole value or
  any nested key or value) and templated `acm_switchover_execution.checkpoint.enabled` (including
  templated `acm_switchover_execution` or `checkpoint` mappings) supplied via `-e` / `extra_vars`
  (`ACM515_TEMPLATED_EXTRA_VARS`, breaking in 2.0, #515). Pass literal values in `-e` or define
  non-varying inventory/vars instead; unrelated templated fields such as
  `acm_switchover_execution.mode` remain allowed when `checkpoint.enabled` is a literal boolean
  (the `#630` complete-dictionary requirement still applies whenever `acm_switchover_execution`
  is supplied; omitting the entire dictionary keeps role defaults).
  `--start-at-task`, undocumented `tasks_from` entries, and inventory/play/vars templates whose
  value changes during a run (including task-dependent `environment` templates) are unsupported
  in 2.0 (enforcement deferred to 2.1). The Python CLI has no Ansible extra-vars templating and
  is unaffected. See
  [Templated hub and checkpoint extra vars](../../ansible_collections/tomazb/acm_switchover/docs/variable-reference.md#templated-hub-and-checkpoint-extra-vars).
- **Execute mode needs the checkpoint.** The journal lives only in the checkpoint, so an
  executing `activation` refuses before any Restore mutation unless
  `acm_switchover_execution.checkpoint.enabled: true`, and finalization has no journal-free
  path.
- **Direct role entry.** A direct role invocation validates operator inputs before ordinary phase mutations. Any recorded Argo CD re-pause obligation runs first. `activation`, `post_activation`, and `finalization` validate their
  operator inputs (including the waiver) at their own entry, restore the ManagedCluster
  expectation the checkpoint recorded, and refuse a waiver scope with no expected name. In
  execute mode, `activation` and `post_activation` refuse when no expectation is recorded and
  `min_managed_clusters` is not set explicitly; `finalization` restores a recorded expectation
  but does not refuse without one. A `validate` entry stays non-mutating.
- **Rewinds.** `checkpoint.reset_from: activation`, `post_activation`, or `finalization` keeps
  and revalidates the journal; `reset_from: preflight` or `primary_prep` is refused while a
  journal exists. A rewind at a later phase keeps the hub identity the checkpoint records, so the
  same entry and the next role still pass on the same hubs. The full `checkpoint.reset: true` is
  the only reset that discards the journal, and it applies at `preflight`, not at a later role; a completed finalization is refused while either
  option is set. A
  completed `post_activation` marker without the evidence it claims is refused at the
  `post_activation` role, and `reset_from: post_activation` re-runs post-activation against
  the kept journal. The Python CLI has no phase-rewind option; its equivalent is the
  `current_phase` edit described under [Migration journal on resume](#migration-journal-on-resume).
  This is a tooling difference between the form factors, not a behavior divergence.
- **Argo CD rescue.** The `switchover.yml` and `restore_only.yml` rescues follow the rule
  above: with a journal they record the re-pause marker in the failed phase's `fail`
  transition, resume only once that write is acknowledged, and never issue the
  `primary_prep` reset; failures are reported with the original failure, not ignored.

### Dry-run and check mode

`--dry-run` performs the strict reads and predictions and reports what it would freeze,
mutate, or record. The collection's `dry_run` and `validate` modes and native `--check` are
previews too. Preview modes write no migration-journal transition and send no Restore
mutation. Python skips the finalization-entry marker refusal in dry-run, but finalization
previews in both form factors can still refuse an existing journal whose required completion
evidence is missing.

### Evidence boundary

The migration-evidence behavior is covered by fake-backed unit, integration, scenario, and
parity tests in both form factors. None of that is live certification evidence; see the
[testing guide](../development/testing.md).

## Advanced Scenarios

### Scenario 1: Switchover Without Observability

If ACM Observability is not deployed, the script automatically detects this and skips related steps:

```bash
python acm_switchover.py \
  --primary-context primary-acm-hub \
  --secondary-context secondary-acm-hub \
  --method passive \
  --old-hub-action secondary
```

**Automatic detection:**
```
✓ ACM Observability: not detected (optional component)
Skipping Thanos compactor scaling (Observability not detected)
Skipping Observability verification (not detected)
```

### Scenario 2: Force Skip Observability Checks

When Observability is detected, related failures are blocking by default:
Thanos scale-down on the old hub, post-activation Observability scale-up,
observatorium-api restart/readiness, pod health, and old-hub Observability
termination must succeed. To explicitly bypass those checks and mutations, set
`--skip-observability-checks`:

```bash
python acm_switchover.py \
  --primary-context primary-acm-hub \
  --secondary-context secondary-acm-hub \
  --method passive \
  --old-hub-action secondary \
  --skip-observability-checks
```

**Use case:** Use only when the operator has decided Observability issues should
not block cluster migration and will be handled separately.

**Waiting for the workloads.** The Observability operator creates
`observability-observatorium-api` and `observability-thanos-compact` some time after
activation restores MultiClusterObservability. Post-activation therefore waits until
both exist, reading every 10 seconds for up to 10 minutes in all, before it scales
or restarts anything. Workloads that already exist cause no wait. The CLI's limit is
elapsed time. The collection's is 60 retries, 10 seconds apart, so the time its reads
take comes on top. The CLI logs one line when the wait starts and one per minute; the
collection shows Ansible's retry lines. When the limit passes, the phase fails and
names each workload still missing. A read that fails (for example, forbidden) ends the
wait at once with a message that says so: it is not a missing workload. Check the
MultiClusterObservability resource and its operator on the new hub, then run the same
command again.

**Every attempt proves the result again.** Post-activation passes only when, in the same
attempt, both workloads exist with at least one replica, all replicas of both are ready,
the observatorium-api rollout is complete, and the Pod check passes. A resumed CLI run
repeats these checks also when an earlier attempt had passed them; it does not repeat a
restart that is already recorded. On a healthy hub the repeat costs a few reads and no wait.

**On a resume.** Preflight records the Observability decision once, and a resume
past preflight keeps it, with two rules for a flag that changes between runs:

- **Adding the flag is honoured from the resumed phase on.** A run that started
  without `--skip-observability-checks` and is resumed with it skips primary
  preparation's Thanos compactor scale-down, post-activation's Observability
  verification, and, with `--old-hub-action secondary`, finalization's
  MultiClusterObservability deletion on the old hub. Each affected phase logs
  once that the flag was added on this resume and what it skips; the state file
  is not rewritten. An integrated decommission (`--old-hub-action decommission`)
  keeps the decision recorded at the start of the run: the flag added later does
  not stop it from tearing down the old hub's MultiClusterObservability.
- **Dropping the flag is refused.** A resume without the flag, of a run that
  started with it while Observability was detected, stops before the first phase
  runs, because preflight did not validate the Observability permissions for
  that run. Resume with `--skip-observability-checks` to keep the recorded
  decision. Before activation, a new run with `--reset-state` makes preflight
  validate Observability; it discards this run's state, so after activation,
  when that includes the migration journal, resume with the flag instead. A
  `--dry-run` resume logs the refusal and writes nothing to the state file.

A run resumed while still in preflight decides afresh from the flag it is given.
The collection applies the same rules to
`acm_switchover_features.skip_observability_checks`; a collection checkpoint
written before it recorded raw Observability detection resumes with its recorded
decision, and the run says that a dropped flag cannot be detected for it.

> **Thanos and Python client hardening:** Thanos compactor scale-down is now
> verified with bounded polling against the remaining timeout budget instead
> of a single one-shot check — the operation fails after the configured wait
> rather than returning prematurely. In post-activation, programming errors
> from internal helpers are re-raised instead of being downgraded to retryable
> failures so bugs surface immediately. The Python `KubeClient` no longer
> falls back to the global in-cluster/default kubeconfig if its explicit
> kubeconfig/context cannot be loaded; that scenario now fails fast to prevent
> operating against the wrong cluster.

### Scenario 3: Old Hub Kept as Secondary (Observability Disabled Automatically)

When `--old-hub-action secondary` is used, finalization now deletes
`MultiClusterObservability` on the old hub automatically so the long-lived
secondary does not keep running ACM Observability.

```bash
python acm_switchover.py \
  --primary-context primary-acm-hub \
  --secondary-context secondary-acm-hub \
  --method passive \
  --old-hub-action secondary
```

**Notes:**
- `--disable-observability-on-secondary` is still accepted for compatibility,
  but it is now redundant and deprecated.
- Old-hub Observability pod termination is blocking by default. Use
  `--skip-observability-checks` only when intentionally bypassing Observability
  handling.
- If the MCO is managed by GitOps (ArgoCD/Flux), coordinate deletion to avoid drift.
- Finalization replaces the old hub's `restore-acm-passive-sync` with the standard passive spec,
  healthy or not, and proves the new one with a read-back; see
  [Restores the tool deletes or replaces](#restores-the-tool-deletes-or-replaces).

## Returning to Original Hub (Reverse Switchover)

To return to the original hub after a switchover, perform a **reverse switchover** by swapping the primary and secondary contexts. This is the recommended approach as it uses the same proven switchover workflow.

> **Prerequisite:** Your original switchover must have used `--old-hub-action secondary` to set up passive sync on the old hub. This is why `secondary` is the recommended value for this option.

> **Stale `disable-auto-import` on the original hub:** primary preparation of the first switchover
> set `import.open-cluster-management.io/disable-auto-import` on the original hub's non-local
> ManagedClusters, and it stays there. The import controller skips a ManagedCluster that carries
> it, and `immediate-import` does not override it. Activation therefore removes it from the
> destination's non-local ManagedClusters after the Restore wait and before `immediate-import` is
> applied (step `clear_destination_disable_auto_import`; collection
> `roles/activation/tasks/clear_destination_auto_import.yml`), reads them back, and fails naming
> the clusters if a removal does not hold. A retry runs the step again. A destination without the
> annotation gets no write, the hub being demoted keeps it, and post-activation still checks that
> it is gone. A dry run lists the clusters it would clear; collection check mode reports them,
> and the collection's `dry_run` and `validate` modes skip the step.
> Neither form factor can tell a stale annotation from one you set on purpose, so every activation
> attempt and post-activation remove both. To keep a cluster on the destination from being imported,
> set the annotation after the switchover completes.

### Step 1: Verify Old Hub Has Passive Sync

On the original primary hub (now acting as secondary):

```bash
oc get restore restore-acm-passive-sync -n open-cluster-management-backup
# Should show Phase="Enabled"
```

### Step 2: Run Reverse Switchover

Simply swap the `--primary-context` and `--secondary-context` values:

```bash
# Original switchover was:
# python acm_switchover.py --primary-context hub-A --secondary-context hub-B ...

# Reverse switchover (swap contexts):
python acm_switchover.py \
  --primary-context hub-B \
  --secondary-context hub-A \
  --method passive \
  --old-hub-action secondary
```

### Step 3: Verify Clusters Reconnect

Wait 5-10 minutes and verify clusters are `Available=True` on the original hub:

```bash
oc get managedclusters -o custom-columns=NAME:.metadata.name,AVAILABLE:.status.conditions[?(@.type=="ManagedClusterConditionAvailable")].status
```

> **Tip:** The same validate → dry-run → execute workflow applies to reverse switchovers.

## Restore-Only Mode (Single Hub)

When the original hub is gone (destroyed, decommissioned, or unreachable) and you need to restore managed clusters from existing S3 backups onto a new hub:

```bash
# Validate the new hub is ready for restore
python acm_switchover.py \
  --restore-only \
  --validate-only \
  --secondary-context new-hub

# Dry-run to preview planned actions
python acm_switchover.py \
  --restore-only \
  --dry-run \
  --secondary-context new-hub

# Execute the restore
python acm_switchover.py \
  --restore-only \
  --secondary-context new-hub
```

**What happens:**
1. **Preflight** — validates the target hub only, including the synced Backups activation would select
2. **Activation** — journals the latest credentials, resources, and managed-clusters Backups
   by name, then creates a one-time full Restore with those concrete names (see
   [Migration evidence](#migration-evidence))
3. **Post-Activation** — waits for ManagedClusters to connect and verifies klusterlet agents
4. **Finalization** — deletes the journaled Restore through the Restore-cleanup transaction, then attempts to enable BackupSchedule on the new hub; if none is found (ACM excludes BackupSchedule from Velero backups to avoid circular backup-of-backup), a warning is emitted and the operator must create one manually after restore

Activation deletes the new hub's newest sync-enabled Restore, if any, before it creates the full
Restore, and finalization stops if a Restore it lists on the new hub matches neither cleanup rule; see
[Restores the tool deletes or replaces](#restores-the-tool-deletes-or-replaces).

**Key differences from normal switchover:**
- No `--primary-context` needed (there is no primary hub)
- `--method full` is implied and enforced
- `--old-hub-action` is not accepted (no old hub to manage)
- PRIMARY_PREP phase is entirely skipped
- Cannot be combined with `--decommission` or `--method passive`

**Prerequisites:**
- The new hub must have ACM installed and a BackupStorageLocation (BSL) pointing to the same S3 bucket as the old hub's backups
- A valid backup must exist in the S3 bucket

## Decommission Old Hub

After confirming successful switchover, decommission the old primary hub:

```bash
python acm_switchover.py \
  --decommission \
  --primary-context old-primary-hub
```

**Interactive prompts:**
```
DECOMMISSION MODE - This will remove ACM from the old hub!
Target: hub context 'old-primary-hub' (API server https://api.old.example.com:6443)

Are you sure you want to proceed with decommissioning the old hub, hub context 'old-primary-hub' (API server https://api.old.example.com:6443)? 3 ManagedCluster(s) judged (local-cluster excluded): 3 Available=Unknown. [y/N]: y

Delete MultiClusterObservability resource? [hub context 'old-primary-hub' (API server https://api.old.example.com:6443)] [y/N]: y

Delete ManagedCluster resources (excluding local-cluster)? [hub context 'old-primary-hub' (API server https://api.old.example.com:6443)] 3 ManagedCluster(s) judged (local-cluster excluded): 3 Available=Unknown. [y/N]: y

Delete MultiClusterHub resource? (This will remove all ACM components) [hub context 'old-primary-hub' (API server https://api.old.example.com:6443)] [y/N]: y
```

**Every ManagedCluster must be detached first (runbook Step 14.3).** Deleting a
ManagedCluster that still reports to this hub uninstalls its workloads. Before
decommission deletes anything, it reads the hub's ManagedClusters and checks every
one it would delete. `local-cluster` is never checked. Each must have
`ManagedClusterConditionAvailable=Unknown`. That is how the hub marks a cluster
whose agent stopped reporting, after five missed lease periods. Otherwise
decommission refuses:

- `True`, `False` and a missing condition all refuse. `False` still means the
  cluster's agent reports to this hub. A cluster with no
  `ManagedClusterConditionAvailable` condition shows only that this hub cannot
  report it as available, so this hub cannot show it detached. Before removing such
  a cluster by hand, confirm on the cluster itself that its klusterlet no longer
  reports to this hub.
- An unreadable or malformed ManagedCluster inventory refuses.
- A ManagedCluster already being deleted does not block. It is listed as "already
  deleting". Its `deletionTimestamp` must be an RFC 3339 timestamp; any other value
  makes the inventory malformed, and that refuses.
- A hub where the ManagedCluster kind is positively not served passes only when an
  earlier run already recorded ManagedCluster teardown, as when a resumed run finds
  the CRD gone. Without such a record it refuses as unverifiable: a missing kind is
  no proof that this hub's clusters were removed.
- There is no override. Move the clusters to the new hub, wait until this hub shows
  them `Unknown`, then retry.

The check runs after the banner and before the first prompt, so
`--non-interactive` does not skip it. The confirmation prompts and the destructive
substeps are interleaved: each substep has its own prompt just before it runs. The
check runs once more after the opening confirmation and the first requested
substep's prompt (normally MultiClusterObservability), immediately before that
substep's first delete, with one read and no wait, because a cluster can reconnect
while a prompt waits for an answer. The later substeps' prompts come after earlier
substeps have run, and those substeps rely on their own checks: the ManagedCluster
substep judges each cluster again at its delete, as described below. With
`--non-interactive` there are no prompts, and the recheck still runs at the same
point. A refusal from the check or the recheck names the hub (kube context and API
server), cites Step 14.3, says nothing was deleted and lists each blocking cluster
by state. The run exits non-zero, and when `--report-dir` is set the refusal is
recorded in `decommission-report.json`.

`--dry-run` runs the check before the first prompt but not the recheck. After the
opening confirmation it previews instead, and the preview judges each ManagedCluster
it would delete, read-only, as the delete would. That judgement is the per-delete
check described below: it stops at the first cluster that is not detached and names
only that cluster. If clusters reconnect while the opening prompt waits, a dry run
can therefore report one of them where the live recheck would list them all.

The check runs again immediately before each ManagedCluster delete, on the same
read that proves the object's UID. The delete carries that read's UID and
`resourceVersion`, so the API server rejects it if the cluster changed after it was
judged. On that conflict decommission reads the cluster again, proves its UID again
and judges it again, for at most three delete attempts in all. The third conflict is
read again too, and that read decides the outcome without another delete. A
replaced cluster is reported as not the recorded object and a reconnected one as no
longer detached, and either is left intact. A cluster that is gone by then goes on
to the absence proof, as one that is gone after any conflict does, and its delete
can complete; if a cluster with a different UID has taken its name, the proof
refuses and leaves that cluster intact. Only a cluster that is still the same and
still detached after three conflicts fails the substep with "changed between the
check and the delete", and it is left intact. A cluster that has reconnected
since the first check is not deleted, and the ManagedCluster substep stops: no
later ManagedCluster is deleted and the MultiClusterHub substep does not run. This
refusal does not undo earlier work. MultiClusterObservability and the
ManagedClusters deleted before it stay deleted, and the run reports `changed`. Only
the checks before the first destructive substep guarantee that nothing was deleted.

Decommission itself never waits. When the check refuses, standalone
`--decommission` stops after that one read. When the check passes, the recheck
described above reads once more before the first requested substep, also with
`--non-interactive`, and neither read waits. A switchover with
`--old-hub-action decommission` waits first, read-only, because the old hub may not yet have marked the clusters `Unknown` when
finalization reaches the old hub. That wait runs before finalization's fresh
migration-evidence check (the journaled Restore locator must still be absent on the
new hub), so the evidence check stays immediately before the decommission. The wait
decides nothing and deletes nothing. It re-reads every 15 seconds while every
blocking cluster reports `True` or `False`, for up to five times the largest
`spec.leaseDurationSeconds`, plus 60 seconds. A missing, zero or non-integer lease
counts as 60 seconds, so the default bound is 360 seconds. The bound is fixed by the
first read and never exceeds 1800 seconds. The wait stops when every cluster passes,
at the bound, when a read finds a cluster with no condition (waiting cannot give it
one), or on an unreadable read. The last sleep is shortened to end at the bound,
and one more read follows it. That read, or a read still running when the bound
passes, is the last one: it counts, its latency can extend the wait past the bound,
and no read follows it. Then the evidence check runs, and then decommission's own
check and recheck decide, without waiting, as described above: a cluster that is
still not `Unknown` refuses with the usual message, finalization fails with it,
and the refusal is recorded in the decommission result and, when `--report-dir` is
set, in the report. `--dry-run` never waits, and a switchover dry run does not reach
the decommission step.

**Timeline:**
- Delete Observability: 3-5 minutes
- Delete ManagedClusters: 1-2 minutes
- Delete MultiClusterHub: 15-20 minutes typically; the resource-absence wait and the Pod drain that
  follows it are each bounded at 1200 seconds (polled every 30 seconds), so a slow hub can take longer

**Decommission substep outcomes.** Python and the collection use the same five
outcomes for one teardown substep. A preview (`--dry-run`, collection
`mode: dry_run`, or native check mode) does not record them.

- `not_requested` — the substep was not requested or not enabled. That is not a failure. An outstanding observability teardown record keeps the substep requested on both form factors, even when observability is disabled.
- `precondition_noop` — teardown was requested, the target was positively absent, and no teardown record was outstanding, so nothing had to be done. This is a successful no-op. It is not `completed`, and it is not proof that a teardown ran. For MultiClusterObservability, the custom resource and its namespace must both be positively absent; a missing custom resource whose namespace is still present is not this outcome.
- `completed` — the requested teardown reached its required completion proof, including a fresh live proof when a resumed record is re-checked. `completed` does not require `changed` on this invocation: a resumed obligation can finish with no new mutation.
- `refused` — the operator declined a required destructive confirmation. The decommission is unsuccessful, and later requested substeps are not attempted. The collection role does not prompt, so it does not emit `refused`.
- `failed` — the substep hit an expected operational failure. The decommission is unsuccessful.

`refused` and `failed` make the decommission result unsuccessful. The Python CLI
exits non-zero for either. A collection substep that fails records `failed` and
fails the play; the role does not emit `refused`. Declining the Python CLI's
opening decommission confirmation cancels the run before any substep and is also
unsuccessful; that cancellation is not one of the five outcomes. The collection
has no such prompt: execute mode without
`acm_switchover_decommission.confirmed: true` fails before any substep outcome
is recorded.

`changed` is an actual mutation accepted during this invocation. `would_change`
is only a read-only preview. A preview can report `would_change` while `changed`
stays false and no substep outcome is recorded.

**MultiClusterHub teardown contract:**
The MultiClusterHub target is resolved dynamically, never from a hard-coded name: decommission lists
MultiClusterHubs in `open-cluster-management` and finds zero (nothing to tear down), exactly one (the
target), or more than one — in which case it refuses to choose. A dry run reads the current
MultiClusterHub and the ACM operator identity, but writes nothing durable and deletes nothing. An
execute run persists the target name and UID together with the captured operator identity *before* the
UID-guarded delete. If that identity cannot be determined, the run records an explicit "unavailable"
identity and proceeds — but then no Pod is excluded from the drain, so every ACM Pod must terminate on
its own. Remaining Pods are judged by owner chain up to the recorded operator Deployment, which replaces
the older Pod-name prefix heuristic. A drain that times out, a read that cannot be verified, or a
recorded identity that no longer matches the live Deployment fails the run instead of warning; the
recorded teardown stays an outstanding obligation that a retry resumes, and an ambiguous namespace
read or a recorded identity that no longer holds is additionally recorded as `recovery_required`. A resumed run reuses the recorded target and identity — it never
recaptures or rebinds them — and a teardown already recorded as completed is re-proved against the live
hub rather than trusted. `changed` in the run result means this run's delete was accepted, which is
distinct from a dry run's would-change preview.

Decommission therefore also needs the `open-cluster-management` reads that identity capture and Pod
classification issue — ClusterServiceVersion get/list, Deployment get, ReplicaSet get — plus
`multiclusterhubs` get on the decommission extension; the shipped manifests include them, and the full
matrix is in [RBAC requirements](../deployment/rbac-requirements.md).

**ManagedCluster deletion safety gate:**
Before deleting any non-local `ManagedCluster`, decommission re-reads Hive
`ClusterDeployment` resources on the old hub and blocks deletion when a matching
ClusterDeployment does not have `spec.preserveOnDelete=true`. If the Hive API
lookup fails with permissions, a timeout, a missing API/CRD, or another API
error, decommission fails closed before deleting ManagedClusters. A successful
lookup with no matching ClusterDeployments remains acceptable.

Matching considers multiple explicit cluster identifiers (ManagedCluster name,
namespace, and any cross-referenced Hive cluster IDs) rather than relying on
name alone. If a plausible MC ↔ CD relationship is found but cannot be verified
unambiguously, decommission fails closed instead of proceeding with a guess.

In the Ansible collection, decommission additionally requires an **explicit**
primary hub input (`acm_switchover_hubs.primary`) — it will not infer the
old-hub target from defaults or secondary-only configuration.

The collection applies the same detached-ManagedCluster requirement, through the
read-only `tomazb.acm_switchover.acm_managed_cluster_detachment` module. It runs
before the MultiClusterObservability substep in `execute` and `dry_run` modes and
under native check mode. It builds its client from the kubeconfig file, context and
request timeout, and the API server it names comes from that client's
configuration, reduced to scheme, host and port, never from a credential. Each
detached-ManagedCluster refusal and each ManagedCluster delete is decided by a
module on its own read of the hub, and that module fails its own task; the role
does not re-derive either from a variable. The role's other working variables,
such as the inventory reads that choose which ManagedClusters to tear down, carry the
reserved `_acm_` prefix and are refused when supplied as `-e` input (#517).

A refusal is published as `acm_switchover_decommission_result.status: fail` with
`refusal.reason`, `refusal.message` and `refusal.clusters`, and it fails the play.
The reasons are:

- `managed_clusters_not_detached` and `managed_cluster_inventory_unverifiable`, from
  the check before the MultiClusterObservability substep. Only these guarantee that
  nothing was deleted. A ManagedCluster kind that is not served refuses with
  `managed_cluster_inventory_unverifiable` unless the role's checkpoint already
  holds a ManagedCluster teardown record.
- `managed_cluster_no_longer_detached`, from the check at each ManagedCluster delete.
  The same module judges that cluster by name before its delete, and
  `acm_uid_guarded_delete` with `require_detached_managed_cluster: true` judges the
  cluster again on the read that proves its UID. The delete is bound to that
  read's `resourceVersion`, with the same three-attempt retry as the Python CLI. This
  refusal stops the ManagedCluster substep: no later ManagedCluster is deleted and
  the MultiClusterHub substep does not run. MultiClusterObservability and the
  ManagedClusters deleted before it stay deleted. `refusal.message` holds only the
  refusal. The task failure message that fails the play also names any
  ManagedCluster that failed earlier in the substep and is still on the hub, as the
  Python CLI logs them on a line of their own.

At a ManagedCluster delete, a named read that cannot be read is not a refusal. The
task fails with reason `unverifiable`, the cluster is recorded as left on the hub,
and the substep goes on to the next cluster; the step then fails with
`status: fail` and `refusal: {}`. An unexpected error in the per-delete check itself
fails with reason `unexpected_error`, which is never counted as a cluster left
behind: it stops the ManagedCluster substep, as an unexpected exception stops it in
the Python CLI.

The decommission role reads once and never waits, in the standalone playbook and in
finalization. Finalization with `old_hub_action: decommission` waits first, in
`handle_old_hub.yml`, with the same rules and bound as the Python CLI and with the
same order: the read-only wait, then the migration-evidence check, then the
decommission role. That wait runs only in `execute` mode and never under native
check mode. Its outcome never fails the play and decides nothing: the role's own
check reads once afterwards and decides. Finalization runs the decommission role
only in `execute` mode.

A `playbooks/switchover.yml --check` run with `old_hub_action: decommission` and
`mode: execute` can fail before it reaches the integrated decommission, for
example at post-activation readiness. If it does reach it, the check there reads
the old hub once and does not wait. A check run moves no clusters, so the old hub
normally still reports them `Available=True`, and the run fails at that step with
`managed_clusters_not_detached`, before the decommission role sends any delete
request, even a server-side dry run. To preview decommission itself, run
`playbooks/decommission.yml` with `mode: dry_run` or `--check` after the clusters
have moved and this hub shows them `Unknown`.

The Collection's `decommission` and `argocd_manage` roles reject unknown
`acm_switchover_execution.mode` values at direct entry, before any API request,
including under native Ansible check mode. Decommission deletes require
`execute`. Use `dry_run` to preview the teardown.

### Standalone collection decommission: durable state and physical identity

Running `playbooks/decommission.yml` on its own — outside a full switchover — is a
one-hub workflow with its own requirements.

**Execute mode requires durable checkpointing.** The identity map must be persisted
before the first delete, so execute mode **fails closed before any teardown** when
checkpointing is unavailable:

```yaml
acm_switchover_execution:
  mode: execute
  verbose: false
  force: false
  report_dir: ./artifacts
  checkpoint:
    enabled: true
    backend: file
    path: .state/switchover.json
    reset: false
    reset_from: ""
  concurrency:
    klusterlet_probe_workers: 10
    klusterlet_remediation_workers: 10
  timeouts:
    klusterlet_request_seconds: 30
    klusterlet_worker_seconds: 180
    klusterlet_recheck_seconds: 300
    klusterlet_recheck_interval_seconds: 10
```

A supplied `acm_switchover_execution` must carry every key, as above. Standalone
decommission refuses a partial one, and `checkpoint.enabled: true` without a `path`,
before any read (see
[Supplying a settings dictionary](../../ansible_collections/tomazb/acm_switchover/docs/variable-reference.md#supplying-a-settings-dictionary)).
The shipped generic example `examples/group_vars/all.yml` carries this dictionary
with `checkpoint.enabled: true`; copy the whole dictionary into your own inventory or
group vars and change only the values you need, rather than editing the shared
example, which would alter unrelated workflows.

**Physical identity is established before teardown and revalidated on resume.** A
fresh standalone run reads the primary hub's `kube-system` Namespace UID and records
it before the first delete. Every later transition re-reads it and compares.
Consequences worth planning for:

- a kube context **repointed at a different physical cluster is refused**, even
  though its name is unchanged — the recorded cluster UID no longer matches;
- an ordinary **retry resumes** the retained checkpoint and re-proves identity; it
  needs no special flags;
- standalone decommission does **not** require a secondary hub, and reads none.

**What that identity does not prove.** These are separate identity properties:

| Identity property | R4-03 status | Owner |
| --- | --- | --- |
| Recorded resource / UID identity | **provided by R4-03** | R4-03 |
| Collection standalone resume continuity to the recorded physical cluster | **provided by R4-03** | R4-03 |
| Initial wrong-hub / expected-target selection | **not provided by R4-03** | SSA-02 |

- **Resource identity.** Both form factors record the UID of a resource they are
  tearing down and delete only that UID. A replacement object created later
  under the same name is not deleted as if it were the recorded one.
- **Resume continuity.** The stored primary `kube-system` Namespace UID, on
  collection standalone decommission, stops a later transition when the
  configured context now points at a different physical cluster than the one
  this run recorded. Python `--decommission` does not bind the switchover
  hub-identity map; on that path the resource UID above is the identity check.

A collection standalone run records whichever cluster the configured context
points at on first execution. Selecting the intended old hub remains the
operator's responsibility, including standalone and non-interactive runs.

**Modes.** Standalone decommission refuses `validate`. Decommission deletes
require `execute` outside native check mode. Preview with `mode: dry_run` or
native check mode (`--check`). Both preview modes leave checkpoint state intact
and provide no durable proof of teardown identity or completion. See the
[Collection variable reference](../../ansible_collections/tomazb/acm_switchover/docs/variable-reference.md#acm_switchover_execution)
for other roles' mode requirements.

**Reset flags are refused on the standalone path.** `checkpoint.reset: true` and a
non-empty `checkpoint.reset_from` are rejected on every standalone decommission
transition. Those flags bypass operation-identity validation, so honouring them
would let a standalone run overwrite an identity established by a full two-hub
switchover. This is a fail-closed guard, not a limitation to work around.

Note that `acm_switchover_execution.checkpoint` exposes five keys — `enabled`,
`backend`, `path`, `reset`, `reset_from` — and only the last two are refused here.
Generic checkpoint semantics elsewhere are unchanged: a full `checkpoint.reset`
still rebuilds state and discards teardown data, `reset_from` still retains and
revalidates it, and integrated decommission (as part of a switchover) continues
under normal two-hub `finalization` checkpoint semantics.

**Starting completely fresh.** To abandon a standalone decommission and begin from
empty state, remove, rename, or repoint the operator-owned checkpoint file at
`acm_switchover_execution.checkpoint.path`. A run against an absent file builds a
fresh record. ⚠️ This **discards the teardown obligations the record carried**: a
rerun that then finds a resource absent cannot distinguish "already deleted" from
"never attempted". Retry — which resumes retained state — is the normal path;
reach for the wipe only when deliberately abandoning those obligations.

**Decommission RBAC bootstrap filtering:**
When bootstrapping decommission RBAC, the tool applies a **label-positive**
filter — manifests are included only when they explicitly carry the
decommission-extension label. Resources without the label are ignored even if
their names match. This prevents accidental bootstrapping of unrelated
manifests that happen to live alongside the decommission extension.

**Non-interactive mode (automation):**
```bash
python acm_switchover.py \
  --decommission \
  --primary-context old-primary-hub \
  --non-interactive
```

⚠️ **WARNING:** Non-interactive mode proceeds without confirmation and can only be used together with `--decommission`. Use only in fully automated environments.

## Troubleshooting

### Issue: ClusterDeployments Missing preserveOnDelete

**Validation fails with:**
```
✗ ClusterDeployment preserveOnDelete: ClusterDeployments missing preserveOnDelete=true: 
  cluster1/cluster1-cd, cluster2/cluster2-cd
```

**Fix before proceeding:**
```bash
# For each ClusterDeployment listed:
oc patch clusterdeployment <name> -n <namespace> \
  --type='merge' \
  -p '{"spec":{"preserveOnDelete":true}}'
```

Then re-run validation.

### Issue: Backup in Progress

**Validation fails with:**
```
✗ Backup status: backup(s) in progress: acm-resources-backup-20251118103045
```

**Resolution:**
Wait for backup to complete, then re-run. Check backup status:
```bash
oc get backup -n open-cluster-management-backup
```

### Issue: Clusters Stuck in "Pending Import"

**After activation, some clusters not connecting:**

The Bash postflight check uses ManagedCluster conditions to report clusters the hub has accepted
that are still waiting to join. Use the console or the ManagedCluster's conditions and events
to diagnose why import has stalled.

**Check:**
1. Wait 10-15 minutes (auto-import can be slow)
2. Verify import secrets exist:
   ```bash
   oc get secret -n <cluster-namespace> | grep import
   ```
3. Check ManagedCluster events:
   ```bash
   oc describe managedcluster <cluster-name>
   ```

### Issue: Bash postflight cannot verify the old hub

When `scripts/postflight-check.sh` receives `--old-hub-context`, a failed read in the old-hub
comparison exits with code 1 and prints the CLI error for that resource. Check the context,
credentials, access and connectivity before rerunning. The annotation check on the new hub
also fails if it cannot read ManagedClusters.

An unpaused old-hub BackupSchedule fails verification because the two hubs could both write
backups. Check that the old hub's schedules are paused before treating the switchover as verified.

### Issue: No Metrics in Grafana After Switchover

**Metrics not appearing after activation:**

**Solution:**
Verify observatorium-api was restarted:
```bash
oc get pods -n open-cluster-management-observability | grep observatorium-api
```

If not restarted, manually restart:
```bash
oc rollout restart deployment/observability-observatorium-api \
  -n open-cluster-management-observability
```

Wait 10 minutes for metrics collection to resume.

### Argo CD Detection and Management

When Argo CD manages ACM resources (BackupSchedule, Restore, ManagedCluster, etc.), auto-sync can fight switchover steps. The tool can detect and optionally manage Argo CD:

**Detection only (no changes):**
```bash
python acm_switchover.py \
  --validate-only \
  --primary-context primary-acm-hub \
  --secondary-context secondary-acm-hub \
  --method passive \
  --old-hub-action secondary
```

**Pause auto-sync during switchover (recommended if GitOps manages ACM):**
```bash
python acm_switchover.py \
  --primary-context primary-acm-hub \
  --secondary-context secondary-acm-hub \
  --method passive \
  --old-hub-action secondary \
  --argocd-manage
```

Applications that touch ACM namespaces/kinds are paused (auto-sync removed) and left paused by default. State is stored in the switchover state file.

With cluster-wide Application discovery, both the Python CLI and Ansible Collection
skip a hub only when fresh API discovery establishes that the Application API is unserved.
When the API is served, a complete empty inventory succeeds. Each Application in a nonempty
inventory must have a usable name and namespace. Discovery or LIST failures, including
authorization, transport, malformed responses, and HTTP 404 on a confirmed LIST route,
stop managed discovery. Read-only advisory checks warn and continue.

For retries and standalone resume in both runtimes, explicit and
persisted namespace scopes are validated raw as Kubernetes DNS-1123 labels
before any API request: malformed mappings, explicit `null`, non-list values,
or invalid/whitespace-padded namespace entries fail closed before discovery.
Every pause, first or retried, reads the Applications of the whole hub, and so
does the resume of the collection; only an explicit
`acm_switchover_argocd.namespace` limits them. The persisted namespaces are
written only for older versions, which limit a retry or a resume to them. The
collection still uses the hub names in that record: a resume does not fail when
a hub outside the record does not serve the Application API. After a re-pause
the record can miss a hub. If Argo CD appeared on a hub after the first pause
and a re-pause followed, check the Applications of that hub for the
`acm-switchover.argoproj.io/paused-by` annotation yourself.
With an explicit namespace, that namespace must return exactly one positively
successful discovery result before any Application is filtered or patched. A
failed, skipped, unreachable, or malformed result stops the discovery.

**Managed pause safety checks.** The Applications of both hubs are checked for these blockers before the first pause patch. A run refused by that first check pauses nothing:
- ApplicationSet-managed child Applications that touch ACM resources are not patched and stop the run, also when their auto-sync is off. The ApplicationSet controller can revert child edits, so pause or update the parent ApplicationSet, generator, or template, then retry.
- A child Application whose parent is another Application (app-of-apps) is not patched while the parent can restore its auto-sync. This applies to an auto-sync Application that touches ACM resources. The run is refused when:
  - an Application on the same hub that may be its parent has auto-sync on. The message names each such Application and says why. Turn off auto-sync on all of them, then retry. The run is refused even if it would pause that parent too: the parent can sync between the two patches.
  - the child names a parent that was not found on that hub, so its auto-sync state is unknown. Turn off the child's auto-sync at its source. Or, if that parent no longer manages the child, remove the marks that the message lists: the `argocd.argoproj.io/tracking-id` annotation, the `argocd.argoproj.io/instance` label, or both. Then retry.
  - `acm_switchover_argocd.namespace` limits discovery to one namespace, and the child names a parent outside it or a parent without a namespace. A name without a namespace does not say which Argo CD instance wrote it, so it means every Application with that name on the hub. Unset the variable, so that the next check covers the whole hub, then retry.
- Auto-sync Applications whose `status.resources` is missing, empty, or malformed (an entry without a usable kind or namespace) block the workflow because ACM impact cannot be ruled out. Refresh/sync the Application until Argo CD reports its resources, or inspect and pause it manually.

A later refusal or failure can stop the run when some Applications are already paused:
- After each pause patch, the tool re-reads the Application and fails if `spec.syncPolicy.automated` remains enabled. A patch that fails stops the run too.
- Ansible collection only: each hub is discovered again when its own pause starts. A blocker that appeared on the secondary hub since the first check, such as a parent whose auto-sync was turned on, is refused after the primary hub's Applications were paused. The re-pause on a retry checks and pauses the hubs in the same way.
- Ansible collection only: an auto-sync Application that still carries the saved sync policy of another run (the `acm-switchover.argoproj.io/original-sync-policy` annotation without this run's `paused-by` marker) is refused when the pause of its own hub starts. On the secondary hub that is after the primary hub's Applications were paused.
- The Python CLI has no such refusal. It pauses the Application under its own run ID and keeps the current sync policy in its state file. A resume of the earlier run then reports a marker mismatch and leaves the Application alone.

After such a stop, fix the reported cause and retry the switchover, or give up and resume what this run paused: `--argocd-resume-only` for the Python CLI, `playbooks/argocd_resume.yml` for the collection, which takes the run ID from the configured checkpoint. Without a checkpoint, set `acm_switchover_argocd.run_id` to the value of the `paused-by` annotation of a paused Application. Until then those Applications stay paused.

Auto-sync counts as off when `spec.syncPolicy.automated` is absent or null, or when `automated.enabled` is the boolean `false`. Any other value of `enabled` counts as on. An Application with auto-sync off is not paused and does not block, except for the ApplicationSet case above.

An Application may be the parent of a child when its `status.resources` lists the child (group `argoproj.io`, kind `Application`, same name and namespace), or when one of these marks on the child names it: the `argocd.argoproj.io/tracking-id` annotation, if it was written for the child itself, the `argocd.argoproj.io/instance` label, or the generic `app.kubernetes.io/instance` label. Helm and others set the generic label too, so it blocks only when an Application with that name has auto-sync on. The annotation and the `argocd.argoproj.io/instance` label can name different parents, for example after a change of the tracking method; then both parents must be found. The label is not a second name when it is only the annotation's name as Argo CD shortens it, to at most 63 characters. But when only the namespace is left of it, it is also a name without a namespace, so discovery limited to one namespace is not enough. A list or a mark never proves that the relation is real, so an Application that only looks like the parent can block too.

What these checks cannot see:
- The tool judges an Application by the resource list Argo CD last reported. Argo CD has no field that says whether that list is still current, so an Application that started to manage ACM resources after its last report is not recognised.
- A parent in an Argo CD on another cluster is not in the inventory; its child is refused only when no Application on this hub has the parent's name. A custom instance label key is not recognised. When `acm_switchover_argocd.namespace` is set, a parent in another namespace is missed when neither the tracking ID nor the `argocd.argoproj.io/instance` label of the child names it, and a child that names its parent without a namespace is refused even if that parent has auto-sync off.
- Only the direct parent is checked, not the parent's own parent. After turning off a parent's auto-sync, make sure nothing turns it back on.
- An `ignoreDifferences` rule on the parent does not lift the block, because the tool cannot see its effect.

**Resume auto-sync after updating Git for the new hub:**
- Standalone: `--argocd-resume-only` with `--primary-context` and `--secondary-context` to restore from state.
- Resume-only auto-discovers the original state file when the swapped-context match is unambiguous. If both context orderings have state files, pass the original file explicitly with `--state-file`.
- Resume-only now requires stored hub identity bindings when paused Applications are present. Legacy state files created before hub UID binding must be resumed with `--force` only after the operator manually verifies both hubs still point at the intended live clusters.

Resume patches an Application only when its
`acm-switchover.argoproj.io/paused-by` annotation exactly matches the persisted
Argo CD run ID. A missing marker is an idempotent no-op. A different non-empty
run ID is left untouched and reported as a mismatch, even when auto-sync is
already enabled; strict resume never restores the recorded sync policy or
deletes a marker owned by another run. If a backup restored an older marker,
inspect the live Application and explicitly remove the marker only after
confirming that it is stale. Matching-marker patches are conditional on the
Application `resourceVersion` observed during the ownership check. If a backup
restore or concurrent run changes the Application before the patch, Kubernetes
rejects it (normally with `409 Conflict`); the result is actionable, not a
no-op, and the operator must inspect the new live owner before retrying.

Note: `--argocd-manage` is allowed with `--validate-only`, but it has no effect and the CLI emits a warning. `--argocd-resume-only` is not compatible with `--validate-only`, `--decommission`, `--setup`, or `--reset-state`. If `--argocd-manage` was run with `--dry-run`, resume is blocked because the pause was not actually applied—re-run without `--dry-run` to generate resumable state.

With `--argocd-manage --dry-run`, the Python CLI still discovers ACM-touching Applications and reports the blockers above during both switchover and restore-only flows before continuing. Dry-run suppresses the patch itself, but it no longer skips the discovery/reporting path.

> **Downgrade note (digit-leading namespaces):** If an Application in a digit-leading Kubernetes namespace (such as `9-team`) was paused by this version of the Python CLI, discharge the pause obligation with `acm_switchover.py --argocd-resume-only` before downgrading to an older Python CLI release whose namespace validator rejected leading digits (pauses created by the Python CLI cannot be resumed by the Ansible collection playbook; discharge Ansible collection-created pauses with `playbooks/argocd_resume.yml`).

⚠️ Only resume after Git/desired state reflects the **new** hub; otherwise Argo CD can revert switchover changes.

**Resume on failure:** Add `--argocd-resume-on-failure` alongside `--argocd-manage` to automatically attempt ArgoCD resume if the switchover fails. This is safe because Git repos have not been updated yet, so ArgoCD syncing back to the original desired state helps restore pre-switchover state. Resume errors are logged but do not compound the original failure. The Python CLI now reuses the same hub identity validation as standalone resume, so legacy state without hub UID bindings requires `--force` before any best-effort resume patch is attempted. For Ansible, set `acm_switchover_features.argocd.resume_on_failure: true` in your vars file.

**Bash alternative:** `./scripts/argocd-manage.sh` was removed (one pause register per form factor; ADR-0001, #207). Use the Python CLI (`--argocd-manage`) or the Ansible collection (`argocd_manage` role) instead.

### Issue: Script Hangs During Restore

**Restore phase stuck in "Running":**

**Check Velero logs:**
```bash
oc logs -n open-cluster-management-backup deployment/velero --tail=100
```

**Check restore details:**
```bash
oc describe restore restore-acm-passive-sync -n open-cluster-management-backup
```

Look for specific errors and resolve before re-running.

## State Management

A state file that carries only the unversioned `verify_klusterlet_connections` step may hold
a marker of unknown provenance. See the
[Legacy Python klusterlet checkpoint hold](#legacy-python-klusterlet-checkpoint-hold).

### View Current State

```bash
cat .state/switchover-<primary>__<secondary>.json | python -m json.tool
```

### Reset State (Start Fresh)

⚠️ **Caution:** Only use if you need to completely restart:

```bash
python acm_switchover.py \
  --reset-state \
  --validate-only \
  --primary-context primary-acm-hub \
  --secondary-context secondary-acm-hub \
  --method passive \
  --old-hub-action secondary
```

This replaces the checkpoint before validation begins and discards all progress, including any
recorded migration journal and Argo CD pause register. Reset acquires the same run lock as
switchover and preserves the original file if another process holds the lock. If the state file
is a symbolic link, reset refuses it. Pass the real path to `--state-file` to replace the target
checkpoint, or choose a new `--state-file` path to start fresh and preserve the target. The CLI
rejects `--reset-state` with
`--dry-run` or `--argocd-resume-only`. See [Migration journal on resume](#migration-journal-on-resume).

Without an explicit reset, `--validate-only` preserves the checkpoint if the stored contexts
differ or are missing from an in-progress run. To validate in either case, choose a separate
`--state-file`.

### Use Custom State File

Track multiple switchovers separately:

```bash
python acm_switchover.py \
  --primary-context hub-a \
  --secondary-context hub-b \
  --method passive \
  --old-hub-action secondary \
  --state-file .state/hub-a-to-hub-b.json
```

**Path Validation Rules**:
- Relative paths are allowed and recommended (e.g., `.state/myfile.json`)
- Absolute paths permitted under:
  - `/tmp/` directory
  - `/var/` directory  
  - Current workspace directory
  - User home directory
- Path traversal (`../`) and command injection characters are blocked
- See `docs/reference/validation-rules.md` for complete details

**Examples**:
```bash
# Relative path (recommended)
--state-file .state/custom-state.json

# Absolute path under workspace
--state-file /home/user/acm-project/.state/state.json

# Temporary file
--state-file /tmp/switchover-state.json
```

## Best Practices

### 1. Always Validate First
```bash
# Never skip this step
--validate-only
```

### 2. Test with Dry-Run
```bash
# Preview before executing
--dry-run
```

### 3. Enable Verbose Logging
```bash
# Better debugging and audit trail
--verbose
```

### 4. Structured Logging
```bash
# Use JSON format for log aggregation systems
--log-format json
```

### 5. Maintain State Files
- Keep `.state/` directory in version control (optional)
- Provides audit trail of switchovers
- Enables resume from failure

### 6. Plan Maintenance Window
- Estimated time: 30-60 minutes
- Brief managed cluster disconnect (5-10 minutes)
- Inform stakeholders beforehand

### 7. Verify Post-Switchover
```bash
# On new secondary hub, check:
oc get managedclusters
oc get backup -n open-cluster-management-backup

# Verify all clusters show AVAILABLE=True
```

### 8. Test Reverse Switchover
In a test environment, practice reverse switchover (swapping contexts) before production use.

## Complete Example: Production Switchover

```bash
#!/bin/bash
# Production ACM Switchover Script

set -e  # Exit on error

PRIMARY="prod-acm-primary"
SECONDARY="prod-acm-secondary"
METHOD="passive"  # Options: passive, full
OLD_HUB_ACTION="secondary"  # Options: secondary, decommission, none
STATE_FILE=".state/prod-switchover-$(date +%Y%m%d-%H%M%S).json"

echo "=== ACM Production Switchover ==="
echo "Started at: $(date)"
echo "Method: $METHOD"
echo "Old hub action: $OLD_HUB_ACTION"
echo ""

# Step 1: Validation
echo "Step 1: Running validation..."
python acm_switchover.py \
  --validate-only \
  --primary-context "$PRIMARY" \
  --secondary-context "$SECONDARY" \
  --method "$METHOD" \
  --old-hub-action "$OLD_HUB_ACTION" \
  --verbose

read -p "Validation passed. Continue with dry-run? (y/N): " confirm
[[ "$confirm" != "y" ]] && exit 0

# Step 2: Dry-run
echo "Step 2: Running dry-run..."
python acm_switchover.py \
  --dry-run \
  --primary-context "$PRIMARY" \
  --secondary-context "$SECONDARY" \
  --method "$METHOD" \
  --old-hub-action "$OLD_HUB_ACTION" \
  --state-file "$STATE_FILE" \
  --verbose

read -p "Dry-run complete. Execute switchover? (y/N): " confirm
[[ "$confirm" != "y" ]] && exit 0

# Step 3: Execute
echo "Step 3: Executing switchover..."
python acm_switchover.py \
  --primary-context "$PRIMARY" \
  --secondary-context "$SECONDARY" \
  --method "$METHOD" \
  --old-hub-action "$OLD_HUB_ACTION" \
  --state-file "$STATE_FILE" \
  --verbose

echo ""
echo "=== Switchover Completed ==="
echo "Completed at: $(date)"
echo "State file: $STATE_FILE"
echo "Method: $METHOD"
echo "Old hub action: $OLD_HUB_ACTION"
echo ""
echo "Next steps:"
echo "  1. Verify clusters on new hub"
echo "  2. Test application functionality"
echo "  3. Inform stakeholders"
if [[ "$OLD_HUB_ACTION" == "none" ]]; then
  echo "  4. Manually handle old hub (action was 'none')"
fi
```

Save as `run-production-switchover.sh` and execute when ready.
