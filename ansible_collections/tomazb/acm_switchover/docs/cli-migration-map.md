# CLI to Collection Migration Map

The dotted names below name one key inside a settings dictionary. Ansible replaces a supplied
dictionary as a whole, so supply the complete dictionary, not the one key: a partly supplied
one is refused (see
[Supplying a settings dictionary](variable-reference.md#supplying-a-settings-dictionary)).

| Current CLI Flag | Collection Variable |
| --- | --- |
| `--primary-context` | `acm_switchover_hubs.primary.context` |
| `--secondary-context` | `acm_switchover_hubs.secondary.context` |
| `--method` | `acm_switchover_operation.method` |
| `--old-hub-action` | `acm_switchover_operation.old_hub_action` |
| `--activation-method` | `acm_switchover_operation.activation_method` |
| `--min-managed-clusters` | `acm_switchover_operation.min_managed_clusters` |
| `--skip-managed-cluster-expectations` | `acm_switchover_operation.skip_managed_cluster_expectations` |
| `--managed-cluster-expectation-waiver-scope {activation,post_activation,both}` | `acm_switchover_operation.managed_cluster_expectation_waiver.scope` |
| `--managed-cluster-expectation-waiver-actor` | `acm_switchover_operation.managed_cluster_expectation_waiver.actor` |
| `--managed-cluster-expectation-waiver-reason` | `acm_switchover_operation.managed_cluster_expectation_waiver.reason` |
| `--managed-cluster-expectation-waiver-request-id` | `acm_switchover_operation.managed_cluster_expectation_waiver.request_id` (optional) |
| `--repair-migration-cleanup` | No separate variable; a `acm_switchover_operation.migration_cleanup_repair` block that names any field is the request |
| `--cleanup-repair-actor` | `acm_switchover_operation.migration_cleanup_repair.actor` |
| `--cleanup-repair-reason` | `acm_switchover_operation.migration_cleanup_repair.reason` |
| `--cleanup-repair-evidence` (repeatable) | `acm_switchover_operation.migration_cleanup_repair.inspected_evidence` (list) |
| `--cleanup-repair-run-id` | `acm_switchover_operation.migration_cleanup_repair.run_id` |
| `--cleanup-repair-operation-id` | `acm_switchover_operation.migration_cleanup_repair.operation_id` |
| `--manage-auto-import-strategy` | `acm_switchover_features.manage_auto_import_strategy` |
| `--validate-only` | `acm_switchover_execution.mode=validate`. Non-mutating in every role. As in Python, it cannot be combined with RBAC setup or standalone Argo CD resume: `playbooks/rbac_bootstrap.yml` and `playbooks/argocd_resume.yml` refuse it before any read |
| `--dry-run` | `acm_switchover_execution.mode=dry_run`. Results report what was planned, not applied (see the variable reference, Preview results) |
| `--verbose` / `-v` | No Collection equivalent. `acm_switchover_execution.verbose` is declared in role defaults, but no role task, playbook or plugin reads it; use Ansible's own `-v` verbosity |
| `--force` | No Collection equivalent (not implemented). `acm_switchover_execution.force` is declared in role defaults, but no role task, playbook or plugin reads it, so setting it changes nothing. In Python, `--force` resets a failed state whose retry phase cannot be determined, binds legacy state that lacks hub identities to the current hubs, and lets Argo CD resume proceed with contexts that differ from the recorded state. This does not establish whether other Collection controls cover those cases |
| `--log-format` | No direct collection variable; Ansible output formatting is controlled by the selected callback/output plugin |
| `--state-file` | `acm_switchover_execution.checkpoint.path` |
| `--reset-state` (both sides refuse it with `--dry-run` / `dry_run` mode; the collection in check mode too) | `acm_switchover_execution.checkpoint.reset` |
| `--report-dir` | `acm_switchover_execution.report_dir` |
| `--restore-only` | Run `playbooks/restore_only.yml` for the operator workflow; set `acm_switchover_operation.restore_only=true` when invoking a role or alternate playbook directly |
| `--decommission` | `playbooks/decommission.yml` |
| `--setup` | `playbooks/rbac_bootstrap.yml` |
| `--argocd-manage` | `acm_switchover_features.argocd.manage` |
| `--argocd-resume-only` | `playbooks/argocd_resume.yml` |
| `--argocd-resume-on-failure` | `acm_switchover_features.argocd.resume_on_failure` |
| `--skip-gitops-check` | `acm_switchover_features.skip_gitops_check` |
| `--skip-rbac-validation` | `acm_switchover_features.skip_rbac_validation` |
| `--skip-observability-checks` | `acm_switchover_features.skip_observability_checks` |
| `--disable-observability-on-secondary` | Deprecated compatibility flag; use `acm_switchover_features.disable_observability_on_secondary` only when preserving legacy Python invocation shape |
| `--acknowledge-observability-not-migrated` | `acm_switchover_decommission.acknowledge_observability_not_migrated` — converts only a destination hub proven to have no observability into a proceed for the MultiClusterObservability teardown; valid only with `old_hub_action: decommission` on an integrated switchover, rejected in validate mode, with `restore_only`, and for the standalone decommission playbook |
| `--non-interactive` | `acm_switchover_decommission.confirmed=true` for decommission automation |
| `--admin-kubeconfig` | `acm_switchover_hubs.primary.kubeconfig` for the admin bootstrap target |
| `--role {operator,validator,both}` | `acm_switchover_rbac_bootstrap.role` |
| `--include-decommission` | `acm_switchover_rbac_bootstrap.include_decommission` |
| `scripts/setup-rbac.sh --include-import-secret-read` (no `acm_switchover.py --setup` flag) | `acm_switchover_rbac_bootstrap.include_import_secret_read`: the opt-in import Secret read extension, cluster-wide `get` on Secrets, that klusterlet verification needs on the hub that becomes active |
| `--skip-kubeconfig-generation` | `acm_switchover_rbac_bootstrap.generate_kubeconfigs=false`, which is already the Collection default. The defaults are inverted: Python `--setup` generates kubeconfigs (and then validates them with `check_rbac.py`) unless this flag is given, while the Collection generates none unless `generate_kubeconfigs: true` and runs no permission validation unless `validate_permissions: true` |
| `--token-duration` | `acm_switchover_rbac_bootstrap.token_duration` |
| `--output-dir` | `acm_switchover_rbac_bootstrap.output_dir` |

The collection's internal control state has no CLI flag and is not an input. Names the
collection reserves (the `_acm_`, `_argocd_` and `_checkpoint_` prefixes and its listed
internal results in `plugins/plugin_utils/protected_inputs.py`, including
`acm_switchover_preflight_summary` and `acm_switchover_validation_results`) are refused when
supplied as extra vars (`-e`) at protected preflight verdict, primary preparation, decommission
and Argo CD recovery decisions and inside `checkpoint_phase`, `acm_uid_guarded_delete` and
`acm_decommission_confirm` (#517); the Python CLI has no such channel. A direct `argocd_manage`
resume selects its hub with `_argocd_discover_hub` in the `include_role` task's `vars:`, the
role-scoped counterpart of `--argocd-resume-only`'s per-hub resume in
`playbooks/argocd_resume.yml`.

`--min-managed-clusters` semantics match the Python CLI: leave
`acm_switchover_operation.min_managed_clusters` unset or null to derive the
expected non-local ManagedCluster names/count from preflight. Restore-only activation defaults to a minimum of one. Restore-only records no expected name in either phase, as the Python CLI does; `acm_switchover_managed_clusters` never supplies expected names or a count. To permit an empty destination through both activation and post-activation, explicitly set `min_managed_clusters: 0` and have no expected names. `allow_zero_managed_clusters` affects only post-activation resolution when the minimum is omitted and no names are expected. An explicit
`min_managed_clusters` is an additional count floor beside the expected names,
never a replacement for them: `0` opts into an empty non-local ManagedCluster
target only when no expected name exists, and a positive value enforces that
minimum count while the derived names stay enforced. `allow_zero_managed_clusters`
likewise resolves to false whenever expected names exist.

The expected-name waiver and the cleanup-repair request are validated identically
in both form factors (`tests/fixtures/validation_parity_cases.yml`). A waiver needs
`skip_managed_cluster_expectations: true`, a `scope` and a non-empty `actor` and
`reason`; it is rejected in validate mode, for the standalone decommission playbook,
for `restore_only` activation scopes, and at preflight when a covered scope has no
expected name. A cleanup repair is accepted only as the complete set and is an
acknowledgement request, not evidence of a delete. Neither input changes the
recorded expectation.

An executing collection run records the migration journal in the checkpoint, so it needs
`acm_switchover_execution.checkpoint.enabled: true`; the Python CLI always has its state
file. `--reset-state` and `checkpoint.reset: true` are the only resets that discard a
journal. Where the Python CLI recovers a resume refused for missing post-activation or
restore-completion evidence by setting `current_phase` in its state file, the collection
uses `checkpoint.reset_from: post_activation` (or `activation`), which keeps the journal.
This is a pre-existing difference in rewind tooling, not a behavior divergence.

The #342 change adds no recovery flag or state translation. Python's saved
`post_switchover_backup_name` and historical `enable_backup_schedule` step are not
Collection inputs. The Collection requires its own raw saved enable boundary; an
active retry already in finalization cannot substitute a runtime boundary for historical
proof. The approved history-free canonical-journal route instead attempts ordinary new
enablement and proof, including terminal cleanup, with no historical no-schedule success.
It retains existing pre-enable observability ordering. Completed assessment precedes ordinary checkpoint skips and
refuses reset controls. See [Backup continuity and historical checkpoints](../../../../docs/operations/usage.md#backup-continuity-and-historical-checkpoints)
for proof requirements, preserved history and shipped execute acceptance after the
separately reviewed #367 cadence correction.
These checks do not repair the unrelated #352 klusterlet marker residual.

The `old_hub_action: secondary` finalization adapter
(`roles/finalization/tasks/disable_old_hub_observability.yml`) gates its MultiClusterObservability delete on
fresh destination-observability proof the same way `decommission` does, but with no
`acknowledge_observability_not_migrated` override available on that path — the acknowledgement variable is
valid only with `old_hub_action: decommission`. In execute mode the adapter also requires
`acm_switchover_execution.checkpoint.enabled: true` (its shared teardown persists a durable identity map
before the delete) and refuses `mode: validate` outright; both refusals fire before any read or delete.

`playbooks/argocd_resume.yml` can recover the Argo CD pause `run_id` from the
configured checkpoint file. When it does, the playbook reads live `kube-system`
namespace UIDs for the hubs it will resume and validates them against the
checkpoint `operation_identity` before including the mutating `argocd_manage`
role. Explicit `run_id` input remains supported and does not require checkpoint
loading.

For a normal two-hub switchover, both form factors reject matching context names
and fail when fresh live `kube-system` Namespace UIDs show the same physical
Kubernetes cluster. The collection performs that check in its preflight identity
barrier. It uses the test-only non-live identity override only in `validate` or
`dry_run`; `execute` and native `--check` still read live UIDs. `--restore-only`
maps to a secondary-only flow, and `--decommission` maps to standalone
decommission, so neither flow uses this normal two-hub predicate.

## Phase 5 Capability Status

| Python / CLI Capability | Collection Phase 5 Status |
|-------------------------|---------------------------|
| ArgoCD auto-sync management | dual-supported |
| ArgoCD resume after switchover | **removed** — use `argocd_resume.yml` after Git retarget |

## Phase 6 Non-Core Capability Status

| Python / CLI Capability | Collection Phase 6 Status | Playbook | Notes |
|-------------------------|---------------------------|----------|-------|
| Hub discovery | dual-supported | `playbooks/discovery.yml` | `scripts/discover-hub.sh` remains supported bridge for context enumeration |
| Decommission old hub | dual-supported | `playbooks/decommission.yml` | Requires explicit non-empty primary kubeconfig/context plus `acm_switchover_decommission.confirmed: true` or `mode: dry_run`; MultiClusterHub teardown records the target UID and the captured operator identity before a UID-guarded delete, then classifies every remaining ACM Pod by owner chain up to the recorded operator Deployment, and fails closed on drain timeout, on an unreadable pass, or on a recorded identity that no longer holds — the same contract as the Python CLI (#290), except for two operator-approved, fail-closed #317 strict-read divergences (built-in named reads, and custom-resource named reads from a stale cached route; the former malformed-`groupVersion` divergence was aligned by #321) recorded in [coexistence.md](coexistence.md). Its RBAC surface now also requires the `open-cluster-management` reads `clusterserviceversions` (get, list), `deployments` (get) and `replicasets` (get) plus `multiclusterhubs` get on the decommission extension; see `docs/deployment/rbac-requirements.md`. MultiClusterObservability deletion goes through a UID-preconditioned guarded delete with a durable per-resource phase record and a fresh completion proof; the standalone playbook declares `acm_switchover_standalone_decommission: true`, never evaluates the destination-observability gate, and refuses a truthy `acknowledge_observability_not_migrated` in `pre_tasks` before any read. Before any delete, `acm_managed_cluster_detachment` requires every ManagedCluster the role would delete (`local-cluster` excluded) to be `ManagedClusterConditionAvailable=Unknown`, or to carry a valid RFC 3339 `deletionTimestamp`, which passes even with `Available=True` or no condition, as runbook Step 14.3 requires and the Python CLI does (#629): otherwise `True`, `False`, a missing condition and an unreadable inventory refuse with no override, and a malformed `deletionTimestamp` makes the inventory unverifiable. The role reads once and never waits; finalization waits first, read-only, in `handle_old_hub.yml` before its old-hub migration-evidence check, only while every blocking cluster is `True` or `False`, up to five lease periods plus 60 s capped at 1800 s, never under check mode, and that wait decides nothing. Each ManagedCluster delete re-checks its own named read and is bound to that read's UID and `resourceVersion` (`acm_uid_guarded_delete` `require_detached_managed_cluster: true`), and a refusal is published in `acm_switchover_decommission_result.refusal` |
| RBAC bootstrap | dual-supported | `playbooks/rbac_bootstrap.yml` | Replaces `scripts/setup-rbac.sh` |

Klusterlet endpoint identity (R4-06): the CLI finds each managed cluster's context in
`KUBECONFIG` by the ManagedCluster API URL; the collection takes it from
`acm_switchover_managed_clusters.<cluster>.kubeconfig`/`.context` and proves that the
context's server is that URL. Both apply the same endpoint rule and reason codes; see
[coexistence.md](coexistence.md#r4-06-klusterlet-endpoint-identity).

## Phase 2 Capability Status

| Python / CLI Capability | Collection Phase 2 Status | Notes |
|-------------------------|---------------------------|-------|
| Input validation | dual-supported | `acm_input_validate` |
| RBAC validation | dual-supported | `acm_rbac_validate` |
| Version validation | dual-supported | `roles/preflight/tasks/validate_versions.yml` |
| Backup / BSL validation | dual-supported | `roles/preflight/tasks/validate_backups.yml` |
| Passive restore validation | dual-supported | `roles/preflight/tasks/validate_backups.yml` |
