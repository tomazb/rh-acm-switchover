# tomazb.acm_switchover

Production-ready Ansible Collection for ACM hub switchover automation.

## Compatibility

Requires `ansible-core` `>=2.16.0,<2.22` and `kubernetes.core` `>=6.0.0,<7.0.0`.
Repository-tested lanes are `ansible-core` 2.16 on Python 3.11 (`min`), 2.21 on
Python 3.12 (`current`) and 2.21 on Python 3.14 (`newest-python`). No AAP combination is repository-tested and no certification claim
is made.

[`docs/compatibility.md`](docs/compatibility.md) is the authority: it states the
full matrix, what "supported" means for each combination, the AAP and
execution-environment posture, and the local validation commands.

## Current Scope

- collection metadata and layout
- `preflight.yml` and `switchover.yml` playbooks for hub switchover workflows
- core phase roles used by the switchover flow
- collection variable model and compatibility docs
- checkpoint action plugin support and custom modules used by the workflow
- Argo CD management and decommission automation roles included in this collection

## Protected internal inputs

Internal `_acm_*`, `_argocd_*` and `_checkpoint_*` variables and the collection's listed internal
results (including `acm_switchover_preflight_summary` and `acm_switchover_validation_results`) are
control state, not inputs. Supplied as extra vars (`-e`), they are refused at the protected
preflight verdict, primary preparation, decommission and Argo CD recovery decisions and inside the
`checkpoint_phase`, `acm_uid_guarded_delete` and `acm_decommission_confirm` actions, before any
checkpoint or hub write (#517). A partial entry into those roles (tags, `--start-at-task`,
`tasks_from`) that cannot establish its own earlier steps refuses instead of reporting success,
including entering `roles/argocd_manage/tasks/pause.yml` or `resume.yml` alone in `execute` mode.
See [`docs/variable-reference.md`](docs/variable-reference.md) for the reserved set and the direct
Argo CD resume hub selector.

## Argo CD Safety Boundary

Unscoped discovery reports Argo CD as absent when fresh Kubernetes API discovery confirms that
the Application resource is unserved. A complete Application list can be empty, and each
member must have a usable name and namespace. Discovery and listing errors, including HTTP 404
on a confirmed Application list route, stop managed operations with a sanitized message.
Read-only advisory discovery reports a sanitized error status.

The `argocd_manage` role fails closed instead of patching unsafe child Applications. It blocks Applications managed by an ApplicationSet when they touch ACM resources, also when their auto-sync is off, blocks auto-sync Applications that touch ACM resources and are, or may be, children of another Application that has auto-sync on, or whose parent could not be identified on that hub, blocks auto-sync Applications with missing, empty, or malformed `status.resources`, and re-reads patched Applications to confirm auto-sync is disabled. Resume is fail-closed too (ADR-0001): it fails when a pause run_id is recorded but the Application CRD is not visible, and it never patches `spec.syncPolicy` without a recoverable `original-sync-policy` annotation — Applications paused by the Python tool must be resumed with `acm_switchover.py --argocd-resume-only`. For ApplicationSet-managed cases, pause or update the parent ApplicationSet, generator, or template rather than the generated child Application. For a child of another Application, follow the remedy in the message, because turning off auto-sync on the parent is not enough when the parent could not be identified; see [Managed pause safety checks](../../../docs/operations/usage.md#argo-cd-detection-and-management).

## MultiClusterHub teardown safety

The `decommission` role tears down the MultiClusterHub through checkpoint-backed durable phase state:
the target UID and the captured ACM operator identity are recorded before anything is deleted, the
delete itself is UID-guarded, and the final absence and drain proof is fail-closed. Pod ownership is
decided by the read-only `acm_pod_owner_classify` module, which captures that identity and classifies
Pods by owner chain without mutating anything. `mode: dry_run` and native check mode stay read-only on
this path. [`docs/coexistence.md`](docs/coexistence.md) states the contract shared with the Python
tool; the operator-facing walkthrough is in the repository's `docs/operations/usage.md`.

## Migration evidence

The `activation`, `post_activation`, and `finalization` roles carry the R4-04
migration-evidence transaction: activation journals the Backups the restore
controller will use before any Restore mutation, and Restore mutations go
through `acm_restore_guarded_mutation`. Restore PATCH and DELETE requests use
UID/resourceVersion guards. CREATE sends one POST, never adopts or reconciles
an existing object, and records identity only after validating the accepted
response and a strict post-create read. Completion needs the Velero child proof, and finalization deletes the journaled Restore
through a durable, recoverable cleanup transaction before BackupSchedule
enablement and any old-hub action. The journal lives in checkpoint
`operational_data`, so execute mode requires
`acm_switchover_execution.checkpoint.enabled: true`. The decisions are made by
`acm_migration_evidence`, which mirrors the Python CLI and performs no I/O;
`acm_restore_info` is now preflight passive-restore analysis only. The waiver
and cleanup-repair variables are in [`docs/variable-reference.md`](docs/variable-reference.md),
and the shared contract is in [`docs/coexistence.md`](docs/coexistence.md).

### Restores the roles delete or replace

The selection rules below match the Python CLI; the differences are named. They apply to Restores
in `open-cluster-management-backup` and go by name, spec and creation time, never by who created
the Restore. Preflight does not look for a Restore that would stop finalization, so list the
Restores on both hubs before you run. Every Restore DELETE carries the UID and resourceVersion of
the object the role read. If another client replaced the Restore in between, the replacement is
kept and the phase fails with `was replaced after it was read`: inspect it, then rerun finalization,
which starts from a fresh read and applies the same rules to it.

- **Activation** (`method: full`, `restore_only`, and `method: passive` with
  `activation_method: restore`) refuses when its target read finds a Restore at its own target
  name (`restore-acm-full`, or `restore-acm-activate` for `activation_method: restore`). It then
  lists the namespace and, before it creates the target, deletes the newest Restore with
  `spec.syncRestoreWithNewBackups: true` under any name, reserved names included. Before the
  DELETE it reads that Restore again: the listed UID, still sync-enabled and activation-ready gets
  a DELETE bound to that UID and the fresh resourceVersion; an absent Restore gets no DELETE and
  activation continues to the create; another UID, a sync flag no longer `true`, a phase that is
  not ready or a failed read refuses with no DELETE. Two Restores sharing the newest
  `creationTimestamp` also refuse. If the create fails,
  the deleted Restore is not recreated, and a re-run may delete the next newest sync-enabled
  Restore.
- **Finalization** deletes the journaled Restore. Then, before BackupSchedule enablement, it
  refuses (`locator_occupied`) any object at the journaled name, even one that matches the rule
  that follows. Otherwise it classifies the Restores it listed: if any listed Restore is not named
  `restore-acm-passive-sync`, `restore-acm-full` or `restore-acm-activate` and lacks
  `spec.syncRestoreWithNewBackups: true`, the pass stops before this cleanup sends any DELETE;
  otherwise it deletes each listed Restore under its UID and resourceVersion. A Restore that only
  changed (for example its status) is read again, judged by the same rule and retried, at most 4
  attempts. A pass that stops here has not reached the BackupSchedule step
  or the old-hub disposition, but that is not the schedule's live state: check it with
  `oc get backupschedule -n open-cluster-management-backup`. The role repeats this cleanup on
  every finalization pass until the phase completes, so a retry can stop here after an earlier
  pass enabled the BackupSchedule and ran the old-hub disposition.
- **`old_hub_action: secondary`** replaces the old hub's `restore-acm-passive-sync`. The role reads
  it immediately before the decision, deletes what it read under its UID and resourceVersion, waits
  until that UID is gone, creates the standard passive spec with one request and proves it with one
  read-back (the created UID and every requested spec field). A Restore that another client created
  at the name in between is neither adopted nor changed; the phase fails and names the reason, and
  a rerun starts from a fresh read. Each finalization pass repeats this step until the phase
  completes.
  After every run, whatever its result, check on the old hub that `restore-acm-passive-sync`
  exists, has `spec.syncRestoreWithNewBackups: true`, and which phase it reports:
  `oc get restore.cluster.open-cluster-management.io restore-acm-passive-sync -n open-cluster-management-backup -o yaml`.

The full statement is in the repository's `docs/operations/usage.md` ("Restores the tool deletes or
replaces").

## Distinct physical-hub guard

For a normal two-hub switchover, preflight rejects identical context names and
requires distinct non-empty live `kube-system` Namespace UIDs before it can
enter a mutation-capable phase. Different contexts or kubeconfigs can still
resolve to the same physical Kubernetes cluster. Execute mode, including
native `ansible-playbook --check`, reads both UIDs freshly. Restore-only reads
only the secondary hub. Standalone decommission is outside this two-hub
distinctness rule. Resource-UID binding and resume continuity of a recorded
cluster are a different property from proving the initial target was the
intended old hub; the operator contract is in the repository
`docs/operations/usage.md` Decommission Old Hub section.

## Preflight backup validation

Preflight checks the latest Velero Backup on the primary hub during switchover
and on the target hub during restore-only. If any Backup is still in flight
(`New`, `Queued`, `ReadyToStart`, `InProgress`, `WaitingForPluginOperations` or `Finalizing`), preflight waits and uses a new inventory read for its checks. Otherwise, it
uses the inventory it already discovered.

Preflight also predicts the Backups activation would freeze from the secondary hub's synced
inventory. The critical `preflight-activation-backup-eligibility` check uses activation's
selection and requires a valid timestamp, `Completed` phase, and zero errors for each selected
Backup. It runs for passive, full, and restore-only workflows, including `validate` and `dry_run`.
If activation refuses the Backup set, unpause the BackupSchedule if paused and wait for a clean
set to sync to the secondary hub, or roll back.

## Preflight ACM minor contract

Preflight maps each hub's MultiClusterHub `status.currentVersion` (both hubs for a
switchover, the secondary for restore-only) to a pinned controller contract in
`plugins/module_utils/migration_evidence.py` `ACM_MINOR_CONTRACTS`, the same table
activation uses, through the `acm_migration_evidence` `acm_minor_contract` decision. A minor
outside that table, a version that does not parse, or a hub without exactly one
MultiClusterHub is a critical `preflight-acm-controller-contract-<hub>` result with
`details.code` (`unknown_acm_minor`, `multiclusterhub_unreadable` or
`multiclusterhub_not_unique`), so a fresh run stops before `primary_prep` and validate mode
reports it. Because a completed preflight checkpoint is not revalidated on resume and the
`primary_prep` role can be included directly, `primary_prep` decides both hubs again from
fresh strict reads at its entry (`roles/common/tasks/require_controller_contract.yml`), and
`playbooks/restore_only.yml` decides the secondary again before its Argo CD pause; either
refuses before its own writes. The `argocd_manage` `repause_recovery` a retry runs after a failure
rescue is not gated and runs before them. The accepted minors are listed in the repository's
`docs/reference/validation-rules.md`.

## Preflight Observability object-storage secret

When the secondary hub has the `open-cluster-management-observability` namespace, preflight
requires the `thanos-object-storage` Secret there, for a switchover and for restore-only. It is
one strict named read with `return_resources: false`, so no Secret content leaves the module.
The critical result `preflight-observability-object-storage-secret` is `pass` when the Secret is
present, `fail` when it is absent and `error` when the read proves neither.
`acm_switchover_features.skip_observability_checks` does not bypass it.

## Explicit Non-Scope

- additional functionality beyond the playbooks, roles, plugins, and modules currently shipped in this collection
- guarantees about environments, integrations, or workflows not documented in this README
