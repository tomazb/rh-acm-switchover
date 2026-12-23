# Coexistence with the Python Tool

## Shared Behavior Contract

Parity is tracked by shared scenarios and the parity matrix, not by internal implementation shape.

Intentional divergence from a `dual-supported` capability requires explicit operator approval before implementation and must be documented in the parity matrix plus the relevant mapping/support docs in the same change.

Settings input differs by form, not by behavior: the Python CLI takes one flag per setting, and a
flag that is not given keeps its own default. The collection takes whole dictionaries, which
Ansible replaces rather than merges, so it refuses a partly supplied one at every entry (#630).
This refusal has no Python counterpart. See
[Supplying a settings dictionary](variable-reference.md#supplying-a-settings-dictionary).

The collection also refuses any `K8S_AUTH_*` variable in the process environment, an Ansible
`environment` keyword (on the controller, before any module is dispatched) or the module
interpreter environment before its first Kubernetes request (#669), because `kubernetes.core` would take its connection from them in place of
the hub kubeconfig and context; a run refused at its entry check writes no checkpoint and no report. The
`environment` keyword must resolve to the same variable names for every task; keywords whose
names change between tasks are unsupported in 2.0. The Python CLI builds its clients from the
kubeconfig without `kubernetes.core` and has no such override, so this guard is
collection-only and changes no shared behavior. See
[Kubernetes connection environment](variable-reference.md#kubernetes-connection-environment-k8s_auth_).

The same entry check refuses a run whose caller hands the role `ignore_errors: true` or
`ignore_unreachable: true` from the play, a block, a `roles:` entry, `import_role` or the `apply` of
`include_role` (#742): Ansible would ignore the role's refusals, or continue after a read that did
not reach its host, and run the writes that depend on them. A run refused there sends no Kubernetes
request and writes no checkpoint and no report. The Python CLI is not run by a playbook and has no
such keywords, so this guard is collection-only too and changes no shared behavior. See
[Inherited `ignore_errors` and `ignore_unreachable`](variable-reference.md#inherited-ignore_errors-and-ignore_unreachable).

## Dual-Bug-Fix Policy

Safety and correctness defects in dual-supported features must be evaluated for both implementations.

## Shared Code Policy

- share behavior specs, schemas, fixtures, and sample artifacts where useful
- do not share live runtime orchestration code by default
- prefer disciplined duplication over accidental coupling when execution models differ

## Discovery Bridge

`scripts/discover-hub.sh` remains the supported discovery bridge during coexistence.
Its output must be documented in terms of:

- `acm_switchover_hubs.primary.context`
- `acm_switchover_hubs.secondary.context`
- optional kubeconfig path inputs

## Checkpoint State Translation

The Python tool and the collection use separate checkpoint file formats.  They are
**not interchangeable** at runtime.

| Scenario | Guidance |
| --- | --- |
| Start with Python, finish with collection | Not supported. Begin a fresh collection run. |
| Start with collection, inspect with Python | Read the JSON checkpoint file directly; no Python helper supports it. |
| Migrate checkpoint between runs | Use the collection checkpoint JSON as-is. |

When a collection checkpoint exists at `acm_switchover_execution.checkpoint.path`, the
`checkpoint_phase` action plugin normally skips phases listed in `completed_phases` on resume.
The #342 change assesses completed finalization before that skip, including when all
prior phases are complete, and refuses reset controls on that read-only assessment.
Checkpoints written under pre-2.19 ansible-core (classic Jinja) may carry
stringified scalars (for example `"2"` or `"True"` where 2.19+ writes native
types); the facts layer coerces digit strings and Ansible's boolean vocabulary
back to native types on read, so those checkpoints resume identically.
Outside completed Backup assessment, a fresh run or an explicitly permitted
`checkpoint.reset: true` starts from the beginning under the existing reset contract.

Corrupt state is handled alike on both sides (R4-04 PR B). A Python state file or
collection checkpoint that is not valid JSON, or whose top level is not a JSON
object, is copied for inspection (`<state file>.corrupt.<UTC timestamp>` /
`<checkpoint path>.corrupt-<UTC timestamp>`), left in place, and the run fails.
Every later run stays blocked by the original until the operator repairs or
removes it or resets (`--reset-state` / `checkpoint.reset: true`); a failed copy
also fails without touching the original. Earlier collection releases moved the
corrupt checkpoint aside instead, so the next run silently started fresh.
Non-mutating runs (collection check/validate-only modes and Python `--dry-run` / `--validate-only`) report the corruption without making the copy. An
unreadable file blocks on both sides without a copy. Python also treats a state
file with an unknown `current_phase` as corrupt. The Collection's generic loader
checks the top-level object; Backup lifecycle assessment additionally refuses malformed
`operational_data` or `completed_phases` before normal checkpoint entry.

A recorded R4-04 migration journal is dropped only by the explicit full reset on
both sides (`--reset-state` / `checkpoint.reset: true`). Python refuses the implicit
resets that would otherwise discard it — a context mismatch with the stored
contexts, missing contexts on an in-progress state, and the `--force` restart of a
stale completed state or of a failed state with no resumable phase — and points the
operator at `--reset-state`. The collection refuses a pre-freeze `reset_from` that
would move the checkpoint back before the freeze and a `status: reset` of a
pre-freeze phase (an invalid journal refuses every `reset_from` and every
`status: reset`), and a `status: fail` of a pre-freeze phase while the journal key is
present; a fail of `activation` or later is always recorded. Its other
reset paths keep `operational_data`, so its preflight barrier refuses every `reset_from` over other
cluster UIDs, with or without a journal. Only `checkpoint.reset: true` moves a checkpoint to them.

The collection's preflight barrier refuses a checkpoint of any schema other than `"2.0"`, and one
recorded by another version of the collection, until `checkpoint.reset: true`; `reset_from` excuses
neither (#646). Python does not compare the version of the tool that wrote a state file. See
[Checkpoint Resume And Reset](artifact-schema.md#checkpoint-resume-and-reset).

The Observability bypass follows the same resume rules on both sides (#635). Python
keeps raw detection beside the effective decision in `HubFacts`; the collection now
checkpoints both too (`operational_data.primary_observability_detected` and
`secondary_observability_detected` beside `primary_has_observability` and
`secondary_has_observability`). On a resume past a completed preflight, adding
`--skip-observability-checks` / `skip_observability_checks` is honoured from the
resumed phase on and reported once per affected phase. Dropping it from a run that
started with it while Observability was detected is refused before the first phase:
Python in `run_phase_flow` before the phase handlers (a `--dry-run` logs it and writes
nothing), the collection after the identity barrier and Argo CD re-pause recovery,
outside the phase rescue. A direct collection role entry refuses after its identity
proof, the phase's checkpoint enter and re-pause recovery, before its phase block, so it records no failure and no re-pause obligation; a pending
re-pause has already run on both sides when the refusal comes. Python `--validate-only` and
collection `validate` are not refused. A collection checkpoint without the raw keys
resumes with its recorded decision and says that a dropped flag cannot be detected.
Python state files have recorded raw detection since 1.3.0; an older in-progress state
without it is not refused either, but Python does not say so. An added flag does
not change what an integrated decommission tears down: Python keeps the preflight
decision, and the collection's teardown never read the flag (it follows
`acm_switchover_decommission.has_observability`). A run that re-runs preflight decides
afresh on both sides and is not refused (collection `checkpoint.reset_from: preflight`
through the shipped playbooks, also in `dry_run`; only the playbook's own play is
exempt, never a preflight of an earlier play). One case still differs, through the resume point (#587) rather than
this rule: after a journal-free restore-only Argo CD failure rescue, Python retries at
preflight and decides afresh, while the collection keeps preflight complete and refuses a
retry without the flag; setting the flag again or `checkpoint.reset_from: preflight`
resolves it there.

Dry-run, validate, and native Ansible check-mode collection runs do not write
pass/fail/reset checkpoint transitions, so they cannot make a later live run
skip phases. Check mode remains non-mutating even when
`acm_switchover_execution.mode: execute` is set.

In `validate` and `dry_run` no collection role writes to a cluster or writes durable
local state (#284): every such write runs only in `execute`, and the results a preview
publishes report what was planned rather than what was applied (see the
[variable reference](variable-reference.md#preview-results-validate-and-dry_run)). The
Python CLI never enters primary preparation, Argo CD pause or resume, or RBAC setup under
`--validate-only`; the collection previews `primary_prep` and `argocd_manage` when they are
entered directly in `validate`, as it does `activation`, `post_activation` and
`finalization`. `rbac_bootstrap` and `playbooks/argocd_resume.yml` refuse `validate`
before any read, matching Python, where `--validate-only` cannot be combined with
`--setup` or `--argocd-resume-only`. A direct `primary_prep` entry refuses an unknown mode
before its first checkpoint action, so a misspelled mode can no longer record the phase
as passed with nothing paused. Direct `decommission` and `argocd_manage` entries
reject unknown modes before any API request, including under native check mode.

Live execute-mode runs bind resumable state to the current hub identities. The
Python CLI persists each hub context with the Kubernetes `kube-system` namespace
UID in its state file and rejects a resumed run if the same stored context now
targets a different cluster. Legacy in-progress Python state without hub
identity data must be reset or explicitly backfilled with `--force`.

The collection records the same live cluster UIDs in checkpoint operation
identity data. Preflight discovers these UIDs before checkpoint entry, and the
checkpoint action plugin rejects resume when the stored context and current
cluster UID do not match.
A direct entry of the `activation`, `primary_prep` and `post_activation` roles with
the checkpoint enabled independently repeats the read-only live identity comparison
before checkpoint entry, Argo CD recovery or any other hub read or write, in every
execution mode and in native check mode (#681). The finalization entry repeats it when
executing, before checkpoint entry, Argo CD recovery or cleanup, including direct role
invocation. Reset directives cannot excuse a mismatch during that comparison in any mode;
only the executing preflight barrier applies them. The `switchover` and `restore_only`
playbooks' failure rescue repeats the comparison, for the hubs the playbook's own routing sends
its recovery writers to, before any Argo CD resume, checkpoint rewind or journal rescue, and
makes none of them when it is refused. Under any tag selection and any static value of a public
input it decides from its own live reads rather than a play variable. It runs only when
checkpointing is enabled. Reserved internal variables (`_acm_*`, `_argocd_*`, `_checkpoint_*`
and the listed internal results, including `-e _argocd_discover_hub=primary` in
`restore_only.yml` and `-e _argocd_resume_effective_hubs`) supplied as extra vars are now
refused at the protected decisions and rescues before any recovery write (#517), and templated
`acm_switchover_hubs` or `acm_switchover_execution.checkpoint.enabled` (including templated
`acm_switchover_execution` or `checkpoint` mappings) supplied via `-e` are refused before any hub
request, checkpoint mutation, or report write (#515). Inventory, play, or vars-file templates
whose value changes during a run (including task-dependent `environment` templates),
`--start-at-task` outside the `#517` cases, and undocumented user-written `tasks_from` entries
outside those cases are unsupported in 2.0 (enforcement deferred to 2.1, #515). When it is
refused it keeps the original error and the Applications stay paused; after a refused role entry it
makes none of those writes even when its own comparison passes. A retry needs that pause and
does not always restore it, so the refusal tells the operator to verify or restore it before a
retry, and names `playbooks/argocd_resume.yml` only for abandoning the operation. The Python CLI
has no direct phase entry. The Python CLI refuses `--dry-run` combined with `--reset-state`, and accepts `--validate-only` with
it. The collection does the same at its preflight barrier: `checkpoint.reset: true` is refused in
`dry_run` mode and check mode, and accepted in plain `validate`, which writes nothing. It also
accepts `checkpoint.reset_from` in a preview whose hubs match the recorded identity, and refuses it
at the barrier where the executing run would.
Execute-mode Collection preflight reads the applicable resource inventories
from the configured hubs and uses those results for validation. Native check
mode with execution mode `execute` follows the same read path. Restore-only
reads only the secondary hub. Preflight accepts seeded test inventories only
in explicit `dry_run` or `validate` mode.

Both preflight implementations predict activation's Backup choices from the secondary hub's
synced inventory with the destination ACM minor's controller contract, read after any wait for
in-progress primary Backups. The critical result is
`Activation backup eligibility` in Python and `preflight-activation-backup-eligibility` in the
collection. Both apply activation's eligibility rules to the predicted choices. A tie for
newest `status.startTimestamp` within a Backup type refuses selection. The separate latest-Backup
status check continues to use `metadata.creationTimestamp` and keeps the first inventory entry
on a tie in both form factors. Activation freezes from a fresh read and now gives the same
recovery guidance in both form factors when the selected Backup set is refused.

The standalone `argocd_resume.yml` playbook applies the same identity boundary
when it loads a checkpoint to recover the Argo CD pause `run_id`: it reads live
`kube-system` namespace UIDs for the hubs it will mutate and fails before
including `argocd_manage` if the checkpoint identity is missing, unreadable, or
does not match the live hubs. If both hubs are supplied, normal and explicitly
swapped primary/secondary mappings are accepted only when both contexts and UIDs
match the checkpoint. After both role invocations, it publishes
`acm_switchover_argocd_resume_result` with `restored_by_hub.primary`,
`restored_by_hub.secondary`, their once-derived `restored` total, and a Boolean
`changed` value.

## R4-04 migration evidence transaction

Activation, post-activation, and finalization share one migration-evidence transaction,
implemented independently on each side with no new parity divergence:

| Concern | Python CLI | Collection |
| --- | --- | --- |
| Pure decisions | `lib/migration_evidence.py`, `migration_child_evidence.py`, `migration_journal.py`, `migration_post_activation.py`, `migration_cleanup.py` | the same-named `plugins/module_utils/` mirrors behind `acm_migration_evidence` |
| Journal store | state file `config.migration_backups` through `RunRecord` | checkpoint `operational_data.migration_backups` through `checkpoint_phase` `status: update` |
| Guarded Restore mutations | `KubeClient.json_patch_custom_resource_guarded`, `delete_restore_guarded`, `create_restore_guarded`; `create_custom_resource_guarded` (also the #341 BackupSchedule create) | `acm_restore_guarded_mutation` (`patch`, `delete`, `create`; `kind: BackupSchedule` with `create` only) |
| Expected-name waiver | `--skip-managed-cluster-expectations` and `--managed-cluster-expectation-waiver-*` | `skip_managed_cluster_expectations` and `managed_cluster_expectation_waiver` |
| Cleanup repair | `--repair-migration-cleanup` and `--cleanup-repair-*` | `migration_cleanup_repair` |

Shared behavior:

- **Freeze and no refreeze.** Activation journals the controller's predicted Backups before any
  Restore mutation. `passive_patch` writes ManagedClusters `latest` and the one-shot
  `passive_restore` writes ManagedClusters `latest` with credentials and resources `skip`;
  `full_restore` writes the concrete owned Backup names. Every accepted Backup and Velero child
  is concrete and journaled. A resume reuses the journal, refuses a different mutation kind or ACM
  minor, and never adopts a Restore the journal does not record.
- **Restore-only ManagedCluster expectation.** Restore-only records no expected name. Activation
  and post-activation enforce a floor of one non-local ManagedCluster when the minimum is omitted
  (the collection's `allow_zero_managed_clusters` lowers the post-activation floor to zero, like an
  explicit `0`), and exactly the explicit minimum otherwise. The collection's
  `acm_switchover_managed_clusters` klusterlet map never supplies names or a count.
- **Legacy `passive_patch` hive/cluster rule.** On ACM 2.14–2.16 the `CredentialsHive` and
  `CredentialsCluster` requests are predicted before the PATCH (frozen-credentials reuse or a
  proven "no candidate" only), and any owner child bound to a dedicated hive or cluster credential
  Backup blocks completion — including a historical child, which restricts installations whose
  sync Restore history includes the legacy three-Backup format.
- **Guards.** Restore PATCH and DELETE requests use UID/resourceVersion guards. CREATE sends one POST, never adopts or reconciles an existing object, and records identity only after validating the accepted response and a strict post-create read.
- **Completion.** The ACM Restore must be `Finished` (`passive_patch` also `Enabled` with the full
  child proof); required Velero children must be `Completed`. `restore.completed_at` is the final
  activation-journal evidence write; the destination's stale `disable-auto-import` is then
  removed and read back (#600), and immediate-import annotations follow before activation
  succeeds. `post_activation.completed_at` is written after all required post-activation work
  succeeds.
- **Count and name additivity.** An explicit minimum is an additional floor; recorded names stay
  enforced. The waiver lifts only the name check and is journaled once; a different later
  request is refused.
- **Finalization order.** Journaled Restore cleanup first; then the old-hub observability
  teardown where it applies (behind the old-hub evidence gate); then other-name switchover
  Restores through the generic cleanup, which runs only once the journaled cleanup is terminal;
  then a fresh locator-absence gate before BackupSchedule enablement; then the old-hub
  disposition behind the old-hub evidence gate. BackupSchedule inventory reads are strict in
  execute mode. BackupSchedule collision repair (#341) deletes and re-creates the schedule only
  when a fresh strict read reports `status.phase == "BackupCollision"`, fails closed on a paused
  schedule or an unreadable status, deletes only under the classified UID (Python
  `delete_custom_resource_preconditioned`, collection `acm_uid_guarded_delete`; a refusal deleted
  nothing and is reported as left intact without a restoration), previews the same plan in
  Python's dry-run and the collection's dry_run, validate and native check mode, and after a
  failed delete, deletion wait or re-create restores the saved body behind a fresh locator
  proof, in both form factors (shared vectors in
  `tests/fixtures/backup_schedule_collision_vectors.json`). Both re-create and restore with one
  create-only write that never overwrites a schedule at the name and succeeds only on a strict
  read-back showing a new UID, no `deletionTimestamp`, no `BackupCollision` and the saved spec
  (Python `_create_backup_schedule_proven` over `KubeClient.create_custom_resource_guarded`,
  collection `write_backup_schedule_proven.yml` over `acm_restore_guarded_mutation`
  `kind: BackupSchedule`); the POST's 409 is a conflict in both, never an update. The
  deletion wait differs in length only (Python 30 seconds, Collection 150 seconds). The gate sits inside each old-hub adapter (Python
  `_disable_observability_on_old_hub` and `_handle_old_hub`; collection
  `disable_old_hub_observability.yml` and `handle_old_hub.yml`), so a direct collection
  `tasks_from` entry is gated too: without the validated journal and Restore-cleanup result of
  the current finalization pass it refuses before any request ("Refusing the old-hub action: no
  validated migration journal and Restore-cleanup result from this finalization pass is
  available").
- **Restores deleted outside the journaled cleanup (#594).** After the journaled cleanup, the
  generic cleanup refuses any object at the journaled name (`locator_occupied`) before it
  classifies anything, even one that matches the rule; otherwise it classifies the Restores it
  listed, whoever created them: if any listed Restore is not named `restore-acm-passive-sync`,
  `restore-acm-full` or `restore-acm-activate` and lacks `spec.syncRestoreWithNewBackups: true`,
  the pass stops before the generic cleanup sends any DELETE; otherwise it deletes each listed
  Restore by identity, as described below. Activation's one-shot paths refuse a Restore their
  target read finds at their own target name, then select the newest sync-enabled Restore from a
  separate list under any name, reserved names included, read it again, and send a DELETE under
  its UID and the fresh resourceVersion only when that read shows the listed UID, still
  sync-enabled and activation-ready; an absent Restore gets no DELETE and activation continues to
  the create; another UID, a sync flag that is no longer `true`, a phase outside the
  activation-ready set, or a failed read refuses (a move between ready phases, such as `Enabled`
  to `Running`, does not). They do not
  recreate the deleted Restore when the create fails. `old_hub_action: secondary` reads the old
  hub's `restore-acm-passive-sync` immediately before it decides, deletes what that read found by
  identity, waits until it is gone, and creates the standard passive spec with one guarded POST. A
  409 is a failure in both form factors: the object found is neither adopted nor changed. Success
  needs one strict read-back with the created UID, no `deletionTimestamp` and every requested spec
  field; `restoreSyncInterval` may read back as `10m` or `10m0s`, because the controller's finalizer
  update rewrites the duration.
  By identity (#611) means that the DELETE carries the UID and resourceVersion of the object that
  was read. On a conflict both form factors read again: the same UID is judged again by the same
  rule and retried, within the `cleanup_schedule` bound of the journaled cleanup (4 attempts);
  another UID is kept and fails the step. The wait looks for the deleted UID only, so another UID
  at the name ends it at once. The name, namespace and UID of the target never change after the
  first read; a later read refreshes the resourceVersion only. An unconfirmed DELETE and a failed
  read are failures, never a deletion, and so is a reply that names another Restore or namespace,
  carries another kind or apiVersion (the object, a list row or the list itself), has no usable name,
  UID or resourceVersion, or lists one name twice.
  The collection waits on a list, so there the deleted UID under another name is a failed read too;
  Python waits on named reads. The HTTP client repeats only GET and HEAD: a DELETE or create whose
  reply is lost, or that is answered 429 or 503 with `Retry-After`, was sent once. That holds for the
  Python CLI's requests to the two hubs and, in the collection, for `acm_restore_guarded_mutation`.
  No redirect is followed: a 3xx reply is a failed read or an unconfirmed write. That holds for the
  Python CLI's requests to the two hubs and for the collection's own modules, but not for its tasks
  that call `kubernetes.core` modules directly, for the first API discovery of its modules that get
  their client from there, or for the klusterlet repair on a managed cluster in either form factor.
  The existing time limits of that wait still
  differ: Python waits up to 300 seconds on the promoted hub and 1800 seconds on the old hub, the
  collection makes an initial read plus up to 40 more, 3 seconds apart, on either. In the
  collection, a caller's `ignore_errors: true` does not reach the refusals of these two steps, and
  their DELETE and create need the facts that only a proven earlier step sets. Differences: Python
  records the Restores the generic cleanup selects for deletion in its state file (`archived_restores`), the collection
  reports only their names and count in its finalization result (`cleanup_restores`); Python step
  markers keep a resume from repeating the generic cleanup or the old-hub step once recorded
  complete, while the collection repeats both on every finalization pass until the phase
  completes.
  Operator statement: the repository's `docs/operations/usage.md` ("Restores the tool deletes or
  replaces").
- **Backup continuity (#342).** Both independent proof owners require a complete
  strict inventory, trustworthy enable boundary, current creation-time proof, a start time
  that does not precede the boundary (#682: storage sync recreates old Backups with a new
  creation time; selection skips them) and terminal name/UID/ownership/health checks. Old markers cannot skip historical-entry or completed
  assessment. Completed refusal is read-only across bootstrap, phase and rescue paths;
  valid proof permits a read-only no-op. Active retry re-pauses first and preserves raw
  historical boundary presence/value during existing failure auditing. Python retains its
  stored-name and absent-only legacy-step input model; Collection selects the latest fresh
  candidate against its own persisted boundary, without a step fallback. Canonical
  active cleanup with raw absence of all Backup history can resume or repair; terminal
  cleanup can enter the approved ordinary new enable-and-proof attempt. Existing
  pre-enable observability ordering remains. Neither route supplies historical proof
  or a restore-only no-schedule exception. Other missing or ambiguous history remains
  held. No store migration, cross-runtime resume or parity
  status change is introduced. See the [operator contract](../../../../docs/operations/usage.md#backup-continuity-and-historical-checkpoints).
  The separately reviewed [#367 cadence correction](https://github.com/tomazb/rh-acm-switchover/issues/367)
  is integrated. The healthy shipped role and playbook execute paths remain required
  acceptance gates on both supported lanes, alongside compatibility validation and review.
- **Cleanup recovery and repair.** The same states, transitions, reason codes
  (`absent_without_completion`, `replacement_uid`, `replacement_during_poll`), conflict retry
  bound (three retries), and 300-second elapsed poll bound. Each absence-poll read is bounded by
  the remaining deadline, floored to whole seconds and capped at the 30-second request timeout,
  and no read is sent with less than one second left (Python `poll_read_timeout`, collection
  `acm_migration_evidence` `cleanup_poll_read_timeout` feeding `acm_k8s_read_outcome`
  `request_timeout`); the deadline is re-checked immediately before a poll decision is
  persisted. The error that first records `recovery_required` names the run and operation IDs.
  A later retry without repair reports `cleanup_recovery_required`; recover the IDs from the
  original error or the retained journal's `run_id` and `cleanup.operation_id`. The repair
  confirmation names the operation ID; a repair request on a cleanup that is not
  `recovery_required` is refused (`repair_not_permitted`).
- **Argo CD rescue.** With a journal, no form factor rewinds to `primary_prep`; each durably
  records a re-pause marker outside the journal before resuming, and the retry re-pauses before
  further phase work (PR C decisions amendment section 2.2). Both form factors re-pause before
  refusing a resume past post-activation whose journal lacks the completion evidence.
- **Previews.** Preview modes write no migration-journal transition and send no Restore mutation.
  Python skips the finalization-entry marker refusal in dry-run, but finalization previews in both
  form factors can still refuse an existing journal whose required completion evidence is missing.

Independent stores: each form factor reads and writes only its own journal. There is no
dual-write, handoff, or cross-form-factor resume of a migration.

**Rewind tooling (pre-existing form-factor difference, not a divergence).** The collection can
re-run a phase with `checkpoint.reset_from` (`activation`, `post_activation` or `finalization`
keep and revalidate the journal; `preflight` and `primary_prep` are refused while one exists).
Python has no phase-rewind option: a refused resume at finalization whose journal lacks
`restore.completed_at` or `post_activation.completed_at` names the `current_phase` value the
operator sets in the state file to re-run that phase against the kept journal, where the
collection operator uses `reset_from: post_activation` (or `activation`). The refusal itself is
the same on both sides.

**Collection execute mode requires the checkpoint.** The collection journal exists only in the
checkpoint, so an executing `activation` refuses without `checkpoint.enabled: true`. The
`switchover` and `restore_only` playbooks refuse such a run at the identity barrier, before
`primary_prep` or the Argo CD pause mutates anything; a direct `activation` role entry refuses at
its entry. Python state is always on.

**Stale cached route and cleanup liveness (#317).** The collection's named Restore reads in the
cleanup transaction follow the #317 stale-route rule above: a 404 through a stale cached route is
`error`, never absence. In the cleanup that can only block an attempt (an unreadable read changes
no cleanup state); it can never record absence or completion.

## R4-06 klusterlet endpoint identity

Both form factors share one endpoint rule
(`docs/plans/2026-10-15-r4-06-current-base-amendment.md` §2), held equal by
`tests/fixtures/r4_06_endpoint_vectors.json` and `tests/fixtures/r4_06_kubeconfig_vectors.json`:
normalized URL equality; `wrong_hub` only for a different host that neither former
hostname-only comparator called equal, every other mismatch `unverified`; the expected hub
from each cluster's `<cluster>-import` bootstrap server; no name-only context fallback; a
client bound to the proven URL before any read; and any unverified or failed cluster
blocking every remediation in the run. The safety outcome is the same: an ambiguous or
unverifiable input never authorizes a spoke mutation.

Both form factors also build every spoke client the same way (amendment §6, R4-06 PR 3):
from one credential snapshot of the selected context, captured once and never re-read,
materialized in a private directory, with the same refusals, held equal by
`tests/fixtures/r4_06_credential_vectors.json`. The snapshot lives for one Python run or one
collection module invocation.

Python refreshes its complete strict inventory at selection and again before any
remediation worker dispatch (#362). The latter compares the whole selected non-local
batch by name, UID and normalized URL, refusing all writes on drift or an unproven
inventory while retaining the selected snapshots. The collection already reads and
proves each mapped target afresh within every remediation invocation, classifies it
again, and blocks mutations if any prepared peer is unproven. It does not retain UID
continuity across invocations. These checks preserve the shared safety outcome under
the existing input and snapshot lifetimes; `dual-supported` status is unchanged.
Neither form factor makes hub discovery and spoke mutation atomic. Python's final
batch read leaves a race during subsequent worker execution.

The input models differ by design (operator decision 1, 2026-10-15). These are recorded
differences, not parity gaps, and the capability stays `dual-supported`:

| Concern | Python CLI | Collection |
| --- | --- | --- |
| Which clusters are inspected | every non-local ManagedCluster | the clusters mapped in `acm_switchover_managed_clusters`; unmapped clusters are skipped |
| Preflight spoke RBAC when a selected cluster cannot be proven | Critical; the failed cluster and reason appear in `RBAC Permissions (managed clusters)`. Other selected clusters are still checked. | Critical; an unusable or unreachable mapped kubeconfig fails the probe as `preflight-runtime-error`. A review without a status counts as denied. |
| Preflight spoke RBAC in restore-only | Passing `no_inventory` since Python has no primary inventory. | Checks mapped clusters. |
| Preflight import Secret read (#628) in restore-only | Not run: no primary inventory, so no mapped cluster. | Reviewed on the secondary hub for mapped clusters. |
| Where a spoke context comes from | discovered by URL from the validated `KUBECONFIG` merge | the mapped file and context, whose server must equal the ManagedCluster URL |
| Duplicate entry names | whole-chain rule: a differing duplicate anywhere fails the step | within-file rule: a differing duplicate fails that cluster only |
| `endpoint_unavailable` scope | every non-local cluster | mapped clusters |
| No matching context | `no_context`, non-fatal skip | not applicable (an unmapped cluster is skipped) |
| Unreadable embedded hub kubeconfig YAML | `unreachable`, non-fatal skip | `failed` (pre-existing, unchanged) |

### Klusterlet retry checkpoints

The [approved bounded #352 change](https://github.com/tomazb/rh-acm-switchover/issues/352#issuecomment-6216683521)
replaces Python's two unversioned klusterlet step identifiers with
`verify_klusterlet_connections_v2`. A normal Python post-activation entry rechecks an old
marker once and preserves it for audit; a later retry with the new marker skips the gate.
The state and journal schemas are unchanged. The marker retains the gate's documented
non-fatal skips and is not fresh per-invocation evidence.

The collection has no Python klusterlet substep marker to convert. A partially completed
`post_activation` phase executes its probe again on retry. A phase in `completed_phases`
is skipped after the existing journal validity/completion barriers, without another
probe. These independent checkpoint granularities preserve the shared fail-closed gate
contract; no parity status or checkpoint interchange is introduced.

Neither behavior certifies unknown historical gate provenance beyond post-activation.
Python finalization and COMPLETED checkpoints are not automatically rewound or reset.
Follow the [operator hold](../../../../docs/operations/usage.md#legacy-python-klusterlet-checkpoint-hold)
for the remaining population. Python now logs a warning at finalization and at the completed
no-op when only the unversioned marker is present, but does not re-verify it; the Collection
emits no such warning. The hold also says how to recognise an affected Collection checkpoint.
Tracking: [#352](https://github.com/tomazb/rh-acm-switchover/issues/352). Existing missing-completion rewind guidance
is not a recovery procedure for unknown marker provenance.

## Auto-import reset obligation (issue #214, audit C3/C4)

**The cluster is the collection's register** for the auto-import reset
obligation, exactly as it is for the Argo CD pause register: activation's
`ImportAndSync` patch writes the ownership annotation
`acm-switchover.open-cluster-management.io/import-strategy-set-by: acm-switchover`
in the same API call as the mutation. Finalization discharges by observation —
it deletes `multicluster-engine/import-controller-config` when the marker is
present (or the legacy `auto_import_strategy_changed` signal fires) and the
strategy is still `ImportAndSync`. The delete itself runs only in `execute`
mode — `dry_run` and `validate` stay read-only. Preflight reports a
non-blocking warning (`preflight-auto-import-orphan`) when either hub carries
a marked `ImportAndSync` ConfigMap left by an interrupted run (in
`restore_only` mode only the secondary hub is probed, since the primary hub
may not be configured at all in that flow).

Equivalence with the Python CLI: Python's state file is always on, so its
`auto_import_strategy_set` obligation survives interruption by construction.
The collection reaches the same invariant — an obligation is discharged only
when the reset is proven — via the cluster marker, without requiring
checkpointing to be enabled.

### Normal two-hub distinct physical-hub identity

Before a normal two-hub switchover can enter a mutation-capable phase, Python
and the collection independently require different live `kube-system` Namespace
UIDs. Equal context names fail early; different context names that resolve to
the same physical cluster fail closed as well. The cross-role check is additive
to stored-versus-current per-role resume validation. Restore-only remains
secondary-only, and standalone decommission is excluded from this predicate.

Collection execute mode, including native Ansible check mode, reads the live
UIDs instead of trusting public facts, registered values, cache, or extra vars.
Only explicit non-live test fixtures may use
`acm_switchover_test_overrides.non_live_hub_identities` in `validate` or
`dry_run`. The Python CLI has no equivalent production override. These are
independent implementations of one operator decision, not shared runtime code.

**Intentional divergence on read failure:** the collection fails finalization
closed when `import-controller-config` cannot be read, because the cluster is
its only register and it has nothing else to consult; the Python CLI, by
contrast, warns and continues when its state file records no pending
`auto_import_strategy_set` obligation (`modules/finalization.py`
`_ensure_auto_import_default`), since an unreadable ConfigMap without a
recorded obligation cannot represent an undischarged reset.

**Intentional divergence on a built-in named-read 404 that live discovery does not confirm (#317):**
the two form factors have different proof obligations for a named 404. The
collection resolves every kind, built-in or custom, through kubernetes.core's
shared on-disk discovery cache, and the dynamic client routes the GET by the
cached plural and scope. After any named 404 the collection's `strict_read`
therefore publishes `not_found` only when the resolved group/version is the
requested one, the resolved plural is the canonical resource name, a live read
of the group/version's discovery declares that requested group/version and
lists the name with the requested kind and the scope the GET was routed by, and
a namespaced kind was read in a namespace. A live miss is `kind_not_served`; a
group/version, name, kind, or scope mismatch, a namespaced read without a
namespace, or unreadable discovery is `error`. Every collection
discovery read, including the kind-not-served proof for an unresolvable kind,
treats a document whose `groupVersion` is missing, empty, not a string, or not
the requested group/version as unreadable, as Python's custom-resource prover
also does since #321 (next paragraph). The Python CLI has no
cached route: custom-resource reads prove the resource name served before the
GET, while typed built-in reads (`get_namespace_strict`, `get_deployment_strict`,
`get_replicaset_strict`, and the `import-controller-config` ConfigMap read)
use fixed routes and take a 404 as absence without discovery. The difference is
a built-in named 404 that these collection checks do not confirm: `error` for a
group/version, name, kind, or scope mismatch, a namespaced read without a
namespace, or unreadable discovery, and `kind_not_served` for an omitted kind.
Python reports each as absence. For the canonical resource names, kinds, and
namespaces the collection's callers pass, only the unreadable case is reachable
on a conformant API server: built-in kinds are always served there, and their
plural, kind, and scope are fixed, so a stale cache that was written by that
same server cannot mismatch them; a cache file left by another server behind the
same API URL, or a corrupted one, can, and the collection then refuses the route
before any request (see the #320 paragraph below). A
group/version mismatch needs kubernetes.core's fallback for a core `v1` kind
whose core lookup missed, which resolves the kind in any group at `v1`; that
happens only when core discovery could not be read while the kind was
resolved. It is
fail-closed: the collection's
auto-import step fails instead of applying immediate-import annotations, the
destination-observability gate blocks instead of accepting an absent
namespace, observability teardown fails instead of recording namespace-absent
evidence, and Pod classification reports an unreadable namespace or
`deployment_read_failed` instead of `namespace_absent` or
`install_deployment_absent`. Operator-approved; the capabilities stay
`dual-supported`. The parity tests intentionally carry no equality vector for
this case.

**Custom-resource discovery with a malformed or non-matching `groupVersion` — aligned (#321):**
both form factors' discovery provers — the collection's shared prover in
`plugins/module_utils/k8s_read.py` and Python's `_discovery_serves` in
`lib/kube_client.py` (used by `get_custom_resource_strict` and
`list_custom_resources_strict`) — treat a readable `APIResourceList` whose
`groupVersion` is missing, empty, not a string, or not the requested
group/version as unverifiable, before any verdict. Such a document proves
nothing about the requested group/version, so it is `error` / `ERROR` in both,
on every path: the named-404 classifier, the kind-not-served proof, and the
live discovery proof every custom-resource read takes before its object request
(#322). It can establish neither a served kind nor object or kind absence. The
parity tests hold this equal with the `malformed_group_version_*` vectors. Only
a malformed or non-conformant discovery response reaches it, because a
conformant API server always declares the requested group/version. History:
the collection check was added in #317; Python did not read the field, and the
operator approved retaining the fail-closed collection-only behaviour (#317),
then its extension to custom-resource success paths (PR #324), each as
temporary until #321, which aligned Python and retired both approvals.

**Intentional divergence on a custom-resource named-read 404 from a stale cached route (#317, approved after implementation):**
this is distinct from the built-in divergence above. For a custom-resource named GET,
the collection builds the object route from the plural and scope that
kubernetes.core resolved for the requested kind, possibly from its shared
on-disk discovery cache. When that GET returns 404 and the resolved route does
not match the requested resource identity, the collection returns `error`: when
the resolved plural is not the canonical resource name (decided before any
discovery read), or when fresh live discovery for the requested group/version
(conformant and readable, declaring that group/version) lists that name with a
different Kubernetes kind or with a namespaced scope that differs from the
scope the GET was routed by. Python's custom-resource reads never use a
dynamic-client route: after a name-only discovery proof they GET the caller's
fixed group, version, plural, and namespace, so for the same cluster state
Python reads the object (`ITEMS`) or reports `OBJECT_ABSENT`; for a stale
plural whose canonical name live discovery also omits, Python reports
`CRD_ABSENT` without a GET. A stale route cannot prove anything about the
requested object, so `error` is the fail-closed outcome. The collection's
plural, kind, and scope checks are not weakened, and the route is not retried
or rerouted, to regain equality. The decommission callers that read custom
resources reject `error` instead of recording absence evidence. With a fresh
cache and conformant discovery the resolved route matches, so this case is
reachable only when the cached discovery no longer matches the live API
server, for example after a custom resource definition's plural, scope, or kind
changed within one group/version after the cache was written. The omitted-kind
case stays aligned when the resolved plural is canonical (`kind_not_served` in
the collection, `CRD_ABSENT` in Python). Chronology: the plural and scope
checks were implemented in `7d105b30` and the kind check in `3105809b`, before
any approval for custom resources; the earlier built-in approval (recorded in
`53179299`) and the since-retired `groupVersion` approval (#321) do not cover this case. An
independent validation then found the difference (IV-319-F4), and the operator
explicitly approved it afterwards as a third narrow divergence (the second still
open since #321 retired the `groupVersion` one). It is recorded
as an operator-granted exception to the approval-before-implementation rule
above. The approval covers only this stale cached-route mismatch on
custom-resource named reads. It does not cover LIST routing, which #320 owns,
and it does not authorize fallbacks. Python runtime is not changed by #317, and
any restoration of parity for this case needs its own governed follow-up. The
capabilities stay `dual-supported`, and the parity tests intentionally carry no
equality vector for this case.

**Custom-resource reads prove live discovery before the request (#322):** the
collection's `strict_read` now reads a custom resource (any group/version other
than `v1` and `apps/v1`, the group/versions Python reads through fixed typed
routes) only after a live discovery read of the requested group/version is
readable and lists the canonical resource name. Unreadable discovery is `error` and an omitted name is
`kind_not_served`, with no object request, for a named GET and a LIST alike.
This is Python's existing order (`get_custom_resource_strict` and
`list_custom_resources_strict` prove the name served before any request), so
the previous difference — the collection publishing a successful custom-resource
GET or LIST as `ok` without reading discovery — is removed and held equal by
parity vectors. Built-in reads are unchanged and read no discovery on success,
as in Python.

**Fail-closed outcome on a stale or foreign resolved route (#320):** before any
request, the collection's `strict_read` refuses, as `error`, a route that
kubernetes.core resolved to a group/version other than the requested one, to a
plural other than the canonical resource name, with a scope that is not a
boolean, or as cluster-scoped for a request that names a namespace. The dynamic
client uses the namespaced URL only for a route resolved as namespaced, so a
stale or foreign cached `namespaced: false` would otherwise read a namespaced
LIST cluster-wide and publish another namespace's objects (or an empty
cluster-wide answer) as the requested namespace's inventory. Scope needs no
discovery field: with a namespaced route, the server answers a namespaced
request at the namespaced URL, which returns 404 for a cluster-scoped kind.
Python has no resolved route: it reads the caller's fixed route and returns the
object or inventory. The collection difference is reachable only when its
resolved route does not match the live API server — a discovery cache written by
another server behind the same API URL, a corrupted cache, a custom resource
definition recreated with another scope, or kubernetes.core's core-`v1`
fallback into another group after core discovery failed during resolution
(#323) — and in each of those cases the collection previously published the
wrong route's result as `ok`. For a resolved route that matches the live server
every outcome is unchanged and equal on both form factors. No cache is
invalidated or rewritten and no route is retried or rebuilt. A post-read check
of each item's namespace is deliberately not added: it could fire only on a
non-conformant server. Every decommission, observability, primary-prep, and
activation caller already treats `error` as fail-closed. The capabilities stay
`dual-supported`; the parity tests carry no equality vector for this
collection-internal case, and the collection's unit and runtime tests pin it.

**Default posture (audit C4):** `checkpoint.enabled` remains `false` by
default. Without checkpointing the collection has no resume and no
hub-identity binding for resumed runs; enabling it is the operator's opt-in
for resumable executions. The safety obligations that must survive
interruption (Argo CD pause register, auto-import reset) live on the cluster
and do not depend on this setting.

**resume_summary:** both runtimes now use replace semantics — each resumed
process records the phase it started at (`resume_start_phase`), last resume
wins. Shared key names are pinned by `tests/test_checkpoint_state_parity.py`.

## MultiClusterHub teardown

MultiClusterHub teardown is dual-supported, and the contract both runtimes hold is
(issue #290):

- the operator identity is captured once, from the MultiClusterHub-owning
  ClusterServiceVersion down to its install Deployment, and bound to the target
  before the delete;
- an identity that cannot be determined is recorded as an **explicit unavailable
  identity** rather than guessed — it excludes no Pod from the drain;
- Pods are classified by owner chain (Pod → sole controller ReplicaSet → sole
  controller Deployment, UID-matched against the recorded Deployment), never by Pod
  name;
- the drain and the completion proof fail closed: a drain still blocked at the end of
  the budget, a pass that cannot be read, and a recorded identity that no longer holds
  all stop the run;
- a resumed run reuses the recorded target and the recorded identity verbatim — it
  never rediscovers, rebinds, or upgrades either;
- final evidence comes only from the last live pass, and a `completed` record is
  re-proved live on the next run instead of being trusted;
- check mode and `dry_run` read only: they capture nothing durable, delete nothing,
  and report no mutation;
- `changed` means this run's delete was accepted; a preview publishes `would_change`
  instead.

As with every other durable state on this seam, the Python and collection formats that
carry this teardown are **independent and not interoperable** — parity is the behavior
above, not the stored shape.

## GitOps Integration Boundary

Generic GitOps marker detection in the collection is **read-only and warning-oriented**.
The `roles/preflight/tasks/validate_gitops.yml` task records an informational result
(`preflight-gitops-warning`) when `acm_switchover_features.skip_gitops_check` is not
set, but does not fail the preflight or block the switchover.

The same preflight task also performs read-only Argo CD Application discovery for
operator advisory output. It lists ACM-touching Applications by hub and prints the
same kind of pause/scope recommendation as the Python CLI when Argo CD management
is not enabled. Discovery failures remain non-blocking and are reported as
warnings.

For cluster-wide discovery, a served Application API must return a complete LIST.
A successful empty list is valid. Each member must have a usable name and namespace.
When fresh discovery confirms the Application resource is unserved, both runtimes can skip
the hub. When discovery or listing fails, including a LIST 404 on a verified route,
managed discovery stops and read-only advisory discovery warns.

Argo CD auto-sync pause/resume is the **only supported mutating GitOps integration**
in the collection. It is managed by the `argocd_manage` role:

- Pause is triggered in `primary_prep` when `acm_switchover_features.argocd.manage: true`
- Automatic resume during finalization has been removed (unsafe — operator must retarget Git first)
- A standalone resume entrypoint is available at `playbooks/argocd_resume.yml`; when
  it loads a checkpoint for the pause `run_id`, live hub identity validation
  completes before any Application resume patch runs

Pause and resume read Applications across the whole hub unless
`acm_switchover_argocd.namespace` is set explicitly (#638; the checkpointed
`argocd_discovery_namespaces` map is written only for older versions and used on
resume only for per-hub absence checks). When an explicit namespace is set, the
collection requires exactly one positively successful `k8s_info` result for that
normalized requested namespace before it aggregates Applications. Any failed,
skipped, unreachable, malformed, cardinality-mismatched, or mixed present/absent
result invalidates the complete discovery. No partial result reaches filtering
or mutation. An all-absent result is recognized only when the namespace
positively reports the API absent with no contradictory resources.

Python and collection resume share the same marker-ownership boundary: the
`paused-by` annotation must exactly equal the expected run ID before either
implementation restores sync policy or removes the marker. A missing marker is
an idempotent no-op. A different non-empty run ID is reported and left
untouched, including when auto-sync is already enabled; operators must inspect
and explicitly remove a marker they have confirmed is stale. Both form factors
also make a same-run patch conditional on the Application `resourceVersion`
observed with that marker. A backup or concurrent-run change therefore causes
an actionable conflict instead of overwriting newly changed ownership.

The `app.kubernetes.io/instance` label is treated as `UNRELIABLE` by the marker detector
and must not be used as a definitive GitOps signal. Use `argocd.argoproj.io/instance`
or `app.kubernetes.io/managed-by: argocd` instead.

## Pause register invariant

The Python implementation's `argocd_paused_apps` state list is a *pause
register* (ADR-0001, `docs/adr/0001-pause-register-invariant.md`): its entries
are the *unresolved resume obligations* — Applications this tool may have paused
and has not yet confirmed resumed. An entry is confirmed (`pause_applied=True`),
provisional (`pause_applied=False`), or unknown (`pause_state="unknown"`); the
last two mean the pause may have landed, so they are just as load-bearing as a
confirmed one. Resume removes an entry only when resume is proven complete (the
patch landed, or the Application is observably resumed); failed and unproven
entries stay for retry. Dry-run records nothing in the register, and the register
is never cleared just because the Applications CRD stops being visible — only a
truly empty register is cleaned up on CRD-visibility loss.

### Collection register decision (issue #207)

The collection's register **is** the cluster: the annotation pair
(`acm-switchover.argoproj.io/paused-by`,
`acm-switchover.argoproj.io/original-sync-policy`) written in the same patch
that pauses the Application. The collection deliberately does not duplicate the
Python state-file register or its confirmed/provisional/unknown states:

- Python needs three resolution states because its pause is two steps — persist
  the register entry, then patch. The collection's record rides inside the pause
  patch itself, so record and mutation are one atomic API call and there is no
  provisional window to describe. A failed or ambiguous patch is a failed task;
  the operator retries with the same run_id and the patch is idempotent.
- ADR-0001's load-bearing invariant — an obligation is discharged only when
  resume is proven complete; fail closed on ambiguity — is enforced directly:
  - resume fails when Application discovery reports Argo CD absent (or errors)
    while `acm_switchover_argocd.run_id` is set, so the rejected "clear register
    when CRD absent" shape is unreachable;
  - resume never patches `spec.syncPolicy` without a recoverable
    `original-sync-policy` annotation; a matching marker with a missing/empty
    policy fails the phase and routes Python-paused Applications to
    `acm_switchover.py --argocd-resume-only`;
  - an orphaned `original-sync-policy` annotation (marker absent) is reported
    and left untouched — ownership cannot be established.
- `acm_switchover_argocd.run_id` is the obligation signal: minted only after
  pause-mode discovery confirms Argo CD is installed, and persisted to
  checkpoints without the `acm_switchover_execution.run_id` fallback. A
  non-empty run_id means a pause may have landed, so resume must prove
  discharge or fail. (The `_argocd_expected_run_id` fallback chain used for
  marker *matching* keeps the execution fallback for compatibility with markers
  written by older versions.)

Accepted residual divergences:

- The run_id reaches the checkpoint only at phase end. A crash between the
  first pause patch and checkpoint persistence leaves pauses whose run_id is in
  no checkpoint — but it is durable on the cluster in every `paused-by`
  annotation, and the standalone resume playbook accepts an explicit run_id.
- Simultaneous loss of both annotations (external strip, backup restore) is
  unrecoverable by the collection alone — the same class of loss as deleting
  the Python state file.

Both form factors share the marker-ownership and resourceVersion-conditional
patch rules documented above.

### Strict LIST continuation validation (#345)

Python's `list_custom_resources_strict` and the collection's `strict_read` validate
`metadata.continue` before deciding whether an inventory is complete. Missing, null and
empty-string values end pagination; a nonempty string is an opaque continuation passed
unchanged to the next request. Every other type is a malformed response, including false,
zero, lists and mappings. The whole read fails closed without partial resources or a
resource version, and the token is not included in diagnostics. These rules also apply to
read-only previews and native Ansible check mode. Consumers must not complete a checkpoint
from a failed read. The legacy non-strict readers retain their existing behavior.

## Reserved internal inputs (#517)

The collection keeps preflight verdict stops, primary preparation, the embedded decommission
confirmation and its teardown records, and the Argo CD re-pause recovery on control state that
the current run produced. Ansible merges extra vars above every play and role variable, so the
collection admits its reserved names (the `_acm_`, `_argocd_` and `_checkpoint_` prefixes and
the listed internal results in `plugins/plugin_utils/protected_inputs.py`, including
`acm_switchover_preflight_summary` and `acm_switchover_validation_results`) only from its own
tasks: supplied as extra vars (`-e`), they are refused at each of these decisions and inside the
`checkpoint_phase`, `acm_uid_guarded_delete` and `acm_decommission_confirm` actions, before any
checkpoint or hub write. A partial task entry that cannot establish its own earlier steps
refuses instead of reporting success (including entering `roles/argocd_manage/tasks/pause.yml`
or `resume.yml` alone in `execute` mode), `acm_switchover_argocd_mock_apps` is refused in
`execute` mode from any variable source, and a pending re-pause marker is cleared only after
each required hub attested its live discovery and post-pause re-read in the current retry while
preserving the recorded `argocd_run_id`.

The Python CLI takes explicit argparse inputs and keeps independent persisted state; it has no
merged extra-vars channel, so it has nothing to refuse. Both form factors keep the same
operational outcomes: preflight stops on critical findings, a live BackupSchedule pause runs
before primary preparation passes, decommission runs only on a real confirmation, and every
recorded hub is re-paused before the failed phase continues. The capabilities stay
`dual-supported`.

## Templated hub and checkpoint extra vars (#515)

Because Ansible re-evaluates extra vars on every task read, the collection refuses templated
`acm_switchover_hubs` (the whole value or any nested key or value) and templated
`acm_switchover_execution.checkpoint.enabled` (including templated `acm_switchover_execution` or
`checkpoint` mappings) supplied via `-e` / `extra_vars` (`ACM515_TEMPLATED_EXTRA_VARS`). The
check runs at every Kubernetes-reaching entry strictly after the `K8S_AUTH_*` (#669) and
inherited `ignore_errors`/`ignore_unreachable` (#742) guards, and inside `admit_internal_inputs`
and the protected controller actions (`checkpoint_phase`, `acm_decommission_confirm`,
`acm_uid_guarded_delete`), before any Kubernetes request, checkpoint write, or report write.
Unrelated templated fields such as `acm_switchover_execution.mode` remain accepted when
`checkpoint.enabled` is a literal boolean (the `#630` complete-dictionary requirement still
applies whenever `acm_switchover_execution` is supplied; omitting the entire dictionary keeps
role defaults). Remaining `#515` gaps — `--start-at-task`,
undocumented `tasks_from` entries, and inventory/play/vars templates whose value changes during
a run (including task-dependent `environment` templates) — are unsupported in 2.0, with
enforcement deferred to 2.1. The Python CLI takes literal argparse flags and has no extra-vars
templating, so no shared behavior changes; see
[Templated hub and checkpoint extra vars](variable-reference.md#templated-hub-and-checkpoint-extra-vars).
