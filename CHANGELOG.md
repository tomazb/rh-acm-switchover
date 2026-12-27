# Changelog

All notable changes to the ACM Switchover Automation project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

### Changed

### Fixed

### Removed

## [2.0.0] - 2026-12-25

### Breaking Changes and Upgrade Notes

- **Python 3.10 dropped (Python CLI):** Minimum Python is now 3.11 (supported range: 3.11–3.14;
  container image and collection execution environment remain on Python 3.12). Refs
  [#427](https://github.com/tomazb/rh-acm-switchover/issues/427).
- **ACM 2.11–2.13 dropped; ACM 5.0 added:** Accepted ACM minors are 2.14 (2.14.2 or later), 2.15,
  2.16, 2.17, and 5.0. ACM 2.14.0 and 2.14.1 are excluded because a full credentials restore can
  omit credentials, and minor-version preflight does not enforce this z-stream minimum (upgrade
  2.14 hubs to 2.14.2 or later first). Preflight refuses unmapped minors (`unknown_acm_minor`)
  before any hub mutation. The `acm_backup_schedule` delete-to-pause path (`action: delete` /
  `mode: delete`) is removed. Refs
  [#418](https://github.com/tomazb/rh-acm-switchover/issues/418),
  [#422](https://github.com/tomazb/rh-acm-switchover/issues/422).
- **Managed-cluster RBAC upgrade ([#433](https://github.com/tomazb/rh-acm-switchover/issues/433)):**
  `acm-switchover-operator` and `acm-switchover-validator` Roles in `open-cluster-management-agent`
  now require `get` on `namespaces` (no `resourceNames`). On managed clusters that already run the
  shipped policy, check with
  `kubectl --context <governing-hub> diff -f deploy/acm-policies/policy-managed-cluster-rbac.yaml`;
  re-apply `deploy/acm-policies/policy-managed-cluster-rbac.yaml` only where the cluster uses the
  shipped file unchanged, otherwise add `get` on `namespaces` (no `resourceNames`) to both Roles in
  `open-cluster-management-agent` through your configuration management or manually (see
  `docs/deployment/rbac-requirements.md`). Python preflight now checks managed-cluster RBAC as well:
  missing permission fails closed with `agent_namespace_forbidden`, so a switchover that previously
  passed preflight can now stop when managed-cluster permissions cannot be proven. The check probes
  10 clusters concurrently under a single 180-second deadline (at ~1 s/request, hubs with more than
  ~250 managed clusters with kubeconfig contexts report `worker_timeout`; at ~2 s/request, ~120);
  `--skip-rbac-validation` bypasses both hub and managed-cluster RBAC checks.
- **Ansible Collection safety entry guards (breaking for unsupported invocations):** Partially
  supplied settings dictionaries ([#630](https://github.com/tomazb/rh-acm-switchover/issues/630)),
  `K8S_AUTH_*` environment variables (breaking for AAP jobs with an attached OpenShift/Kubernetes
  API Bearer Token credential; [#669](https://github.com/tomazb/rh-acm-switchover/issues/669)),
  inherited `ignore_errors: true` / `ignore_unreachable: true` (a resolved `false` value is
  permitted; [#742](https://github.com/tomazb/rh-acm-switchover/issues/742)), and templated hub
  settings or `checkpoint.enabled` in `-e` / `extra_vars`
  ([#515](https://github.com/tomazb/rh-acm-switchover/issues/515)) are refused before any
  Kubernetes API call.
- **Ansible Collection protected-decision and action guards
  ([#517](https://github.com/tomazb/rh-acm-switchover/issues/517)):** Reserved internal variable
  names supplied via `-e` / `extra_vars` are refused at protected preflight verdict, primary
  preparation, decommission, and Argo CD recovery decisions and in the three protected action
  plugins (see `ansible_collections/tomazb/acm_switchover/docs/variable-reference.md`).
- **Restore-only default ManagedCluster floor:** Omitted `--min-managed-clusters` (Python CLI) /
  `acm_switchover_operation.min_managed_clusters` (Collection) in restore-only now defaults to `1`
  non-local ManagedCluster instead of `0`; empty restore targets require explicit `0`.

### Supported Versions

- **ACM (upstream-compatible, not yet lab-validated):** 2.14 (2.14.2 or later; 2.14.0 and 2.14.1
  are excluded, and minor-version preflight does not enforce the z-stream floor), 2.15, 2.16, 2.17,
  and 5.0; both hubs must run the identical ACM version including z-stream (container image ships
  the `stable-5.0` `oc` client by default; see
  `ansible_collections/tomazb/acm_switchover/docs/compatibility.md`).
- **Python CLI:** Python 3.11–3.14 (container image and collection execution environment remain on
  Python 3.12).
- **Ansible Collection (`tomazb.acm_switchover`):** Declared `requires_ansible: ">=2.16.0,<2.22"`
  and `kubernetes.core >=6.0.0,<7.0.0`. Supported (repository-tested) `ansible-core` versions are
  `2.16` (`min` lane on Python 3.11) and `2.21` (`current` lane on Python 3.12, `newest-python`
  lane on Python 3.14); `ansible-core` 2.17–2.20 are upstream-compatible, not repository-tested
  (see `ansible_collections/tomazb/acm_switchover/docs/compatibility.md`).

### Verification and Evidence Scope

- Hosted CI matrices (Python 3.11–3.14 and `kubernetes-min-client-cli`; Collection `min`,
  `current`, and `newest-python` lanes in `ansible-collection-foundation` — including collection
  archive verification via `check_collection_archive.py` and installed-archive playbook syntax
  checks — plus `ansible-engine-parity`) and non-live release static gates (including `ansible-test
  sanity`, collection build, and source-tree playbook syntax checks) cover the release commit;
  multi-arch (`linux/amd64`, `linux/arm64`) container image build and digest smoke checks run via
  `container-build.yml` on `release-2.0` rehearsal and at release publication (`main` and the
  `v2.0.0` tag).
- Planned live end-to-end lab runs ([#424](https://github.com/tomazb/rh-acm-switchover/issues/424))
  on the release commit will be reported strictly as **non-certification live evidence** (not formal
  certification). Controller-owned Phase 9 certification segments
  ([#192](https://github.com/tomazb/rh-acm-switchover/issues/192)–[#195](https://github.com/tomazb/rh-acm-switchover/issues/195))
  and full [#121](https://github.com/tomazb/rh-acm-switchover/issues/121) certification continue
  after 2.0.

### Known Limitations

- **Observability object-storage Secret name
  ([#603](https://github.com/tomazb/rh-acm-switchover/issues/603)):** When the destination hub has
  `open-cluster-management-observability`, both form factors require the Secret to be named
  `thanos-object-storage` (`--skip-observability-checks` /
  `acm_switchover_features.skip_observability_checks` does not bypass this check). Support for
  custom names configured in `MultiClusterObservability` is tracked in
  [#603](https://github.com/tomazb/rh-acm-switchover/issues/603) (milestone 2.1).
- **Argo CD management on retry / resume
  ([#586](https://github.com/tomazb/rh-acm-switchover/issues/586)):** Once a migration journal
  exists — or when resuming past primary preparation (or past preflight in Python CLI
  restore-only) — turning Argo CD management on (`--argocd-manage` /
  `acm_switchover_features.argocd.manage: true`) for a retry, or manually resuming Applications
  before retrying, does not trigger the ordinary pause on retry (a recorded rescue re-pause
  obligation is handled separately); in Collection restore-only, retrying after preflight can still
  trigger the ordinary pause when no migration journal exists. Tracked in
  [#586](https://github.com/tomazb/rh-acm-switchover/issues/586) (milestone 2.1).
- **Remaining dynamic templated collection inputs
  ([#515](https://github.com/tomazb/rh-acm-switchover/issues/515),
  [#747](https://github.com/tomazb/rh-acm-switchover/issues/747)):** 2.0 enforces refusal of
  templated hub settings and `checkpoint.enabled` in `-e` / `extra_vars`. Stable inventory values
  and stable templated fields (such as `acm_switchover_execution.mode` when `checkpoint.enabled` is
  a literal boolean in a complete dictionary) are supported; templates whose values change during a
  run (in other extra vars or in inventory/host/group variables) remain unsupported in 2.0 and are
  tracked for enforcement in 2.1 ([#747](https://github.com/tomazb/rh-acm-switchover/issues/747)).
- **No real-time E2E background resource monitor
  ([#610](https://github.com/tomazb/rh-acm-switchover/issues/610)):** The removed
  `phase_monitor.sh` background resource monitor has no replacement in 2.0.

### Added

- **Python 3.14 support for the Python CLI.** The root test matrix in `ci-cd.yml` now runs Python
  3.11, 3.12, 3.13 and 3.14; 3.13 is added so the declared range has no untested version. The
  container image and the collection execution environment stay on Python 3.12.
  `tests/test_ci_guardrails.py` now holds `setup.cfg`, the root test matrix, the CLI floor job and
  every document that states the supported range to one list. Refs
  [#427](https://github.com/tomazb/rh-acm-switchover/issues/427).

- **Collection lane `newest-python`: `ansible-core` 2.21 on Python 3.14.** The collection foundation
  workflow and the `ansible-engine-parity` job in `ci-cd.yml` gain a third lane; `min` (2.16 on
  Python 3.11) and `current` (2.21 on Python 3.12, the execution environment's Python) are
  unchanged. See `docs/compatibility.md` (Python, CI lanes). Refs
  [#428](https://github.com/tomazb/rh-acm-switchover/issues/428).

- **Collection preflight requires the `thanos-object-storage` Secret on the secondary hub (parity
  with Python).** When the secondary hub has the `open-cluster-management-observability` namespace,
  Collection preflight reads that Secret with one strict named read and records the critical result
  `preflight-observability-object-storage-secret`: `pass` when present, `fail` when absent, `error`
  when the read proves neither. It runs for switchover and restore-only, and
  `acm_switchover_features.skip_observability_checks` does not bypass it, as
  `--skip-observability-checks` does not in Python. A Collection run that passed preflight with the
  namespace present and the Secret missing now stops at preflight. The read returns no Secret
  content: `acm_k8s_read_outcome` gains `return_resources` (default `true`). Python
  `ObservabilityPrereqValidator` now records a failed Secret read as a critical failure
  (`thanos-object-storage could not be read on secondary hub`) instead of ending the run with an
  unexpected error. See `docs/reference/validation-rules.md` (Observability Object-Storage Secret).
  Refs [#432](https://github.com/tomazb/rh-acm-switchover/issues/432).

- **Python preflight checks managed-cluster (spoke) RBAC.** It checks the operator permission
  matrix in `open-cluster-management-agent` for non-local ManagedClusters whose API URL selects
  a context in the validated `KUBECONFIG` merge. The new `RBAC Permissions (managed clusters)`
  result appears in `--dry-run` and `--validate-only`. Denied permissions, missing or forbidden
  agent Namespace reads, unusable contexts and failed or timed-out probes are critical. A
  cluster with no matching context is reported as skipped. `--skip-rbac-validation` bypasses
  the check, and Python restore-only records `no_inventory`. The fail-closed `Kubeconfig load`
  for this check now reports invalid input before the switchover can mutate a hub. Refs
  [#433](https://github.com/tomazb/rh-acm-switchover/issues/433).

- **Preflight refuses an ACM minor with no pinned controller contract (Python + Collection).**
  Activation already refused such a minor with `unknown_acm_minor`, but only after PRIMARY_PREP had
  paused the BackupSchedule, disabled auto-import and scaled down the Thanos compactor on the
  primary hub. Preflight now maps each hub's MultiClusterHub `status.currentVersion` (both hubs for a
  switchover, the secondary for restore-only) through the same `ACM_MINOR_CONTRACTS` table and fails
  with `unknown_acm_minor` when the minor is unmapped (for example ACM 2.13 or 5.1) or the version
  does not parse. The inventory must be one complete LIST with exactly one MultiClusterHub
  (`multiclusterhub_unreadable`, `multiclusterhub_not_unique`); Python preflight no longer falls back
  to the first of several. Python reports `ACM controller contract (primary|secondary)`, the
  collection `preflight-acm-controller-contract-<hub>` through the new `acm_migration_evidence`
  `acm_minor_contract` decision; `--validate-only` and validate mode report it. PRIMARY_PREP decides
  again for both hubs at every entry (a resumed run, a hub upgraded after preflight, a direct
  collection role entry), as does the collection restore-only playbook before its Argo CD pause, and
  refuses before any further change of its own. Python activation decides the destination the same
  way before its first write, the temporary `autoImportStrategy` change, so a run resumed at
  `SECONDARY_VERIFY` or `ACTIVATION` makes no activation write before the refusal. These gates cover
  primary preparation's and activation's own writes only: the Argo CD re-pause that a retry runs
  after a failure rescue resumed Applications (Python `repause_argocd_after_rescue`, collection
  `argocd_manage` `repause_recovery`) is intentionally not gated and runs before them. The accepted
  set is the table itself and is unchanged here. `scripts/preflight-check.sh` warns on the same condition
  from `ACM_CONTRACT_MINORS` in `scripts/constants.sh`, held equal to the table by a parity test. See
  `docs/reference/validation-rules.md` (ACM Minor Controller Contract). Refs
  [#418](https://github.com/tomazb/rh-acm-switchover/issues/418).

- `scripts/release/run_static_gates.py` runs the release static gate set without contacting any cluster
  and writes a redacted `static-gates.json` plus a `summary.json` marked `non_live` with
  `certification_eligible: false` and a `non_live_*` status. It records the resolved Python,
  `ansible-core`, and `kubernetes.core` versions, exits non-zero when a required gate fails, and keeps a
  redacted failure summary (rejection class and pytest counts only) when the artifact sanitizer
  rejects a gate's captured output. A guard test proves it makes no cluster call. Refs
  [#420](https://github.com/tomazb/rh-acm-switchover/issues/420).

- Python now logs one warning when a run resumes at `finalization` (including a failed state
  whose last error was in finalization) or reaches the completed no-op banner with only the
  pre-fix `verify_klusterlet_connections` marker and no `verify_klusterlet_connections_v2`.
  The warning says the marker is of unknown provenance and names the operator hold in
  `docs/operations/usage.md`. `--validate-only` does not warn. The run proceeds unchanged: no refusal, rewind, flag, automatic
  re-verification, or state/journal schema change. The hold documentation now links from the
  resume and state-management sections, adds the pre-fix log line as a provenance clue, and
  describes how to recognise an affected Collection checkpoint. Refs
  [#352](https://github.com/tomazb/rh-acm-switchover/issues/352).

- **R4-04 migration evidence workflow (Python + Collection, PR C).** Activation durably journals the
  Backups the restore controller will use (`migration_backups`, schema 2) before any Restore mutation.
  Restore PATCH and DELETE requests use UID/resourceVersion guards. CREATE sends one POST, never adopts
  or reconciles an existing object, and records identity only after validating the accepted response
  and a strict post-create read. Completion is recorded only from the method-specific ACM phase plus
  the lane-specific Velero child proof. `passive_patch` and the
  one-shot `passive_restore` keep ManagedClusters `latest`; `full_restore` (and restore-only) writes the
  concrete Backup names; every accepted Backup and child is concrete and journaled, and a resume reuses
  the journal without refreezing. Post-activation records the name check (or a journaled waiver) and
  `post_activation.completed_at` last. Finalization runs a durable Restore-cleanup transaction
  (teardown revalidation, intent, guarded DELETE, bounded absence poll; `recovery_required` with
  `absent_without_completion`, `replacement_uid` or `replacement_during_poll`) before BackupSchedule
  enablement and every old-hub action, and gates every integrated old-hub action on the complete
  evidence (`cleanup_not_terminal`, `activation_names_unverified`, `locator_occupied`). Each form
  factor keeps its own journal; there is no cross-form-factor resume. See `docs/operations/usage.md`
  (Migration Evidence). Coverage is fake-backed, fixture-backed and static only; it is not live
  certification evidence.
- R4-04 operator inputs: `--skip-managed-cluster-expectations` with
  `--managed-cluster-expectation-waiver-scope|-actor|-reason|-request-id` (collection
  `skip_managed_cluster_expectations` and `managed_cluster_expectation_waiver`), an audited waiver of
  the expected-ManagedCluster name check only; and `--repair-migration-cleanup` with
  `--cleanup-repair-actor|-reason|-evidence|-run-id|-operation-id` (collection
  `migration_cleanup_repair`), an audited acknowledgement of a cleanup in `recovery_required`.
- Collection module `acm_migration_evidence`, the I/O-free mirror of the Python activation,
  post-activation and Restore-cleanup decisions; `acm_restore_guarded_mutation` `action: create`;
  `acm_k8s_read_outcome` `read_mode: discover` and `request_timeout`.
- Explicit Argo CD recovery after a phase failure under a migration journal (PR C decisions amendment
  section 2.2, both form factors): resume-on-failure durably records a re-pause marker outside the
  journal before resuming, never rewinds to primary preparation, and the retry re-pauses Argo CD
  before any further phase work (secondary hub only for restore-only), including a finalization
  retry that then refuses a journal lacking post-activation evidence. A marker clear that fails
  after its checkpoint replacement became visible writes the marker back and fails the retry, in
  both form factors.
- Stable refusal code `controller_lane_changed` (Python + Collection) when the destination hub's ACM
  minor no longer matches the minor the migration journal was frozen on; the controller contract
  never changes mid-transaction.

- R4-04 PR B migration-evidence model, dormant (Python + Collection, mirrored, pure): pinned
  cluster-backup-operator Backup selection for the accepted ACM minors (direct `latest` and exact-first
  correlated generic selection, seven-field Backup projection), Velero child evidence (owner,
  role, cohort and completion rules for `passive_patch`, `passive_restore` and `full_restore`,
  generated-name collision prediction before mutation), and the `migration_backups` journal
  validator (lifecycle, cleanup state machine, transitions, waiver, repair, Restore spec
  fingerprint). One shared vector fixture holds both form factors equal.
- R4-04 PR B guarded ACM Restore mutation primitives, dormant: Python
  `KubeClient.json_patch_custom_resource_guarded` / `delete_restore_guarded` and the collection
  module `acm_restore_guarded_mutation` send one JSON Patch guarded by `test` operations on UID,
  resourceVersion and the raw ManagedClusters Backup name (replacement `latest` only), or one
  UID- and resourceVersion-preconditioned delete; a conflict, timeout, unreadable or
  identity-mismatched response is never reported as an accepted change, and dry-run/check mode
  sends nothing. No new RBAC: existing Restore `patch`/`delete`.
- R4-04 PR B migration journal persistence facades, dormant: Python `RunRecord.migration_backups()`
  / `record_migration_backups()` and the collection `checkpoint_phase` `status: update` read and
  write the `migration_backups` journal only through each side's journal validators, as one complete,
  durably written value; an invalid, partial or unknown-version journal blocks rather than
  reading as absent, and the Python `RunRecord` journal read also blocks on a state whose `config`
  is not a mapping. `status: update` accepts only `migration_backups` in `operational_data` and
  always proves the operation identity, reset options or not. While a journal
  exists, a collection `reset_from: preflight`/`primary_prep` is refused when it would move the
  checkpoint back before the freeze (it would prune a completed phase, or the requested phase is
  pre-freeze) and is otherwise a no-op; an explicit `status: reset` of `preflight` or
  `primary_prep` is refused with or without `reset_from`; an invalid journal refuses every
  `reset_from` and every `status: reset`; a `status: fail` of `preflight` or `primary_prep` is
  refused while the journal key is present (valid or not), while a fail of `activation` or later
  is always recorded; for a journal-bearing schema 1.0 checkpoint the collection refuses the
  schema 1.0 rebuild that would discard operational data, while journal-preserving `reset_from`
  rebuilds remain allowed, in check mode as in execution; and, only while a journal is present,
  Python refuses the implicit resets (context mismatch, missing contexts on an in-progress state,
  `--force` on a stale completed or unresumable failed state) with a pointer to `--reset-state`,
  writing nothing to the state file: the refusal is not recorded as a run error, and a `--dry-run`
  rehearsal skips its state rollback, which would be the only write. Every collection reset guard checks for the journal slot
  first, so a checkpoint without one, a non-mapping `operational_data` included, resets exactly as
  before. No phase writes a journal yet, so runs without one are unaffected.
- R4-03 PR D ManagedCluster teardown (Python + Collection): strict inventory, Hive
  `preserveOnDelete` guard, durable UID before UID-preconditioned DELETE, no-drain
  phase sequence, survivor aggregation, and dry-run/check-mode parity.
- Decommission extension `managedclusters` named `get` (with existing `delete`) so
  standalone teardown RBAC is self-consistent with UID/absence-proof reads; mirrored in
  Python/Collection `DECOMMISSION_CLUSTER_PERMISSIONS`, bundled manifest, and Helm.
- **MultiClusterHub operator identity and owner-chain Pod classification (#290).** Both form
  factors now capture the ACM operator Deployment from the MultiClusterHub-owning
  ClusterServiceVersion — Python `modules/decommission_identity.py`, Collection
  `acm_pod_owner_classify` over `plugins/module_utils/pod_owner_classify.py` — or record an
  explicit unavailable identity, and decide Pod ownership by owner chain to that recorded
  Deployment. Shared identity vectors and parity tests hold the two implementations equal.
  RBAC follows: the operator Role in `open-cluster-management` gains `clusterserviceversions`
  get, list (`operators.coreos.com`), `deployments` get and `replicasets` get (`apps`), and the
  decommission extension ClusterRole moves from `multiclusterhubs` delete to get, delete. Both
  validators require these on standalone and integrated decommission.
- Added one shared strict Kubernetes read contract across both form factors (R4-03). The Python CLI
  gains `lib/strict_read.py` (`StrictReadOutcome`, `StrictReadStatus`) plus six strict `KubeClient`
  producers — `list_custom_resources_strict`, `get_custom_resource_strict`, `get_namespace_strict`,
  `list_pods_strict`, `get_deployment_strict`, and `get_replicaset_strict` — and the Collection's
  `acm_k8s_read_outcome` module is extended to the same algebra. A strict read distinguishes a
  positively complete inventory from a positive absence proof from an unverifiable error: an error
  is never absence, absence never carries an inventory, and neither ever synthesizes a
  `resourceVersion`. Lists paginate completely under a fixed page size and page budget, every page
  of one read must be served at page 1's snapshot revision, and an expired continuation restarts
  the whole read exactly once before failing closed. Kind absence is proven only by a successful,
  decoded, structurally valid `APIResourceList` that lacks the exact canonical resource name, which
  callers supply explicitly and the code never synthesizes from `kind`.
- Phase 9 lab readiness checklist separating Tier A physical-identity readiness from Tier B ACM/OADP/GitOps known-state preparation.

- Added the disabled-by-default Phase 9B lab-controller live discovery client for bounded typed read-only physical hub
  identity proof, complete pagination, freshness/provenance binding, stable distinct fingerprints, and fail-closed
  recursively audited non-certification artifacts. Logical-role and mutation authority remain deferred to Phase 9C.
- Added live RBAC bootstrap certification scenario (`rbac-bootstrap-live`) for release validation that validates applied cluster permissions end-to-end using SubjectAccessReview against live or disposable clusters.
- Added opt-in environment variable `ACM_ENABLE_LIVE_RBAC_CERTIFICATION` to gate live RBAC certification; the scenario is skipped when not explicitly enabled, keeping normal release validation safe for production environments.
- Added `tests/release/checks/rbac_certification.py` module that validates operator and validator role permissions, including MCO delete permission for old-hub finalization and full decommission delete permissions.
- Added `docs/deployment/rbac-live-certification.md` guide explaining live certification setup, execution flow, artifacts, and comparison to static RBAC parity checks.
- Added example release profile `tests/release/profiles/full-release-with-rbac-cert.example.yaml` demonstrating live RBAC certification scenario configuration.
- Added UID-preconditioned MultiClusterObservability deletion with a durable per-resource phase record and a
  fresh completion proof on every path that deletes it: Python `KubeClient.delete_custom_resource_preconditioned`
  plus the shared `Decommission._teardown_resource` phase machine, and the collection's
  `acm_uid_guarded_delete` module.
- Added the destination-observability gate that runs before that MultiClusterObservability delete on an
  integrated switchover, with its override `--acknowledge-observability-not-migrated` (Python) /
  `acm_switchover_decommission.acknowledge_observability_not_migrated` (collection), valid only for an
  integrated switchover with `old_hub_action: decommission`.
- Added cluster-scoped `get` on `multiclusterobservabilities` to the standalone decommission RBAC extension
  (`deploy/rbac/extensions/decommission/clusterrole.yaml` and its collection-bundled and Helm-rendered copies)
  and to the Python/collection standalone permission tables, because the standalone teardown reads the named
  MultiClusterObservability before deleting it and again for the final absence proof, so the extension is
  self-consistent with the calls that teardown makes.

### Changed

- `main` follows releases. `AGENTS.md` now defines `main` as the default branch that always points
  at the latest release: it moves only by fast-forward to a release commit, as a publishing step of
  that release, and is never force-pushed. `ansible` stays the development branch.
  `docs/getting-started/install.md` no longer downloads the `main` branch archive as the "latest
  release" or upgrades with `git pull origin main`; it installs and upgrades from a release tag that
  the operator picks, and the `Published image` note across `docs/getting-started/install.md`,
  `docs/getting-started/container.md`, and `docs/operations/quickref.md` reconciles unpinned
  `latest`/`sha-<commit>` build tags with `main` following releases. `docs/development/ci.md` holds
  the per-release fast-forward procedure, matches `container-build.yml`'s `Test Container Image`
  triggers (`main`, release tags, and manual runs), and no longer says to push a test commit to
  `main`. `ci-cd.yml` no longer names the nonexistent `develop` branch. Five guardrails hold this:
  workflow branch filters name only branches in the `AGENTS.md` branch policy; the validation
  workflows run on pushes to every policy branch; `ci-cd.yml` and the collection workflow have no
  path filter on push; `AGENTS.md` states the `main` rule and puts the fast-forward of `main` before
  the tag; and operator documents contain no branch-ref download and no git command whose ref
  operand names a policy branch. Refs
  [#546](https://github.com/tomazb/rh-acm-switchover/issues/546).

- The container image now ships the `stable-5.0` OpenShift client by default. To match an older hub,
  build the image with `--build-arg OC_VERSION=<X.Y>`. Refs
  [#423](https://github.com/tomazb/rh-acm-switchover/issues/423).

- **Decommission refuses while any ManagedCluster is still attached to the old hub (Python +
  Collection).** Runbook Step 14.3 stops a decommission while a ManagedCluster still reports to the
  old hub, because deleting it uninstalls the cluster's workloads. Before anything is deleted, both
  form factors now check every ManagedCluster the teardown would delete (`local-cluster` excluded),
  using the strict inventory rules. Each must be `ManagedClusterConditionAvailable=Unknown`.
  `True`, `False`, a missing condition, and an unreadable or malformed inventory refuse. A missing
  condition shows only that the hub cannot show the cluster detached; the refusal asks the operator
  to confirm on the cluster that its klusterlet no longer reports to this hub before removing it by
  hand. A cluster with an RFC 3339 `deletionTimestamp` does not block. An unserved ManagedCluster kind refuses
  unless an earlier run recorded ManagedCluster teardown. There is no override. The check runs
  before the MultiClusterObservability substep and before the first prompt, and on `--dry-run`,
  collection `dry_run` and check mode too. The Python CLI reads once more, without waiting, after
  the first requested substep's prompt and before that substep's first delete. Each ManagedCluster delete checks again on its own named read, sends that read's UID
  and `resourceVersion` as preconditions, re-judges after every conflict (at most three DELETEs; the
  third conflict is re-read without another DELETE: a cluster gone by then goes on to the absence
  proof, and one still the same and detached fails closed), and stops the substep if the cluster
  has reconnected; deletes before that stay done. An unexpected error in the collection's
  per-delete check fails with `unexpected_error` and stops the substep, as an unexpected exception
  does in the Python CLI. Decommission itself reads once and never waits. An integrated switchover
  with `old_hub_action: decommission` first waits read-only, before its fresh old-hub
  migration-evidence check so that check stays immediately before the decommission, only while
  every blocking cluster is `True` or `False` and never in a preview, up to five times the largest
  `leaseDurationSeconds` (60 when unset) plus 60 seconds, capped at 1800 seconds. That wait decides
  nothing: decommission's own single read afterwards refuses or passes. A gate refusal publishes
  `changed: false` even after an earlier decommission in the same play. Banners, prompts and refusals name the hub by context and API server
  (scheme, host and port only), with counts. A refusal cites Step 14.3 and lists each blocking
  cluster; one from the checks before the first delete also says nothing was deleted. A
  per-delete refusal, including the one a Python `--dry-run` preview reports, names only the
  cluster it judged. It is recorded in `DecommissionResult.refusal`, `decommission-report.json`
  (when `--report-dir` is set) and `acm_switchover_decommission_result.refusal`. In the collection the modules decide every refusal,
  and the ManagedCluster family's working variables use the reserved `_acm_` prefix (all but the
  role-wide `acm_switchover_decommission_outcomes` map, which decides nothing).
  New: `lib/managed_cluster_detachment.py` and its collection twin, the `acm_managed_cluster_detachment`
  module (whole inventory or one named cluster, and a `report_only` wait that never fails the task,
  for finalization's read-only wait), the `require_detached_managed_cluster` option of
  `acm_uid_guarded_delete`, and `tests/test_managed_cluster_detachment_parity.py`. See
  `docs/operations/usage.md` (Decommission Old Hub). Refs
  [#629](https://github.com/tomazb/rh-acm-switchover/issues/629).

- **Breaking: the ACM support set for 2.0 is 2.14, 2.15, 2.16, 2.17 and 5.0 (Python + Collection +
  Bash).** ACM 2.11, 2.12 and 2.13 are no longer accepted: in the Python CLI and the collection,
  preflight refuses them with `unknown_acm_minor` before any change, as do the primary-preparation
  and activation entry gates. The Bash `scripts/preflight-check.sh` only warns about them and still
  exits 0 when no other check fails, so its exit status is not the refusal gate.
  ACM 5.0 is accepted on the `active_2_17` controller contract; 2.14–2.16 stay on
  `legacy_2_12_2_16` (contract names are historical identifiers and are not renamed). Each minor is
  re-pinned to the cluster-backup-operator commit of its newest z-stream on 2026-12-01: 2.14
  `f424f422` (2.14.7), 2.15 `7359da0b` (2.15.9), 2.16 `7605595e` (2.16.7), 2.17 `05387311` (2.17.4)
  and 5.0 `a92dcaa6` (5.0.1). `ACM_MINOR_CONTRACTS` and `PINNED_CONTROLLER_SHAS` change in both form
  factors, `ACM_CONTRACT_MINORS` in `scripts/constants.sh` follows, and the shared R4-04 vectors run
  on the five lanes with their source ranges moved to the new pins
  (`docs/plans/2026-12-07-r4-04-acm-contract-matrix-2-0-source-line-map.md`). A migration journal
  that a development build froze on ACM 2.12 or 2.13 is invalid (`malformed_restore`) and is
  refused by the early journal check before any activation, post-activation or finalization write,
  the `import-controller-config` ConfigMap included; only a failure-rescue retry's Argo CD re-pause
  may run first. Recovery is in `docs/operations/usage.md` (Migration Evidence): finish with the
  build that froze the journal while the hub still runs that minor, otherwise inspect by hand and use
  the full reset (`--reset-state`, or `acm_switchover_execution.checkpoint.reset: true`). ACM 2.14
  means 2.14.2 or later (upstream fix #1449); the tool does not check the z-stream. The evidence
  tier is "upstream-compatible, not repository-tested": the controller contract is fixture-tested
  against pinned source, not lab-validated (#424). See
  `ansible_collections/tomazb/acm_switchover/docs/compatibility.md` (ACM, MCE and OpenShift). Refs
  [#422](https://github.com/tomazb/rh-acm-switchover/issues/422).
- `--decommission` no longer requires `--method` and `--old-hub-action`. A
  standalone decommission never read either value. Both are still accepted,
  and `decommission-report.json` records `null` for a value that was not
  given. `--primary-context` stays required (#543).
- **The collection archive no longer ships `tests/` (#544).** `galaxy.yml` now sets
  `build_ignore` for `tests` and for the playbooks' default output directories (`.state`,
  `artifacts`, `kubeconfigs`), so `ansible-galaxy collection build` packs only the collection's
  runtime files. `scripts/release/check_collection_archive.py ARCHIVE` fails unless the archive is
  one complete gzip tar that holds exactly the collection files that git tracks outside `tests/`,
  without `galaxy.yml`, plus the `MANIFEST.json` and `FILES.json` that the build generates. Data
  after the tar's end, a member under `tests/`, a file git does not track, a directory that holds
  no shipped file, a missing tracked file, a link, a duplicate or a non-canonical member name each
  fail it. Both collection CI lanes run it on the archive they build, then install the archive
  into a new directory, with `--force` because without it nothing is installed when another
  directory on the collections path holds the same version, and syntax-check every playbook from
  the installed copy with the checkout off the collections path.
  Refs [#544](https://github.com/tomazb/rh-acm-switchover/issues/544).

- CI now also runs on pushes to the `release-2.0` stabilization branch (`ci-cd.yml`,
  `ansible-collection-foundation.yml`, `security.yml`) and on pull requests that target it
  (`ci-cd.yml`; the collection workflow already runs on every pull request).
  `container-build.yml` is unchanged. `AGENTS.md` records the `release-2.0` branch policy as
  an exception to the `ansible` base rule. Refs
  [#421](https://github.com/tomazb/rh-acm-switchover/issues/421).

- The local test runner retains temporary directories for failed root and release-helper tests from one recent
  session. The opt-in E2E lane keeps its results in a separate temporary root with pytest's default retention.

- **Result IDs in the Python CLI's `preflight-report.json` changed (#606).** A check that the
  collection also runs now has the collection's `id`, for example
  `preflight-kubeconfig-primary-connectivity` instead of `preflight-api-connectivity-(primary)`. No
  ID contains parentheses any more. `details.check`, `status`, `severity`, `source`, the number of
  results and the exit codes are unchanged, and so are the collection's IDs. No tagged release
  contained the old IDs. If you parse Python reports made from the `ansible` branch, match the new
  IDs, or match `details.check`, which did not change. Six checks that the two form factors split
  differently keep different IDs; they are listed under "Preflight result IDs" in the collection's
  `docs/artifact-schema.md`.

- **Root tests no longer need Ansible; engine-parity tests have their own CI lane (#371).** The two
  tests that hard-require the Ansible engine moved to `tests/ansible_engine/`, which errors (never
  skips) when Ansible is absent and runs in the new `ansible-engine-parity` CI job on ansible-core
  2.16 and 2.21. `requirements-dev.txt` no longer declares `ansible-core`. `./run_tests.sh` now
  refuses to run when Ansible is importable, so a `.venv` built from the old `requirements-dev.txt`
  must be rebuilt.

- **Python CLI `kubernetes` floor raised to 29.0.0 (#358).** The root `requirements.txt` now
  declares `kubernetes>=29.0.0`. The previous `>=28.0.0` was unreachable there: 28.1.0, the lowest
  final release it admitted, requires `urllib3<2`, while the root also requires
  `urllib3>=2.6.3,<3`. The Ansible Collection keeps `kubernetes>=28.0.0` (lowest final release
  28.1.0), so the two form factors now declare different client floors. This is a dependency
  support boundary only; runtime behaviour and parity are unchanged. CI replaces
  `kubernetes-min-client` with `kubernetes-min-client-cli`, which installs the complete root
  requirements at 29.0.0, and `kubernetes-min-client-collection`, which installs only the
  collection requirements at 28.1.0 and also runs the shared R4-06 parity harness there. New guardrails fail on any disagreement between the
  declared floors, the CI pins and `docs/compatibility.md`.
- **Explicit `--min-managed-clusters` / `min_managed_clusters` is now an additional floor (R4-04).**
  It no longer replaces the expected names derived by preflight, and explicit `0` permits an empty
  destination only when no name is expected. Use the audited waiver to lift the name check.
- **ACM Restore completion is stricter (R4-04).** The activation completion proof accepts only
  `Finished` (a patched passive sync Restore also `Enabled`, with the full child proof) and requires
  every required Velero child Restore to be `Completed`; `Completed` and benign `FinishedWithErrors`
  are no longer accepted for the activated Restore. The benign `FinishedWithErrors` rule remains for
  the pre-activation passive sync readiness check only. On ACM 2.14–2.16, a `passive_patch` whose
  passive sync Restore has an owner child bound to a dedicated hive or cluster credential Backup,
  including a historical one, cannot complete.
- Activation no longer recreates the passive sync Restore after a failed `restore-acm-activate`
  create: the error says whether the passive Restore was deleted and the re-run re-proves the hub
  from the journal. A Restore at the target name that the journal does not record is never adopted,
  and a recorded mutation or wait step without its journal evidence refuses (with `--reset-state`
  guidance where only a fresh run can recover).
- A migration journal blocks the implicit resets (`--force` on a stale completed or unresumable
  failed state, context mismatches); `--reset-state` / `checkpoint.reset: true` remain the explicit
  fresh-run boundary. A resume at finalization whose journal lacks `restore.completed_at` or
  `post_activation.completed_at` refuses on both sides.
- **Breaking (Collection):** the Ansible Collection refuses any `K8S_AUTH_*` environment
  variable, an empty one included, before its first Kubernetes request (#669).
  `kubernetes.core` took the API server and credentials from these variables in place of the
  hub kubeconfig and context, while the collection's own clients, such as its UID-guarded
  deletes, did not, so one run could read one cluster and change another. The check looks at
  the process environment and the Ansible `environment` keyword on the controller, before any
  module is dispatched, then runs a check module in the environment the task's modules run in,
  module interpreter included. It runs first in the `switchover`, `restore_only`,
  `decommission` and `argocd_resume` playbooks, in every role entry but `discovery`'s (which
  sends no Kubernetes request) and in the documented `tasks_from` entries, untagged and with
  `ignore_errors: false`; the eight collection modules that build a Kubernetes client refuse on
  their own, every `checkpoint_phase` call refuses names in the process environment and the
  keyword and checks the module environment before each live identity read (accepting only a
  positive clean result from the check), and every `always` or `rescue` section that writes a
  report (the
  switchover and restore-only reports, the decommission summary, the preflight report on
  failure) starts with it, so a run refused at its entry check writes no checkpoint and no report. It refuses in
  check mode too and under every tag selection that runs protected Kubernetes work, naming the
  variables but never their values; there is no opt-out. The `environment` keyword must resolve
  to the same variable names for every task of the run: the entry check sees it once, at entry,
  and keywords whose names change between tasks are unsupported in 2.0 (#515). Unset the
  variables and put no credentials in `environment` keywords: Ansible prints keyword values in
  `-vvv` module commands and, for an invalid keyword, can print them even at normal verbosity.
  In Ansible Automation Platform do not attach an "OpenShift or Kubernetes API Bearer Token"
  credential; supply the hub kubeconfig files through `acm_switchover_hubs`.
  `--start-at-task` starts past the entry checks and is unsupported in 2.0 (#515); such
  a run can change the checkpoint and replace an earlier report even though a module refuses. The
  Python CLI is unaffected.
- **Breaking (Collection):** the Ansible Collection refuses a run whose caller hands a role
  `ignore_errors: true` or `ignore_unreachable: true` from the play, a block, a `roles:` entry,
  `import_role` or the `apply` of `include_role` (#742). Under `ignore_errors` Ansible ignored the
  refusals that protect the collection's writes and ran no `rescue`, so a role could delete what it
  had just refused to delete and end with exit code 0. Under `ignore_unreachable` a read that did
  not reach its host looked like one that found nothing, and the entry check itself could be passed
  over. The entry check that refuses `K8S_AUTH_*` now refuses both, before the first Kubernetes
  request, in check mode as well, with no checkpoint and no report written. A template must
  resolve to false to pass. Remove the keyword; to handle a failed run,
  call the role with `include_role` in a block that has a `rescue`. `ignore_errors: true` on
  `include_role` itself is not inherited by the role and is not refused, so the shipped playbooks
  are unaffected. The Python CLI is unaffected.

- **Collection execute mode requires the checkpoint (R4-04).** An executing `activation` refuses
  without `acm_switchover_execution.checkpoint.enabled: true`, because the journal lives there.
  Direct `activation`, `post_activation` and `finalization` role entries validate their operator
  inputs, restore the recorded ManagedCluster expectation, and (activation and post-activation, in
  execute mode, without an explicit minimum) refuse when none is recorded; a direct `validate` entry
  mutates nothing.
- Finalization order (both form factors): the journaled Restore cleanup runs first, then the
  conditional old-hub observability teardown, then the generic cleanup of other-name switchover
  Restores (only once the journaled cleanup is terminal) and a fresh locator-absence gate before
  BackupSchedule enablement, then the old-hub disposition. BackupSchedule inventory reads are
  strict: an unreadable inventory refuses to change BackupSchedules.
- **Breaking (collection module interface):** `acm_restore_info` is now preflight passive-restore
  analysis only. The `method`, `activation_method` and `backup_name` options and the `patch`,
  `operation` and `wait_target` outputs are removed, and it always reports `changed: false`;
  activation plans through `acm_migration_evidence`.

- The root test lane (`run_tests.sh` and CI) and the collection unit and integration lanes
  (`ansible-collection-foundation.yml`) now run under `pytest-xdist` with
  `-n auto --dist worksteal` (#312). `pytest-xdist>=3.2.1,<4` is added to `requirements-dev.txt`
  and to the collection workflow's dependency install. Release-framework, live certification,
  E2E, and collection scenario lanes stay serial, and `setup.cfg` does not enable parallelism by
  default. `tests/test_ci_guardrails.py` now fails if a serial lane gains `-n`/`--dist`, a
  parallel lane loses them, or `setup.cfg` enables xdist globally.
  - The `ordered_bounded_map` worker-timeout tests replace their 40 ms wall-clock bounds.
    - Workers block on an event.
    - The deadline passed to `wait` is recorded, which proves one shared batch deadline. The
      previous bound let a per-future wait pass.
    - The remaining wall-clock checks are generous ceilings.
      - The single-worker call has 2 s.
      - The batch has N × deadline, the hard lower bound of any per-future waiting, which leaves
        (N − 1) × deadline of scheduling slack.
  - The ManagedCluster rescue-contract tests in `test_decommission_role_contracts.py` inject
    their deliberate fault into a private copy of the collection. They no longer rewrite the
    shipped `teardown_one_managed_cluster.yml` in place, which under parallel workers leaked the
    fault into concurrent tests and could leave the tracked role file corrupted. They now also
    assert that the injected task is what failed. The redundant blanket-rescue variant is
    folded into a parametrized test.
  - `tests/e2e/conftest.py` fails every selected `e2e`-marked test inside a pytest-xdist
    worker before any fixture runs. An inherited `-n`, for example from `PYTEST_ADDOPTS`, is
    now accepted rather than rejected. Serial runs, `-n 0` and `--collect-only` are unaffected.
  - The connection-failure runtime test keeps its unused port bound for the whole run, so a
    concurrently started fake API server cannot be handed the same port.
  - The decommission check-mode fixtures run their `ansible-playbook` harness once per pytest
    run rather than once per worker.
    - The shared result lives in pytest's temporary root, keyed by the xdist run ID.
    - It is written atomically.
    - A failed run is not repeated by the other workers.
- Documentation now publishes the complete decommission substep outcome
  vocabulary (`not_requested`, `precondition_noop`, `completed`, `refused`,
  `failed`), distinguishes `precondition_noop` from `completed`, and clarifies
  that R4-03 resource and resume-continuity identity is not wrong-target hub
  identity. This records behavior already implemented; it adds no runtime
  behavior (#309).
- `AGENTS.md` now binds verification claims to the condition actually established on the
  exercised test surface, distinguishing unapplied, surviving, detected, and
  unrelated-failure mutation outcomes; requires a static guard to protect its semantic
  contract once equivalent syntactic evasions show spelling enumeration is not converging;
  and requires a current, concrete justification before a proposed design requirement
  becomes mandatory, keeping justification separate from implementation authorization
  (#292).
- The Collection `acm_k8s_read_outcome` module now reclassifies a **positive** discovery miss from
  `read_status: error` to the new `read_status: kind_not_served`, so a caller can tell "this cluster
  does not serve that kind" from "this read could not be verified". Every unverifiable discovery
  outcome — HTTP 404, 401/403, 5xx, timeout, TLS or transport failure, decode failure, or a
  malformed discovery document — remains `error`. The module also always publishes a
  `resource_version` result key, which is the real revision on `ok` and `null` on every other
  outcome.
- **Breaking (collection module interface):** `acm_k8s_read_outcome` now requires a
  `resource_name` input — the exact canonical Kubernetes APIResource name (plural) for `kind`,
  never synthesized from `kind`. Both in-repo call sites are updated in this change, but any
  out-of-tree playbook invoking this module directly must add it; a missing or blank value is
  rejected as `read_status: error` before any client work.
- Normal two-hub switchovers now fail closed when the primary and secondary
  contexts are identical or resolve to the same live `kube-system` Namespace
  UID. The distinct physical-hub guard runs before a mutation-capable phase in
  both supported form factors; restore-only and standalone decommission flows
  are unchanged.
- Recorded that Issue #188 satisfied the Phase 9B live-exit gate. Current-status docs no longer say that
  gate remains blocked. Fake API tests and Phase 9B artifacts remain non-certification; Phase 9C stays
  blocked.
- Refreshed `AGENTS.md` into a policy-first durable repository authority (#245). It now states repository-wide invariants and delegates changing detail to named authority documents, adding a mandatory start gate, an ordered authority hierarchy for resolving conflicts, a governed finding-disposition model, and a verification matrix keyed to the changed surface. Removed stale content that the repository had outgrown: the "monolithic orchestrator" description of the Python CLI, the claim that each phase handler checks the current phase, the "Phase 9B remains blocked" status, a command mislabelled as the full suite, and duplicated parity and module inventories. Release governance now names all eight enforced version surfaces, including `ansible_collections/tomazb/acm_switchover/galaxy.yml`, and defers to the collection compatibility authority for supported versions. Claude-specific hook, SKILLS, and graphify mechanics moved to `CLAUDE.md`; documentation guardrails now assert durable policy semantics instead of historical issue-specific sentences.
- **The collection archive now contains the MIT license text (#567).** The collection directory holds
  a copy of the repository's `LICENSE`, a test keeps the two identical, and the archive check fails for
  an archive without it. The `galaxy.yml` description no longer calls the collection a "foundation": it
  names the workflows the collection runs. `galaxy.yml` also gains the `issues` URL. The version and
  the `license` key are unchanged. Refs [#567](https://github.com/tomazb/rh-acm-switchover/issues/567).

- **Ansible Collection supported-version contract (breaking for `ansible-core` 2.15 users).** The collection now requires `ansible-core >=2.16.0,<2.22` (was `>=2.15.0`, unbounded) and `kubernetes.core >=6.0.0,<7.0.0` (was `>=3.0.0`, unbounded). `ansible-core` 2.15 has been EOL since November 2024 and is rejected by every `kubernetes.core` release from 5.4.4 onward; the previous unbounded constraints resolved `kubernetes.core` 6.5.0 against a 2.15 lane, which warned `does not support Ansible version` while CI still reported success. Collection CI now runs a two-lane matrix (`ansible-core` 2.16 on Python 3.11, 2.21 on Python 3.12) on pull requests **and** on pushes to `ansible`, and fails instead of warning when a resolved collection does not support the lane. The collection `requirements.txt` floor moves to `kubernetes>=28.0.0`, matching the repository root. `ansible_collections/tomazb/acm_switchover/docs/compatibility.md` is the new single authority for supported versions, the AAP posture, and the local validation commands (#244).
- Repaired the collection execution-environment definition, whose base image `quay.io/ansible/ansible-runner:stable-2.15-latest` did not exist — that image repository has been unmaintained since 2022. It now builds from `docker.io/redhat/ubi9:latest` with an explicit `ansible-core` pin, and is documented as a build input that is not repository-tested. No AAP or certification claim is made (#244).
- Clarified that ordinary development accumulates under `[Unreleased]` without version bumps or tags, while explicit releases synchronize every version location and tag the exact release commit.
- Deduplicated the Ansible preflight RBAC validation task file: primary/secondary hub blocks now run through one hub-parameterized shared task file (`validate_rbac_hub.yml`) driven by an explicit per-hub table, mirroring the Python H1 hub-role loop (Thermos `R2-H3`); registered facts, fail-closed CRD discovery behavior, and operator-facing messages are unchanged.
- Python RBAC validator cluster table (`VALIDATOR_CLUSTER_PERMISSIONS`) is now derived from the operator table by stripping mutating verbs, with the managedclusters `patch` exception recorded as explicit, import-time-verified data; primary/secondary hub RBAC validation is deduplicated behind a hub-parameterized `_validate_hub()` loop. No behavior change: permission sets, fail-closed semantics, and operator-facing messages are unchanged (Thermos `H1`).
- Python state and collection checkpoints now bind resume validation to live hub cluster identities, rejecting same-context retargeting to a different cluster before mutation.
- Collection preflight now refreshes MultiClusterHub discovery during execute-mode runs even when tests or callers pre-seed discovery variables, preventing stale cached MCH data from satisfying live mutation validation.
- Live RBAC certification now derives its positive permission matrix from the Python RBAC validator, supports profile-driven hub scopes, treats explicitly selected live certification as blocking, and records collision-safe SAR request/evidence artifacts.
- Local `run_tests.sh` now treats CI-equivalent `black`, `isort`, `mypy`, and `bandit` checks as hard failures by default, with `STRICT_QUALITY=0` available only for advisory local runs.
- Restore-only now requires at least one restored non-local ManagedCluster by default when no explicit minimum is provided; operators must explicitly opt into an empty restore target. This supersedes the `[1.7.10]` description that "restore-only pins the expectation to `0`": as of `[2.0.0]`, omitted `--min-managed-clusters` in restore-only defaults to `1`, and an empty target requires explicit `--min-managed-clusters 0` (Python CLI) or explicit `acm_switchover_operation.min_managed_clusters: 0` with no expected names (collection), which permits it through both activation and post-activation. The collection's `acm_switchover_operation.allow_zero_managed_clusters: true` is not sufficient on its own: it lowers only the post-activation floor, and only when the minimum is omitted; activation still requires one restored non-local ManagedCluster.
- Python CLI ArgoCD resume-only now fails closed when the provided contexts do not match the state file's recorded contexts. Operators must use `--force` to override.
- Collection checkpoint identity validation now requires `operation_identity` in schema 2.0 checkpoints that have completed phases. Clear the checkpoint file or re-run from scratch if upgrading from an older checkpoint format.
- Collection standalone Argo CD resume now validates checkpoint operation identity against live hub `kube-system` namespace UIDs before resuming Applications, and accepts explicitly swapped two-hub contexts only when both context names and cluster UIDs match the checkpoint.
- Collection mutation tasks now default missing `acm_switchover_execution.mode` to `dry_run`. Operators must explicitly set `mode: execute` for live runs.
- Generated service-account kubeconfigs now default to 24-hour tokens across the Python CLI setup wrapper, Bash kubeconfig helpers, and collection RBAC bootstrap. Operators can still request longer-lived tokens explicitly with `--token-duration` or `acm_switchover_rbac_bootstrap.token_duration`.
- Container bootstrap images are now digest-pinned, the bundled OpenShift client default is updated to `stable-4.21`, and downloaded `jq`, `oc`, and `kubectl` artifacts are verified with SHA-256 checksums before installation.
- Helm RBAC chart rendering now rejects `rbac.customValidatorRules` entries with verbs outside `get`, `list`, and `watch`, preserving the validator ClusterRole's read-only contract.
- Local `./run_tests.sh` now runs the non-live `tests/release/` helper suite explicitly after the root test lane, and CI runs the same suite in a dedicated `Release Framework Tests` job instead of implying release readiness via a metadata-only job label.
- Realigned `CONTRIBUTING.md`, `docs/development/testing.md`, `docs/development/architecture.md`, and
  `docs/development/lab-role-controller-spec.md` with current source, CI, and `AGENTS.md` policy, and locked
  the corrected contracts with new `tests/test_documentation_guardrails.py` guardrail tests (#246).
- Consolidated the MultiClusterObservability teardown into one shared phase machine
  (`Decommission.teardown_observability` / `_teardown_resource`); `Finalization` delegates to it instead of
  carrying a second copy, and the collection's `delete_observability.yml` routes through the same guarded
  delete with checkpoint-backed teardown records.
- Python's standalone `--decommission` and integrated `--old-hub-action secondary` dry-run/preview reads for
  MultiClusterObservability are now strict: an unreadable API now fails the preview instead of predicting
  "nothing to delete". Integrated `--old-hub-action decommission --dry-run` does not reach this preview at
  all — see the `Known Constraints` note in `docs/development/architecture.md`.
- A completed MultiClusterObservability teardown record now re-proves the resource's absence live on every
  resume instead of trusting the stored `completed` phase; the immutable completion evidence itself is never
  rewritten.
- The collection's finalization adapter for `old_hub_action: secondary`
  (`roles/finalization/tasks/disable_old_hub_observability.yml`) now requires
  `acm_switchover_execution.checkpoint.enabled` in execute mode and refuses `mode: validate`; both refusals
  fire before any read or delete.
- The standalone `playbooks/decommission.yml` playbook now declares
  `acm_switchover_standalone_decommission: true` and refuses a truthy
  `acm_switchover_decommission.acknowledge_observability_not_migrated` in `pre_tasks`, before any read —
  parity with the Python CLI rejecting `--acknowledge-observability-not-migrated` alongside `--decommission`.
  A standalone decommission run never evaluates the destination-observability gate.
- `--old-hub-action secondary`'s MultiClusterObservability teardown is gated on destination-observability
  proof with no acknowledgement override available on that path.
- **MultiClusterHub teardown now runs on the shared UID-guarded phase machine on both form
  factors (#290).** Teardown resolves its target strictly (zero is a clean skip, exactly one is
  torn down, more than one is refused), writes the durable target UID and the captured operator
  identity before the UID-preconditioned delete, drains remaining ACM Pods by owner chain within
  a bounded budget, and fails closed on timeout, on an unverifiable read, or on a recorded
  identity that no longer holds. Completion evidence is written only from the final live pass,
  and a completed record is re-proved live on resume instead of being trusted. Pod-name prefix
  heuristics are no longer authoritative anywhere on this path, and dry run / check mode read
  only. **Upgrade note (RBAC):** re-apply the shipped RBAC (manifests, Helm chart, ACM policy, or
  the collection bootstrap role) before running decommission with this version — previous
  manifests do not grant the new `open-cluster-management` reads, and the RBAC validators now
  fail closed without them.
- **The hub RBAC Roles no longer grant Secret or ConfigMap access in
  `open-cluster-management-backup`, and the observability Secret read is narrowed to
  `thanos-object-storage` (#694).** The operator and validator Roles granted `get` on every
  Secret in the backup namespace, which holds the Velero/OADP cloud credentials, and ConfigMap
  access there "for state management"; no code path in either form factor or the scripts reads
  either (switchover state is a local file). Both rules are gone from the static manifests and
  the collection's bundled copy, the Helm chart, the ACM policy and both RBAC matrices
  (`lib/rbac_validator.py`, `acm_rbac_validate`). The `secrets` rule in
  `open-cluster-management-observability` now carries `resourceNames: [thanos-object-storage]`,
  the one Secret preflight reads there. Because Kubernetes denies an unnamed access review
  against a named rule, the RBAC preflight, `check_rbac.py`, the collection's `run_ssar.yml` and
  `rbac_bootstrap` validation, and the release RBAC certification now name that Secret in the
  review. The Helm chart README, `values.yaml` and the RBAC documents now state that
  `rbac.customOperatorRules` and `rbac.customValidatorRules` are not checked for resources and
  must not add `secrets` or `*`. **Upgrade note (RBAC):** upgrade every installed profile, then
  check the Roles; [Upgrading RBAC installed before #694](docs/deployment/rbac-deployment.md#upgrading-rbac-installed-before-694)
  gives the commands. `kubectl apply -f deploy/rbac/role.yaml` and `helm upgrade` cover both
  profiles. `scripts/setup-rbac.sh`, `acm_switchover.py --setup` and the collection's
  `rbac_bootstrap` update only the profile they are run for, and `--setup` and `rbac_bootstrap`
  default to `operator`: re-run them with `both` (or once per profile) where both are installed.
  The ACM policy uses `musthave`, which does not remove rules, and a policy from before #694 puts
  the old rules back wherever it enforces, until its new templates reach that hub. On a hub the
  policy governs, apply the new `deploy/acm-policies/policy-rbac.yaml` on the governing hub first
  (keeping its `remediationAction` and placement), confirm on each target hub that the replicated
  ConfigurationPolicies carry the new templates, then replace the Roles there, and check them
  again after the policy has evaluated. Deleting Roles for the policy to re-create replaces that
  step only where the new templates have arrived and the ConfigurationPolicy owning their namespace
  enforces; where it runs as shipped (`remediationAction: inform`), nothing re-creates them. The
  hub backup includes root policies, and a restored older Policy that enforces can put the old
  rules back, so after a switchover or restore repeat the whole procedure, Role replacement and
  both checks included, for every hub the now-active hub's policy targets. Verify the Roles under
  the names and namespaces actually installed; a Helm release can change both. Upgrade the tool
  together with the RBAC: an older tool reviews the observability Secret read without its name and
  reports the narrowed grant as missing. The opt-in import Secret read extension (#628) is
  unchanged and still grants `get` on Secrets in every namespace, the backup namespace included.

- **The managed-cluster RBAC Role now grants `get` on the `open-cluster-management-agent`
  Namespace (upgrade action).** Preflight reads that Namespace before checking the spoke
  permissions; a Role without the read now fails managed-cluster RBAC preflight as
  `agent_namespace_forbidden` (Collection) and in `check_rbac.py --managed-cluster`,
  instead of stopping with a runtime error. The Collection's denial for that read now carries
  one of three fixed reasons: `agent_namespace_forbidden` (403), `agent_namespace_missing`
  (the read returned no Namespace; previously a free-text reason) and
  `agent_namespace_api_unavailable` (the cluster does not serve the Namespace kind).
  Re-apply `deploy/acm-policies/policy-managed-cluster-rbac.yaml` on the hub that governs the
  managed clusters only where the policy there is the shipped file, unchanged: re-applying
  resets a changed mode, a disabled policy or a changed placement. Otherwise add the rule,
  without `resourceNames`, through the configuration you maintain or by hand on each managed
  cluster. `docs/deployment/rbac-requirements.md` gives the check.
  `check_rbac.py --managed-cluster` with both `--primary-context` and `--secondary-context` now
  exits 1 with an error; it used to check the two hubs, skip the managed cluster and could exit
  0. Hub RBAC (`deploy/rbac/`, the Helm chart) is unchanged. Refs
  [#433](https://github.com/tomazb/rh-acm-switchover/issues/433).
- **The operator documents now state which Restores the tool deletes or replaces (#594).** Both
  form factors already did this; no behavior changes. After the journaled Restore cleanup,
  finalization refuses any object at the journaled name and classifies the other Restores it
  listed, whoever created them: if any is not named `restore-acm-passive-sync`, `restore-acm-full`
  or `restore-acm-activate` and lacks `spec.syncRestoreWithNewBackups: true`, it stops before that
  cleanup sends any DELETE; otherwise it deletes each listed name by name, so a Restore created at
  a listed name after the list is deleted unclassified (#611). `old_hub_action: secondary` deletes
  and recreates the old hub's `restore-acm-passive-sync` by name; the documents now tell operators
  to check that Restore after every such run, whatever the result.
  Full restore, restore-only and passive one-shot activation delete the
  destination's newest sync-enabled Restore, if any, under any name, reserved names included, and
  do not recreate it if the create fails. See `docs/operations/usage.md` (Restores the tool deletes or
  replaces), the collection `README.md` and `docs/coexistence.md`.

### Fixed

- **Pin floating `@master` and `@main` GitHub Actions references to verified 40-character commit SHAs (#510, CI).**
  Replaced `aquasecurity/trivy-action@master` across `.github/workflows/container-build.yml`,
  `.github/workflows/ci-cd.yml`, and `.github/workflows/security.yml` with commit
  `ed142fd0673e97e23eac54620cfb913e5ce36c25` (`v0.36.0`), and replaced
  `trufflesecurity/trufflehog@main` in `.github/workflows/security.yml` with commit
  `3dc82c45120c916f3c5bbc5d56f4a75bbb70cb47` (`v3.101.0`), with CI guardrail tests in
  `tests/test_ci_guardrails.py` preventing floating branch refs or unpinned Trivy/TruffleHog
  actions from returning. Container build job / SARIF upload isolation remains tracked under #510
  for 2.1. Refs [#510](https://github.com/tomazb/rh-acm-switchover/issues/510),
  [#419](https://github.com/tomazb/rh-acm-switchover/issues/419),
  [#733](https://github.com/tomazb/rh-acm-switchover/issues/733).

- **Release runner preflight runtime-parity normalization now reads real Python and Collection preflight reports (#734).** `normalize_preflight` in `tests/release/scenarios/runtime_parity.py` previously read non-existent top-level keys (`critical_failure_count`, `warning_failure_count`, `check_ids`, `failed_check_ids`), raising `KeyError` after a mutating scenario completed and dropping closing evidence (`environment-fingerprint-final.json` and `final-baseline.json`) whenever `preflight` ran alongside a mutating scenario. It now validates the real report header and `results` entries (rejecting missing/malformed `results`, duplicate shared result IDs, and `"pass"` headers contradicted by raw critical failures or `summary.critical_failures > 0` with `ValueError`), derives shared check IDs, skipped IDs, per-severity failed IDs, and failure counts from `results` over the shared IDs in `tests/fixtures/preflight_result_ids.json`, preserves `preflight-managed-clusters-backup-completed` on ordinary passes while suppressing its passing counterpart only when `preflight-managed-clusters-after-latest-backup` fails, and normalizes the documented severity difference on `preflight-tooling-cluster-cli`. Refs [#734](https://github.com/tomazb/rh-acm-switchover/issues/734).

- **Breaking (Collection): Refuse templated hub settings and `checkpoint.enabled` supplied via extra vars (`-e`) and document remaining #515 gaps as unsupported in 2.0 (#515).** Because Ansible re-evaluates extra vars on every task read, a template in `acm_switchover_hubs` or `acm_switchover_execution.checkpoint.enabled` whose result changes during a run could pass an entry or failure-rescue proof and redirect a later write or skip a rescue comparison. Strictly after the `K8S_AUTH_*` (#669) and inherited `ignore_errors`/`ignore_unreachable` (#742) checks, every Kubernetes-reaching playbook and role entry (all except local-only `discovery`), `admit_internal_inputs`, `checkpoint_phase`, `acm_decommission_confirm`, `acm_uid_guarded_delete`, and the report-writing `always`/`rescue` sections now refuse with `ACM515_TEMPLATED_EXTRA_VARS` when raw parsed `-e` / `extra_vars` (any `-e` form: `key=value`, JSON, `@file.yml`, `@file.json`) contain a Jinja template (`{{`, `{%`, `{#`, or a `#jinja2:` header) in `acm_switchover_hubs` (the whole value or any nested key/value) or in `acm_switchover_execution`, `acm_switchover_execution.checkpoint`, or `acm_switchover_execution.checkpoint.enabled`. The check runs in all modes (`execute`, `dry_run`, `validate`, and `--check`) before any Kubernetes request, checkpoint mutation, or report write, propagates cleanly as a policy refusal without writing failure checkpoints or reports, never evaluates Jinja, and never prints template bodies or supplied scalar values (reporting only bounded, printable offending key paths — plain key names matching `[A-Za-z0-9_-]{1,64}`, capped at 20 paths / 128 characters, with templated or non-printable keys masked/counted; keep sensitive material out of key names). Static literal `-e` values and unrelated templated fields inside a complete `acm_switchover_execution` dictionary (such as `acm_switchover_execution.mode` with a literal boolean `checkpoint.enabled`, #718; `#630`'s complete-dictionary rule still applies whenever `acm_switchover_execution` is supplied, and omitting the entire dictionary keeps role defaults) remain accepted. Remaining #515 gaps — `--start-at-task`, undocumented `tasks_from` entries, and inventory/play/vars templates whose value changes during a run (including task-dependent `environment` templates) — are documented as unsupported in 2.0 with enforcement deferred to 2.1. Also clarified `docs/operations/usage.md` under "No `K8S_AUTH_*` connection overrides" so it matches `variable-reference.md` (`checkpoint_phase` checks the module interpreter's environment before each live identity read, not on every call). The Python CLI is unaffected. Refs [#515](https://github.com/tomazb/rh-acm-switchover/issues/515).

- **The collection's preflight barrier no longer accepts a checkpoint it cannot match to the hubs.**
  Every refusal below comes before the Argo CD re-pause recovery and any hub write, and leaves the
  checkpoint as it was. For a switchover, `acm_switchover_execution.checkpoint.reset: true` is the way to start over;
  it discards a recorded migration journal.
  - `checkpoint.reset_from` no longer moves a checkpoint to other cluster UIDs, whichever phase it
    names. It kept the recorded obligations, so the run could resume Argo CD work or delete
    `import-controller-config` on a hub that never owed them. Only `checkpoint.reset: true` binds
    other clusters. A rewind on the recorded clusters works as before.
  - A checkpoint whose `schema_version` is not `"2.0"` is refused. **`reset_from` is no longer a way
    to continue a schema `1.0` checkpoint.** An executing `playbooks/decommission.yml` refuses such a
    checkpoint as well, before any teardown; it used to accept one that names another hub. It has no
    reset option: remove, rename or repoint the checkpoint file. No teardown record is written to
    such a checkpoint.
  - The checkpoint now records the version of the collection, read from its `MANIFEST.json` or
    `galaxy.yml`; it was always empty before. **A checkpoint recorded by another version is refused**:
    finish the switchover with the version the message names, or start over. A checkpoint with an
    empty version, from an earlier build, continues and gets the running version at the next
    executing preflight barrier; its hubs and migration journal stay. A standalone decommission
    follows the same version rule. `acm_switchover_collection_version` is no longer read.
  - `checkpoint.reset: true` is refused in `dry_run` mode and check mode, as Python refuses
    `--reset-state` with `--dry-run`. Plain `validate` still accepts it.

  With `ANSIBLE_INJECT_FACT_VARS=False`, a `reset_from` is again applied once per run and not at
  every phase. A `checkpoint_phase` `identity_barrier` that is not a boolean is refused; it used to
  run as an ordinary phase entry that reads no hub. A `status: enter` that writes the checkpoint now
  reports `changed`. See `ansible_collections/tomazb/acm_switchover/docs/artifact-schema.md`
  (Checkpoint Resume And Reset). Refs [#646](https://github.com/tomazb/rh-acm-switchover/issues/646).

- **Python `--restore-only` finalization no longer marks backup continuity steps completed when no `BackupSchedule` exists (#756).** Previously, when `--restore-only` ran without a `BackupSchedule` on the destination hub and none saved in state, `Finalization` marked `enable_backup_schedule`, `verify_backup_schedule_enabled`, `fix_backup_collision`, `verify_new_backups`, and `verify_backup_integrity` completed without recording `post_switchover_backup_name`, causing every subsequent retry or completed rerun to fail permanently with `missing_recorded_backup` even after an operator created a `BackupSchedule` and healthy Backups completed. `BackupScheduleManager.ensure_enabled()` now returns `False` when no `BackupSchedule` exists and none was saved (raising `SwitchoverError` on an unnamed schedule), and `Finalization` leaves all five backup-continuity steps unmarked when skipped while preserving `backup_schedule_enabled_at` as the watch boundary on a fresh no-schedule restore-only run (matching the Ansible Collection's completed-rerun contract, which does not store per-step verification markers or `post_switchover_backup_name`). Incomplete-run retries now prove continuity and record `post_switchover_backup_name` once a `BackupSchedule` and qualifying post-boundary Backup exist, while completed no-schedule reruns refuse read-only until a live enabled `BackupSchedule` and qualifying Backup exist on the secondary hub and then return a read-only no-op. When continuity is required (normal switchover or retry), a missing schedule at enablement fails closed without writing a watch boundary or follow-up markers even if a schedule appears mid-run. Refs [#756](https://github.com/tomazb/rh-acm-switchover/issues/756), [#419](https://github.com/tomazb/rh-acm-switchover/issues/419).

- **Backup continuity no longer accepts an old Backup that Velero synced after the enable (Python
  + Collection + postflight).** With shared object storage, Velero's BackupStorageLocation sync
  recreates Backups taken elsewhere with a new `metadata.creationTimestamp` but copies their
  stored `status`, so a Backup the old hub finished before finalization enabled the new hub's
  BackupSchedule could prove continuity. Both proof owners now also require
  `status.startTimestamp` at or after the enable boundary: candidate selection skips a Backup that
  started earlier (it is history, not a refusal), a recorded or terminal Backup that started
  earlier refuses with `backup_predates_enable`, and a `Completed` Backup without a valid start
  time refuses with the new reason `invalid_backup_start`. A Backup still `New`, `Queued` or
  `ReadyToStart` has no start time yet and may still be followed. The start check adds no
  comparison with the workstation clock beyond the existing creation check (#640). Python now
  applies its age limit (`backup_too_old`) whatever the finish time is relative to the enable;
  the Collection still has no age limit (#375). `scripts/postflight-check.sh` picks the latest
  Backup by `status.startTimestamp` (creation time while it has not started) and measures its age
  from that time, so a freshly synced old Backup is reported as too old instead of fresh. The
  shared compatibility vectors gain the synced-Backup and start-time cases. The producing-hub label
  `cluster.open-cluster-management.io/backup-cluster` is not checked. Refs
  [#682](https://github.com/tomazb/rh-acm-switchover/issues/682).

- **Collection report and summary writers no longer overwrite the checkpoint (Collection).** A
  report or summary path that named the checkpoint file, through the same path, a symlink or a
  hard link, was opened with `O_TRUNC` and chmodded to the artifact mode, so the report replaced
  the checkpoint, even on a refused dry run: the migration journal and the decommission teardown
  records with their expected UIDs were lost, and the file mode changed from 0600 to 0644.
  `acm_report_artifact` and `acm_preflight_report` now take the run's `checkpoint` settings, which
  new action plugins resolve on the controller against the working directory `checkpoint_phase`
  uses (any string path, whitespace included, is protected where `checkpoint_phase` resolves
  it; a missing, null or empty path protects the default `.state/checkpoint.json`, so a run
  without a checkpoint path still writes its reports), and refuse a
  destination that resolves to the checkpoint or to `<checkpoint>.lock` or
  `<realpath>.run.lock` (same realpath, or same device and inode) before reading, opening or
  chmodding it, in check mode too; the opened file is compared with the checkpoint again before it
  is truncated. Every caller passes the checkpoint: the switchover and restore-only reports, the
  preflight report, and the decommission, discovery, RBAC bootstrap and `argocd_manage_test.yml`
  summaries. The refusal fails the run without hiding an earlier failure: the switchover,
  restore-only and decommission `always` writes name the run's own failure in the same message,
  and a refused preflight report is followed by a failure that names the failed preflight
  findings. The Python CLI has refused this
  case since #530. See `docs/artifact-schema.md` (Report and summary paths never alias the
  checkpoint). Refs [#683](https://github.com/tomazb/rh-acm-switchover/issues/683).

- **Activation clears a stale `disable-auto-import` on the destination hub before
  `immediate-import` (Python + Collection).** The hub being demoted keeps
  `import.open-cluster-management.io/disable-auto-import` on its non-local ManagedClusters. When
  that hub is the destination of the next switchover, the import controller skips a ManagedCluster
  that still carries it, and `immediate-import` does not override it. Until now the annotation
  left the destination only as a side effect of the activation Restore, and the tool's own removal
  ran in post-activation after the wait for connected clusters, so a run whose restored backup
  carried the annotation, or whose Velero patch was rejected, stalled at that wait. Activation now
  has a step after the Restore wait and before the immediate-import step (Python
  `clear_destination_disable_auto_import`, collection `clear_destination_auto_import.yml`) on
  every activation path: passive (patch or restore), full restore and restore-only. It reads the
  destination's ManagedClusters strictly, removes the annotation from each non-local cluster that
  carries it (a hub without it gets no write), reads them back, and fails before `immediate-import`
  naming the clusters when a removal fails (an API error or a lost connection), when the read-back
  request fails, or when the read-back still finds the annotation; a retry runs the step again. It does
  not depend on the ACM version or the auto-import strategy. The hub being demoted keeps the
  annotation, primary preparation is unchanged, and the post-activation cleanup stays as the later
  check. Previews write nothing: a CLI dry run reports the clusters it would clear, collection check
  mode reports them, and the collection's `dry_run` and `validate` skip the step. No new
  permission: the destination's `managedclusters` `patch` was already required for
  `immediate-import`. Refs [#600](https://github.com/tomazb/rh-acm-switchover/issues/600).

- `scripts/postflight-check.sh` fails and prints the CLI error when an old-hub comparison
  read or the new hub's disable-auto-import annotation read fails. An unpaused old-hub
  BackupSchedule also fails verification. The script checks ManagedCluster conditions
  for clusters waiting to join, attributes Restore cleanup to finalization, and checks
  the latest Backup's age even when its phase is missing (#632).

- `scripts/postflight-check.sh` no longer passes a BackupSchedule whose phase is unhealthy or
  cannot be read. For a schedule that is not paused, only phase `Enabled` passes. `FailedValidation`, `Failed`,
  `Unknown`, `Paused`, any phase the script does not know, and a failed read of the phase now fail
  the check and make the script exit non-zero; failures name the phase and the controller's last
  message. `New` and an empty phase, which occur briefly after creation, are reported as a warning
  that the schedule is not verified. Paused schedules and `BackupCollision` are handled as before
  (#596).

- The full-validation E2E suite now fails the phase or soak cycle when a required command
  fails or times out. It passes both hub contexts and the passive method to shell preflight,
  checks Argo CD through Python validation, and displays the checkpoint for each switchover.
  See the [full-validation command checks](tests/e2e/README.md#full-validation-command-checks).
- The collection release sanity gate now runs with the installed `kubernetes.core` dependency in a private
  directory and leaves its test output outside the checkout. See [#426](https://github.com/tomazb/rh-acm-switchover/issues/426).

- **A recorded migration journal is proven before each phase's first write (Python + Collection).**
  Activation, post-activation and finalization now load the recorded journal strictly and require
  the destination's live ACM minor to equal the minor it was frozen on (and, at activation only,
  the requested activation method to equal the journaled one) before any cluster write and any
  journal write of the phase. The run's own state file or checkpoint records the phase entry
  first, and a pending Argo CD re-pause runs first. Activation checks right after the #418 entry
  gate, before the `import-controller-config` ConfigMap and the Restore mutation; post-activation
  right after its journal load, before any ManagedCluster read or evidence write; finalization
  before its Restore-cleanup step decision, after the invalid-journal refusal and, on a retry with
  Backup enable history, after the read-only Backup continuity proof. Previews: activation checks
  in a CLI dry run and in the collection's `dry_run` and check mode; post-activation in a CLI dry
  run and in the collection's check mode, while its `dry_run` reads nothing; a direct call of
  either collection role checks in `validate` too, but the shipped playbooks end `validate` after
  preflight. Finalization previews make no lane check: the Restore-cleanup preview reads no
  MultiClusterHub for it, while other preview steps still read the hub. A preview that the check
  refuses writes neither the state file nor the checkpoint. Before, a resumed activation with
  auto-import strategy management wrote the `import-controller-config` ConfigMap and only then
  refused an incompatible journal, a post-activation retry did not check the lane, and
  finalization checked it only for the `revalidate` and `delete` cleanup steps, so an operator
  `repair` and an already-terminal cleanup went on; a `recovery_required` journal without a repair
  request now refuses with `controller_lane_changed` before `cleanup_recovery_required`. Under a
  recorded journal the collection's restore-only playbook no longer runs its ordinary Argo CD
  pause or writes that pause's checkpoint record; the re-pause marker of a failure rescue still
  re-pauses, and without a journal the pause runs as before. With no re-pause marker pending, a
  retry that turns `argocd.manage` on after the journal exists, or that follows a manual resume of
  the Applications, therefore pauses none of them; the CLI's retry does not pause them either. The
  collection's invalid-journal refusals now carry the validator's code and message, as the CLI's
  do. The later checks stay; refusal codes are unchanged, and a run without a journal is
  unaffected. See `docs/operations/usage.md` (Migration Evidence). Refs
  [#422](https://github.com/tomazb/rh-acm-switchover/issues/422).

- **Finalization deletes and replaces only the Restore it read (#611).** The cleanup before
  BackupSchedule enablement and the old hub's `restore-acm-passive-sync` replacement read first and
  then wrote by name, so a Restore that another client put at the name in between was deleted
  without being judged, or was adopted or changed on create. Both form factors now send each DELETE
  with the UID and resourceVersion of the object they read. A Restore that only changed is read
  again, judged by the same rule and retried, at most 4 attempts. A replacement is kept, also while
  finalization waits for the deleted Restore to go; finalization stops with
  `was replaced after it was read`, and a rerun starts from a fresh read. The old hub's Restore is
  read immediately before the decision, so the collection no longer decides from a read taken
  earlier in the pass (#608). It is created with one request: a Restore already at the name is a
  failure and stays unchanged. The step succeeds only when one read-back shows the created UID and
  every requested spec field. A DELETE or create without a definite answer, and a failed read, are
  failures. A reply that names another Restore or namespace, carries another kind or apiVersion (the
  object, a list row or the list itself), has no usable name, UID or resourceVersion, lists one name
  twice, or lists the deleted UID under another name counts as a failed read, not as absence. A refusal that a caller ignores no longer lets the
  collection's two steps go on to a write. A failed read while waiting for the deletion is no longer
  retried within the wait. In the collection's `--check` mode these steps send no write request. See
  "Deletes bound to the Restore that was read" in `docs/operations/usage.md`. Refs
  [#611](https://github.com/tomazb/rh-acm-switchover/issues/611),
  [#608](https://github.com/tomazb/rh-acm-switchover/issues/608).
- **The HTTP client no longer repeats a write (#611).** The Kubernetes client's transport sent a
  DELETE or PUT up to four times when its reply was lost, or when the API server answered 429 or 503
  with `Retry-After`. A repeated DELETE could then report `not found` for an object that the first
  one had deleted, or delete although the first answer was unknown. For the Python CLI's requests to
  the two hubs, and in the collection's `acm_restore_guarded_mutation` module, only GET and HEAD are
  now repeated there. The client for the klusterlet repair on a managed cluster is unchanged.
  What you may notice: a Restore DELETE that is answered 429 or 503 stops finalization as
  `was not confirmed` instead of being repeated; rerun finalization. The Python CLI's own five
  attempts, for the calls that have them, are unchanged. A write that fails in TLS is not repeated by
  the transport either; reads keep all the retries they had. Refs
  [#611](https://github.com/tomazb/rh-acm-switchover/issues/611).
- **A hub address that answers with a redirect is refused (#611).** A Kubernetes API server does not
  redirect resource requests. Until now a redirect was followed, so a write could be sent twice, and
  the answer for another object, or its `not found`, could stand for the requested one. A 3xx reply
  is now an error for reads and writes: for the Python CLI's requests to the two hubs, and for the
  collection's own modules that read, create or delete there. If the `server` of a kubeconfig points
  to something that redirects, set it to the API server's own address. Not covered: the client for
  the klusterlet repair on a managed cluster, collection tasks that call `kubernetes.core` modules
  directly, and the first API discovery of the collection modules that get their client from
  `kubernetes.core`. Refs [#611](https://github.com/tomazb/rh-acm-switchover/issues/611).

- **A resumed Python activation clears a `disable-auto-import` that came back on the destination
  hub (#623).** Once the step `clear_destination_disable_auto_import` was recorded complete, a
  resume skipped it. If the annotation returned before the resume, for example because GitOps
  re-applied old state, activation went on to `immediate-import`, which the import controller
  ignores on such a cluster, and the run stalled at the wait for connected clusters. Every
  activation attempt now runs the clear again, as the collection already did, and fails before
  `immediate-import` when a removal does not hold. A hub without the annotation costs one read and
  no write. A CLI dry run over such a state now also reads the destination's ManagedClusters and
  reports the clusters it would clear; it still writes nothing. Refs
  [#623](https://github.com/tomazb/rh-acm-switchover/issues/623).

- **Container image documentation matches what the release publishes (#545):**
  `docs/getting-started/container.md`, `docs/getting-started/install.md` and `docs/operations/quickref.md` now
  carry one identical "Published image" statement: both registries (`quay.io/tomazborstnar/acm-switchover` and
  `ghcr.io/tomazb/acm-switchover`), the release tags (`X.Y.Z`, `X.Y`, `X`), and a `cosign verify` command that names
  the release workflow as the signer. `container.md` no longer says the image is unpublished. Examples use the
  fully qualified image with the `2` tag instead of `latest` or a bare local name, and local builds are named
  `localhost/acm-switchover:<tag>`. The placeholder `v1.0.0` tags, `cosign download sbom` and the invented version
  history are removed. The Helm chart README is corrected. `docs/development/ci.md` lists the tags a version-tag
  push publishes and no longer shows a tag command under "Test Full Pipeline": only the release coordinator
  pushes a version tag. A documentation guardrail checks the code blocks and inline code of these documents: a
  reference to the project's image must be a published image at a release tag or digest (`ci.md` may also show
  `latest`, `sha-<commit>` and the names without a tag), and code that names `cosign` must be the statement's
  verify command. A second check fails when `.github/workflows/container-build.yml` changes the cosign installer's
  `uses:` reference or gives its `cosign-release` input a value, changes the `run` script of the signing step or
  the `if` of either step, sets a `COSIGN_*` variable other than `COSIGN_EXPERIMENTAL` in the workflow, job or
  signing-step `env`, or drops the job's `id-token: write`.
- Twelve command examples in `README.md`, `docs/getting-started/install.md`,
  `docs/operations/quickref.md` and `docs/operations/usage.md` were missing
  `--method` or `--old-hub-action` and were rejected by the argument parser.
  A documentation guardrail now runs every CLI example in `README.md`,
  `docs/getting-started/` and `docs/operations/` through the parser (#543).
  It reads the Markdown with `markdown-it-py`, now a development requirement.
- Velero 1.18 (OADP 1.6) Backup phases `Queued` and `ReadyToStart` no longer stop a healthy
  switchover. Finalization in both form factors follows a Backup through them to `Completed`.
  Python, Collection and Bash preflight wait for them, as for `InProgress`, up to the existing
  bound, so a Backup stuck in one of them fails preflight after the wait rather than at once.
  The e2e soak stability wait treats them as running, and Bash postflight warns instead of
  failing. One in-flight set (`New`, `Queued`, `ReadyToStart`, `InProgress`,
  `WaitingForPluginOperations`, `Finalizing`) is mirrored in `lib/constants.py`, the
  Collection's `plugins/module_utils/constants.py` and `scripts/constants.sh`, and held to
  `tests/fixtures/velero_backup_phases.json`, which records the reviewed upstream
  `backup_types.go` (Velero v1.18.4). A clean `Completed` remains the only accepted outcome:
  finalization still refuses a selected or recorded Backup in a phase that is neither in this
  set nor `Completed` with `backup_not_completed`, and one with no status with
  `invalid_backup_status`. Python selection skips a Backup in any other phase, including a
  status without a phase, so finalization can instead end at the verification timeout; it
  refuses an ACM-owned Backup with no status at once with `invalid_backup_status`. Collection
  preflight now keeps waiting past a Backup that has no status yet, and Bash preflight no
  longer takes a Backup named `error` for a failed query. The Collection wait messages now
  read "still in progress after waiting"; result IDs are unchanged
  ([#429](https://github.com/tomazb/rh-acm-switchover/issues/429)).
- Collection finalization no longer fails with `backup_not_completed` because the newest ACM
  Backup has no phase yet. On Velero 1.17 and earlier a Backup has no phase until Velero
  starts it, so this could happen after any schedule tick. The Collection now skips such a
  Backup when it selects one, as Python does: it uses the newest Backup that has a phase, or
  keeps waiting within the existing timeout. It still refuses when that Backup failed
  ([#572](https://github.com/tomazb/rh-acm-switchover/issues/572)).

- Standalone `argocd_resume.yml` now passes remapped swapped-hub coordinates to
  `argocd_manage` via internal `_acm_effective_hubs` instead of shadowing
  `acm_switchover_hubs`, preserving swapped hub routing when invoked with `-e`
  extra vars ([#449](https://github.com/tomazb/rh-acm-switchover/issues/449)).
  `argocd_manage` now refuses, before any Argo CD read or write, an effective hub whose
  kubeconfig and context are not those of `acm_switchover_hubs.primary` or `.secondary`. The
  check reads only the mapping the live tasks use and `acm_switchover_hubs`, so a
  caller-supplied internal mapping (`_acm_effective_hubs` or `_argocd_resume_effective_hubs`)
  is refused through every playbook, tag selection and direct role entry tested. Every
  playbook that reaches `argocd_manage` also refuses an externally supplied
  `_acm_effective_hubs` up front, under any tag selection. Residual gaps are tracked in
  [#515](https://github.com/tomazb/rh-acm-switchover/issues/515).

- Synced the 13 missing long CLI options into `completions/acm_switchover.py` (including `--report-dir`, `--acknowledge-observability-not-migrated`, `--skip-managed-cluster-expectations` with `--managed-cluster-expectation-waiver-*`, and `--repair-migration-cleanup` with `--cleanup-repair-*`), wired both `--flag value` and `--flag=value` completions through the hardened `_acm_completion_lib.sh` helpers, and added parser-parity and interactive bash runtime tests in `tests/test_completions.py` (#479).

- **Restore-only playbook pins are no longer overridden by `-e` extra vars (#448, Collection).**
  `restore_only.yml` previously used `ansible.builtin.set_fact` on `acm_switchover_operation`, which
  in `ansible-core` variable precedence cannot override `-e` / AAP `extra_vars`. Passing a partial
  or conflicting `acm_switchover_operation` mapping via `-e` therefore silently dropped
  `restore_only: true`, `method: full`, or `old_hub_action: none`.
  - **Play-scoped effective operation variable.** `restore_only.yml` defines
    `_acm_effective_operation` in play-level `vars:` (scoped strictly to the restore-only play so
    it does not persist into later plays on `localhost`), validates that
    `acm_switchover_operation` is a mapping when supplied, and asserts the enforced
    `restore_only: true`, `method: full`, and `old_hub_action: none` pins in `pre_tasks` without
    mutating `acm_switchover_operation`.
  - **Roles and checkpoint identity.** Consuming role tasks across `preflight`, `argocd_manage`,
    `common`, `activation`, and `finalization`, as well as `checkpoint_phase` identity
    construction and validation, now read `_acm_effective_operation` with fallback to
    `acm_switchover_operation`.

- **Python finalization MultiClusterHub pod health parity (#460)**: `modules/finalization.py` (`_verify_multiclusterhub_health`) now requires a non-empty pod list, verifies `Ready=True` (while preserving the exemption for `Succeeded` job pods), and fails on critical container waiting reasons (`CrashLoopBackOff`, `ImagePullBackOff`, `ErrImagePull`, `CreateContainerConfigError`) in both `container_statuses` and `containerStatuses`.
- **Python finalization non-journaled Restore deletion wait (#461)**: `modules/finalization.py` (`_cleanup_restore_resources`) now polls via strict GET until all deleted cleanup-candidate `Restore` resources confirm `OBJECT_ABSENT` before enabling `BackupSchedule`, failing closed on read errors or timeout.
- **Python SDK `to_dict()` nullable field guards (#462)**: Normalized explicit `None` fields (`status.conditions`, `status.container_statuses`/`containerStatuses`, `ConfigMap.data`) in `lib/kube_client.py` (`wait_for_pods_ready`), `modules/post_activation.py` (`_verify_observability_pods`), and `modules/activation.py` (`_maybe_set_auto_import_strategy`).

- **Preflight fails closed when multiple BackupSchedules exist (#478, Python + Collection).**
  Both `BackupScheduleValidator` in `modules/preflight/backup_validators.py` and the collection's
  `preflight` role (`roles/preflight/tasks/validate_backups/schedule_storage.yml`) now require
  `len(schedules) == 1` and report critical failures listing the discovered schedule names when more
  than one `BackupSchedule` exists in `open-cluster-management-backup`, matching primary preparation's
  ambiguity refusal contract.

- **Align `tests/e2e/` harness contracts and resilience failure injection (#475, #476):**
  - Updated `tests/e2e/phase_handlers.py` so `run_preflight()` captures `PreflightConfig`, and `run_all_phases()` persists full `HubFacts` (including `secondary_version`) and `ManagedClusterExpectation` while forwarding `old_hub_action`, expected ManagedCluster count/names/enforcement, and `secondary_version` to activation, post-activation, and finalization matching `acm_switchover.py` (and streams completed `PhaseResult`s incrementally into the caller's list).
  - Updated `tests/e2e/full_validation_helpers.py` `get_managed_cluster_count()` to parse `kubectl get managedclusters -o json` and exclude `local-cluster`, preventing a primary hub with only `local-cluster` from passing primary-hub assertions.
  - Updated `tests/e2e/e2e_analyzer.py` to load `summary.json` (with `summary_report.txt` fallback), stream `metrics/metrics.jsonl` snapshots/alerts, separate per-cycle `metrics/metrics_<cycle_id>.json` files, deduplicate alerts, support both current `ResourceSnapshot.to_dict()` and legacy flat trend schemas, reconcile zero-phase failed cycles from `summary.json`, and synthesize cycle results if `cycle_results.csv` is missing.
  - Fixed `tests/e2e/failure_injection.py` and `tests/e2e/orchestrator.py` so scenarios route to the right hub (`pause-backup` on primary; `delay-restore` and `kill-observability-pod` on secondary), `delay-restore` targets `BACKUP_NAMESPACE` (`open-cluster-management-backup`) and fails closed when Velero is already scaled to `<= 0` replicas, `pause-backup` selects an active unpaused schedule (failing closed when none are unpaused), preserves the old primary's paused schedule whenever `pause_backup_schedule` was checkpointed or `primary_prep`/`activation` succeeded, preserves completed activation phase history when a later fault fails, and fails closed on injection or cleanup failures.

- **Primary preparation reads MultiClusterHub and BackupSchedule resources live in execute mode (Collection,
  #454 and #517).** BackupSchedule pause uses the live primary-hub results for planning and the patch target.
  Preseeded preview fixtures remain available in dry-run and validate mode. A partial task entry must establish
  current discovery and a pause result before it can record primary preparation as passed. The supported pause
  operation patches `spec.paused` when needed. Refs
  [#454](https://github.com/tomazb/rh-acm-switchover/issues/454) and
  [#517](https://github.com/tomazb/rh-acm-switchover/issues/517).

- **Direct `activation`, `primary_prep` and `post_activation` role entries now prove the hub
  identity the checkpoint is bound to (Collection only).** A direct role invocation
  (`docs/variable-reference.md`) went straight to the checkpoint enter, which, like the journal
  update, keeps the identity on disk without reading the hubs. A hub context changed to another cluster was
  therefore mutated while the checkpoint stayed bound to the old hub. With the checkpoint
  enabled, each of these roles now runs the read-only identity comparison finalization uses
  first: fresh `kube-system` Namespace UIDs and the operation against the checkpoint's
  operation identity. It runs before the checkpoint enter, Argo CD re-pause recovery and any
  other hub read or write, in `execute`, `dry_run`, `validate` and native check mode, and a
  mismatch is refused with nothing written to a hub or the checkpoint. The comparison passes over
  a migration journal without a completed `preflight`, which direct entries through
  `identity_barrier` record; executing finalization, and the assessment of a completed one,
  refused that record before. `primary_prep` and the preflight barrier still refuse to run over a
  journal without their own completed marker. Reset directives are
  neutralised in every mode, previews included, so `checkpoint.reset` and
  `checkpoint.reset_from` cannot excuse a mismatch; a preview reset over a changed hub or a
  record that needs rebinding (such as a schema 1.0 checkpoint) now fails at the first phase
  role entry and says why, where it previously passed (a shipped `validate` run ends after
  preflight and reaches no phase role entry). Only the executing preflight barrier
  applies a reset. Finalization uses the same shared task file
  (`roles/common/tasks/prove_checkpoint_hub_identity.yml`) under its existing conditions. The
  shipped `switchover` and `restore_only` playbooks' failure rescue now runs the same
  comparison before any recovery write (Argo CD resume, checkpoint rewind, journal rescue), for
  the hubs the playbook's own routing sends those writers to, named as a literal list in the
  rescue task, and, when it is refused, fails there with none of them made, on either hub. `switchover.yml`'s rescue proves
  both hubs, so a restore-only operation, whose checkpoint records no primary identity, can no
  longer authorise a primary resume, and an enabled checkpoint that records no identity yet is
  refused too. The refusal keeps the original error and says that Applications paused earlier
  stay paused. Once the hubs answer again, a retry needs that pause: it can skip a completed
  `primary_prep` without pausing them again, so the refusal says to verify or restore the pause
  first, and names `playbooks/argocd_resume.yml` only for abandoning the operation. When only the
  role entry refused and the rescue's own comparison passes, the rescue still makes none of those
  writes and, with Argo CD management on, the reported failure gives the same guidance. This holds
  under any `--tags`/`--skip-tags` selection, and a static value of a public input cannot override it, because the decision is the rescue's own live read (previews keep
  their `non_live_hub_identities` test override); it also covers a hub that changes during an
  ordinary phase failure. The proof runs only when checkpointing is enabled. Reserved internal
  variables (`_acm_*`, `_argocd_*`, `_checkpoint_*` and the listed internal results, including
  `-e _argocd_discover_hub=primary` in `restore_only.yml`) supplied as extra vars are now refused
  before any recovery write (#517), and templated `acm_switchover_hubs` or
  `acm_switchover_execution.checkpoint.enabled` (including templated `acm_switchover_execution` or
  `checkpoint` mappings) supplied via `-e` are refused before any hub request, checkpoint mutation,
  or report write (#515). Inventory/play/vars templates whose value changes during a run,
  `--start-at-task` outside the `#517` cases, and undocumented user-written `tasks_from` entries
  outside those cases are unsupported in 2.0 (enforcement deferred to 2.1, #515). An unreadable hub or
  checkpoint at that point now refuses every recovery write as well. An externally supplied
  `_acm_role_entry_identity_refused` is rejected. `checkpoint.enabled` must be a real boolean at these entries (a padded or quoted
  value, which the checkpoint action and Ansible's `bool` filter read differently, is refused
  before any hub read), and a direct `primary_prep` entry refuses a restore-only operation,
  whose checkpoint binds no primary hub. The shipped playbooks repeat this read-only comparison
  at each of these role entries after their preflight barrier. No checkpoint field, persisted
  state or user-facing option is added; the checkpoint action gains an internal `proof_hubs`
  argument, used only by the rescue. Against an enabled checkpoint it refuses to run outside check
  mode, before any transition or write; with checkpointing disabled there is no record to compare with. Only the executing
  preflight identity barrier now writes the recorded identity. Before, `checkpoint.reset` or
  `checkpoint.reset_from` at a direct later role entry rebuilt it from the run's variables, which hold
  no cluster UID in a new invocation: a rewind emptied the recorded UIDs, and a journal update was
  refused as another operation's. A rewind now removes completion markers and keeps the identity.
  **Changed:** a direct `primary_prep`, `activation`, `post_activation` or `finalization` entry with
  `checkpoint.reset: true` or `reset_from`, over no checkpoint or one that records no identity, was
  accepted and is now refused before any write; run `preflight` (`tasks_from: identity_barrier`) first.
  **Changed:** every comparison above refuses an enabled checkpoint whose `schema_version` is not
  `"2.0"`. Its identity is not compared, so a changed hub used to pass, and a rewind could save the
  record as schema 2.0; run `preflight` with `checkpoint.reset: true`. A checkpoint whose
  UIDs an earlier build emptied is refused too; start again at `preflight` with `checkpoint.reset:
  true`. The identity refusals no longer advise `checkpoint.reset_from`, and over a migration journal
  they say that the reset discards it. The Python CLI
  has no direct phase entry, so nothing changes there.
  Refs
  [#681](https://github.com/tomazb/rh-acm-switchover/issues/681).

- **The checkpoint action now renders a templated execution mode (Collection).** With
  `acm_switchover_execution.mode: "{{ run_mode }}"` in extra vars, the roles ran the mode it renders
  and the checkpoint action read the template text. A run that rendered `dry_run` or `validate`
  therefore saved checkpoint transitions, `checkpoint.reset_from` included, and the standalone
  decommission playbook refused every templated mode as unknown. When the whole
  `acm_switchover_execution` was one template, the action treated an executing run as a preview: it saved
  nothing, and a standalone decommission skipped its hub identity check. The phase transitions, the Argo CD
  re-pause discharge, the teardown records and the standalone decommission now all use the rendered
  mode, so a templated preview saves nothing and a templated `execute`, a real standalone
  decommission included, behaves like a literal one. Any mode other than `execute`, `validate` or
  `dry_run` now fails the checkpoint task, which saves nothing. That covers a template that cannot be
  rendered and one that renders to `omit`, also inside a template for the whole mapping. Before, such a
  mode could save checkpoint transitions although `finalization` proves the hub identity only for
  `execute`, and the preflight identity barrier ran an omitted one as `execute`. An
  `acm_switchover_execution` that is not a mapping, empty values such as `""` and `[]` included, fails
  the task too. Reading checkpoint facts needs no mode, so the preflight report still names
  a mistyped one. The Python CLI takes its mode from its arguments, so nothing changes there. Refs
  [#718](https://github.com/tomazb/rh-acm-switchover/issues/718).

- **Direct role entries now restore checkpointed Observability detection facts (`primary_prep`,
  `activation`, `post_activation`, and `finalization`, Collection).**
  Invoking `post_activation` or `primary_prep` directly against a preflight-completed checkpoint
  previously lost `primary_has_observability` and `secondary_has_observability` (which were previously
  restored only when full-playbook `preflight` was skipped), causing Observability scale-down or
  verification to default to
  `false` and silently skip. `roles/common/tasks/guard_role_entry.yml` and
  `roles/primary_prep/tasks/main.yml` now restore those checkpoint facts independently when undefined,
  while continuing to honor explicit caller overrides and `skip_observability_checks: true`. Refs
  [#456](https://github.com/tomazb/rh-acm-switchover/issues/456).

- **Harden Ansible Collection boolean coercion, disabled checkpoint guard, and input validation (#463):**
  - Updated `checkpoint_phase` to coerce `checkpoint.enabled` and `checkpoint.reset` via `coerce_bool(...)` across all transition paths, fail closed on non-boolean values, and return without disk I/O (while preserving `status: update` refusal) when `checkpoint.enabled` evaluates false.
  - Updated `validate_operation_inputs` and `acm_input_validate` to require strict Python booleans across operation, feature, Argo CD, checkpoint, and decommission flags instead of accepting stringified `"false"` / `"true"` or invalid types.
  - Added `| bool` conversion to `acm_switchover_features.skip_rbac_validation` gates in `roles/decommission/tasks/main.yml` and `roles/preflight/tasks/post_identity.yml`.

- **Argo CD pause/resume `run_id` resolution no longer loses generated or checkpoint-rehydrated IDs when `acm_switchover_argocd` is passed via Ansible `extra_vars` (`-e`) without `run_id` (#458).** Roles and playbooks now record generated and checkpointed IDs in `_acm_effective_argocd.run_id` (and resolve internal pause/resume IDs via block `vars:` so `ansible-core 2.16` `set_fact` never coerces boolean-like string IDs such as `"yes"` or `"no"`) while continuing to honor explicit non-empty caller `acm_switchover_argocd.run_id` values.

- **Ansible preflight now validates kubeconfig reachability, token expiry, and controller tooling
  before broad resource discovery and emits `preflight-report.json` with `preflight-runtime-error`
  when discovery or another preflight block task raises an error (#466).** Before, a discovery API
  or RBAC failure jumped directly to `rescue:`, bypassing kubeconfig/token diagnostics and skipping
  report persistence.

- **Bundle container RBAC tools, fix CI smoke-test entrypoints, and align container operator docs (#468, #469, #470):**
  - Updated `container-bootstrap/Containerfile` to copy `check_rbac.py`, `show_state.py`, and `deploy/rbac/` into `/app`, make helper scripts executable, and symlink `/usr/local/bin/python3 -> /usr/bin/python3.12` so in-container `--setup` / `scripts/setup-rbac.sh` finds manifests and runs `check_rbac.py`; added a Python `PyYAML` role-filtering fallback in `scripts/setup-rbac.sh` so default `--role operator` setup works without `yq` and reaches RBAC validation.
  - Updated `.github/workflows/container-build.yml` `test-container` smoke checks to pass explicit `--entrypoint` overrides when invoking `python3.12`, `sh`, or `id`, and added smoke checks for `/app/check_rbac.py`, `/app/show_state.py`, `/app/deploy/rbac`, and default role-filtered `--setup --dry-run`.
  - Updated `docs/getting-started/container.md`, `docs/operations/quickref.md`, `docs/development/ci.md`, `docs/getting-started/install.md`, and the release-notes snippet in `.github/workflows/container-build.yml` to use allowed state paths (`/var/lib/acm-switchover`), explicit `--entrypoint` for diagnostic shell commands, kubeconfig volume mount examples, and required `--method` and `--old-hub-action` CLI flags.

- Fixed live-hub release-validation defects across `tests/release/` (#477): baseline discovery now queries `BackupSchedule`, `Restore`, and `BackupStorageLocation` in `open-cluster-management-backup`; spoke name assertions compare order-independently while rejecting duplicates/malformed entries; `BashAdapter` emits per-script CLI flags (`--method` for preflight, `--contexts` for discovery, `--new-hub-context`/`--old-hub-context` for postflight) and always constructs `KUBECONFIG`; `PythonCliAdapter` supplies `--method` and `--old-hub-action none` for `decommission`; `orchestrator.py` evaluates initial fingerprint discovery once and derives `mandatory_argocd` directly from evaluated Argo CD readiness checks; and `lab_controller/gitops.py` accepts cluster-scoped Argo CD tracking IDs with an empty namespace segment.

- **Breaking (Collection): Protected primary preparation, decommission, Argo CD recovery and preflight verdict decisions refuse reserved extra vars (#517).** Three protected workflows plus the preflight verdict stops now act only on evidence the current run produced: primary preparation's BackupSchedule pause and phase result, the embedded decommission confirmation and its teardown records, the Argo CD re-pause that a retry owes after a rescued failure, and the preflight invalid-input and critical-finding stops. Reserved internal names (the `_acm_`, `_argocd_` and `_checkpoint_` prefixes and the listed internal results in `plugins/plugin_utils/protected_inputs.py`, including `acm_switchover_preflight_summary` and `acm_switchover_validation_results`) supplied as extra vars (`-e`) are refused at each of these decisions and inside the `checkpoint_phase`, `acm_uid_guarded_delete` and `acm_decommission_confirm` actions, before any checkpoint or hub write. A partial task entry (tags, `--start-at-task`, `tasks_from`) that cannot establish its own prerequisites refuses without work or a success record — including entering `roles/argocd_manage/tasks/pause.yml` or `resume.yml` alone in `execute` mode. The re-pause marker is cleared only after each required hub's live discovery and post-pause re-read are attested in the current retry, and the Argo CD run ID recorded with the marker cannot be replaced while it is pending. `acm_switchover_argocd_mock_apps` is refused in `execute` mode, including native check mode, regardless of variable source. A direct `argocd_manage` resume takes `_argocd_discover_hub` only from the `include_role` task's `vars:`; supplied as an extra var it is refused. This closes the `-e` internal-variable rerouting and advisory-rescue gaps previously tracked alongside #515 (gaps 1, 3 in its internal form, 4, and 6 in its `-e` form); templated hub settings and `checkpoint.enabled` in `-e` are now refused in #515 (2.0), while `--start-at-task` outside these three cases, undocumented `tasks_from` entries, inventory/play/vars templates that change during a run, and the one-hub resume warning remain deferred to 2.1 in #515. Refs [#517](https://github.com/tomazb/rh-acm-switchover/issues/517).

- **Integrated and direct decommission confirmation (Collection, #457 and #517).** The controller recognizes the collection finalization role's actual inclusion of the decommission role when the operation selects `old_hub_action: decommission`. That request authorizes integrated decommission even when the supplied decommission mapping omits `confirmed` or sets it to false. The Observability-only teardown for `old_hub_action: secondary` retains its existing integrated authorization. Standalone and direct decommission require `acm_switchover_decommission.confirmed: true` outside dry-run. Existing UID, checkpoint, and destination-evidence gates still apply.

- **Collection `post_activation` null-safety and fail-fast on ManagedCluster verification failure
  (#464, #465).**
  - `plugins/modules/acm_managedcluster_status.py` (`summarize_cluster`) now handles explicit
    `null` `metadata`, `status`, and `status.conditions` instead of crashing with
    `TypeError`/`AttributeError` during initial soft-fail polling before klusterlet remediation
    can run (#464).
  - `roles/post_activation/tasks/main.yml` now publishes the failed
    `acm_switchover_post_activation_result` and aborts immediately after klusterlet
    verification/re-verification when ManagedCluster readiness still has not passed, instead of
    mutating auto-import annotations or waiting up to 10 minutes on Observability workloads
    before surfacing the failure (#465).

- **RBAC bootstrap on hubs without Observability (#631).** The Bash script, Python
  `--setup`, and the collection bootstrap omit the Observability Roles and RoleBindings and
  skip Observability permission checks when the namespace is absent. Helm offers the same
  omission through `role.createObservability=false`. The ACM policy evaluates Observability
  RBAC in a separate template so it can enforce the rest of the RBAC independently.

- **Per-hub asymmetric Observability RBAC preflight across Python CLI and Ansible Collection
  (#455).** Both form factors now evaluate Observability RBAC skip flags independently per hub
  (`secondary_skip_observability` in Python `lib/rbac_validator.py:validate_rbac_permissions`
  and `modules/preflight_coordinator.py`, and `_rbac_skip_observability_primary` /
  `_rbac_skip_observability_secondary` in Collection
  `roles/preflight/tasks/validate_rbac.yml` and `validate_rbac_hub.yml`) instead of sharing one
  OR-ed flag across both hubs. Previously, hubs where only one side ran Observability failed
  preflight with missing namespace or denied Observability SelfSubjectAccessReview errors on
  the hub without Observability.

- **Security scan workflow produces `bandit-summary.txt` on findings and avoids TruffleHog `base == head` failures on `main`/schedule (#471, CI).** Captured the Bandit JSON exit code in `.github/workflows/security.yml` so `bandit-summary.txt` is always generated while still surfacing failures, and removed the hardcoded `base`/`head` TruffleHog inputs so scheduled, `workflow_dispatch`, and push runs use event-aware git range resolution.

- **Bash preflight and postflight validation scripts fail closed on API/read errors (#472)**: `scripts/preflight-check.sh` Check 11 now captures `oc` stderr/exit status under `set -euo pipefail`, permits only explicit Hive CRD-absent responses, and fails on API/RBAC errors or invalid JSON; `scripts/postflight-check.sh` Check 1 now distinguishes active, missing, paused, and errored/malformed `BackupSchedule` states instead of reporting a false PASS when restores are absent.
- **Merged kubeconfig generator preserves colons in OpenShift context names (#473)**: `scripts/generate-merged-kubeconfig.sh` now splits `<context>:<role>` with `${entry%:*}` so contexts like `default/api-cluster:6443/kube:admin` are not truncated, and explicitly rejects empty contexts before `:role`.

- **Python report writer protects active checkpoint files from overwrite across all modes (#453)**: Extending dry-run collision protection (`#407`), CLI validation (`InputValidator.validate_all_cli_args` and default `--state-file` resolution in `acm_switchover.py`) and `write_python_report` now reject and block same-path, symlink, hardlink, and ancestor-directory collisions between `--state-file` and `--report-dir` in execute, `--validate-only`, `--restore-only`, `--decommission`, and `--dry-run` modes.

- **Python preflight token-expiration check now supports newer `kubernetes` `BearerToken`
  auth layout (#459).** `KubeconfigValidator._check_token_expiration` previously read only
  `current_config.api_key.get("authorization", "")`, which returned empty on newer `kubernetes`
  releases (observed by `36.0.3` and `37.0.3`) where kubeconfig bearer tokens are stored under
  `"BearerToken"` rather than `"authorization"`. It now extracts bearer tokens via
  `auth_settings().get("BearerToken")` with fallback to `api_key` (`"BearerToken"`, then
  `"authorization"`) and `api_key_prefix`, verified against both legacy and current `kubernetes`
  client releases.

- Live pytest switchover tests honor the selected method and old-hub action. Decommission requires one matching, fresh matrix case. E2E dry-run skips live cleanup even when hub contexts are configured. Fresh tests preserve evidence under the requested artifact root and refuse checkpoint resume before connecting to a hub (#532, #538).

- Fixed E2E Phase 0 baseline cleanup in `tests/e2e/test_e2e_full_validation.py` and
  `tests/e2e/full_validation_helpers.py` to distinguish API failures from missing `BackupSchedule`
  objects and empty status (`Unknown`), enforce bounded 120s polling deadlines, require
  `BackupSchedule` `Enabled` on primary before secondary cleanup, validate Restore inventory JSON
  shapes before deleting failed `Restore` objects individually by name instead of `--all`, and fail
  explicitly on delete errors ([#452](https://github.com/tomazb/rh-acm-switchover/issues/452)).

- Fixed `container-bootstrap/Containerfile` to set `ACM_SWITCHOVER_STATE_DIR=/var/lib/acm-switchover`
  instead of unused `STATE_DIR` so persisted checkpoints survive `--rm` container runs when
  mounting `/var/lib/acm-switchover` ([#450](https://github.com/tomazb/rh-acm-switchover/issues/450)).

- Fixed the container release workflow so that a release needs a passed test of the published image. The
  image test now runs for `main`, version tags and manual runs, pulls the pushed image by digest on
  `linux/amd64` and `linux/arm64` instead of rebuilding it, and the GitHub Release is created only after it
  passes. A step that called the nonexistent `--version` option and could not fail is gone. A version tag run
  without Quay.io credentials now fails before it publishes anything. The release notes name the image digest
  and print the documented `cosign verify` command with the signer identity and issuer. The image's vendor label
  is `tomazb` and its `url` label names this repository, not Red Hat. The container examples quote the state directory
  mount and say how to prepare the directory, and `docs/development/ci.md` describes the settings that the
  workflow has ([#573](https://github.com/tomazb/rh-acm-switchover/issues/573),
  [#664](https://github.com/tomazb/rh-acm-switchover/issues/664)).

- Fixed `.github/workflows/container-build.yml` tag release failures by replacing `prefix={{branch}}-`
  with `prefix=sha-`, resolving scan/SBOM/release-note tags from published metadata outputs, and
  granting `security-events: write` for Trivy SARIF uploads
  ([#451](https://github.com/tomazb/rh-acm-switchover/issues/451)).

- Python `KubeClient.scale_deployment` now patches `spec.replicas` directly on `apps` `deployments`
  rather than `deployments/scale`, matching the Collection and shipped least-privilege RBAC
  manifests ([#447](https://github.com/tomazb/rh-acm-switchover/issues/447)).

- Python post-activation Observability pod verification and restart logging now read snake_case
  `kubernetes` SDK `to_dict()` keys (`container_statuses`, `exit_code`, `start_time`), handle
  `None` status fields, and format `datetime` pod start timestamps safely
  ([#446](https://github.com/tomazb/rh-acm-switchover/issues/446)).

- Python `--validate-only` now keeps existing checkpoints untouched on disk (creating no new
  state file unless `--reset-state` is requested), preserves previously recorded hub facts and
  ManagedCluster expectations (in memory and on disk) across active checkpoints while still emitting
  fresh preflight report results, blocks colliding report destinations from overwriting the state
  file, reports corrupt state files without creating a `.corrupt.*` forensic copy (matching
  `--dry-run` and non-mutating collection runs), and never appends post-restore error entries on
  exceptions so `FAILED` states remain resumable. Refs [#445](https://github.com/tomazb/rh-acm-switchover/issues/445).

- **Finalization no longer deletes and re-creates a healthy BackupSchedule (#341, Python +
  Collection).** Before, both form factors deleted and re-created the new hub's schedule on every
  executing finalization, so one failed re-create left the new active hub with no BackupSchedule.
  - **When it repairs.** Finalization now repairs the schedule only when a fresh strict read
    reports `status.phase == "BackupCollision"`. It leaves every other phase alone. It fails
    closed on a paused schedule (`backup_schedule_paused`) and on an unreadable or malformed
    status (`backup_schedule_status_malformed`). Both form factors decide from the same declared
    vectors.
  - **Python, aligned with the Collection.** Python keeps the schedule's labels and annotations
    when it re-creates the schedule. After a failed DELETE, deletion wait or re-create it restores
    the saved body once it has proved the journaled Restore name absent again.
  - **Proven writes, both form factors.** The re-create and the restoration are one create-only
    write: a strict pre-read refuses a schedule at the name, and the create is one POST whose
    409 is a conflict, never reconciled, adopted or turned into an update. Before, the
    Collection's `state: present` would update a schedule at the name (including one that
    appeared after the pre-read), and Python's create accepted a 409 whose re-read matched the
    body, such as the deleted original still terminating. The write counts as done only when a
    fresh strict read-back shows a new UID, no `deletionTimestamp`, no `BackupCollision` and the
    saved spec. Python gains `KubeClient.create_custom_resource_guarded` (Restores and
    BackupSchedules; `create_restore_guarded` delegates to it); the Collection's
    `acm_restore_guarded_mutation` accepts `kind: BackupSchedule` for `action: create` only.
  - **UID-guarded DELETE, both form factors.** The DELETE carries the classified schedule's UID as
    a precondition (Python `delete_custom_resource_preconditioned`, the Collection
    `acm_uid_guarded_delete`). Before, both deleted by name, and the Collection could delete a
    replacement and restore the older saved spec. A refusal deleted nothing and fails as "left
    intact", without a restoration.
  - **Preview.** Native check mode under `execute` is a preview in the Collection, as `dry_run`
    and `validate` are: it publishes `planned_action` (`recreate` or `none`) and runs no delete,
    wait or write. Before, it simulated the delete, waited out its retries and failed with the
    stranded-hub warning. Python's dry-run now reads the schedule and logs the same plan.
  - **Failure messages.** Every failure once the DELETE may have deleted, except a proven
    restoration, says the hub may have no BackupSchedule and gives the spec to re-create it. This
    closes parity-audit divergence H4.
  - **Why the proactive re-create was removed.** Enablement by create, and on ACM 2.14 by
    unpause, already initialises the Velero schedules for this hub. Upstream holds a collided
    schedule until it is re-created.
  - **Residual risks.** On ACM 2.15/2.16 the tool no longer resets a healthy schedule. A collision
    the controller raises after finalization has finished is not repaired by any run (a
    completed run does not re-enter finalization) and is reported only by
    `scripts/postflight-check.sh`; recover by deleting and re-creating the schedule. A process
    death between the DELETE and the re-create during a real collision still loses the body; #437
    tracks that. See `docs/operations/usage.md` (BackupSchedule collision repair).

- Parity and migration documentation no longer claims parity that the code does not have (#219).
  The CLI migration map and feature inventory say that `--force` and `--verbose` have no
  Collection equivalent: `acm_switchover_execution.force` and `.verbose` are declared in role
  defaults and read by nothing. They also record that the RBAC bootstrap kubeconfig-generation and
  validation defaults are inverted relative to Python `--setup`. The behavior map no longer equates
  the diagnostic `check_rbac.py` with the provisioning `rbac_bootstrap` content. The parity matrix
  corrects the constants-parity size and scope, replaces the removed `build_pause_patch` claim,
  lists the `tests/properties/` suites as parity enforcement, records the intentional
  `ARGOCD_RESUME_ON_FAILURE_REQUIRES_MANAGE_MESSAGE` difference, and adds restore-only, the
  Python-only Thanos object-storage secret check, the Collection-only spoke RBAC preflight check
  and `lib/run_record.py`. The feature inventory drops stale contract-only claims and lists the
  missing flags and playbooks.

- Python and Collection preflight use the strict primary ManagedCluster inventory for
  backup coverage and import timing. An unreadable or malformed inventory is a critical
  validation error. A confirmed empty inventory still passes these checks (#347).

- Collection preflight now uses fresh resource discovery in execute mode, including
  native check mode. Seeded discovery fixtures apply only in explicit preview modes (#346).

- A direct Collection `argocd_manage` resume now requires an explicit primary or secondary
  hub. Argo CD cluster requests require the selected hub's kubeconfig and context (#397).

- The Collection's `decommission` and `argocd_manage` roles reject unknown execution modes before
  any API request. Decommission resource deletes require `execute`, and the validate-mode guardrail
  checks that each teardown refuses validation before any write (#398).

- Historical Python and Ansible restore-only finalization retries now refuse to complete if no
  BackupSchedule exists after enablement. The fresh restore-only exception remains
  available. Refs [#374 item 1](https://github.com/tomazb/rh-acm-switchover/issues/374).

- Python `--dry-run` keeps rehearsal state in memory, preserves existing checkpoints byte-for-byte,
  and leaves missing checkpoints absent, including on process interruption. Refs
  [#407](https://github.com/tomazb/rh-acm-switchover/issues/407).

- Python `InputValidator.validate_kubernetes_namespace`, `lib/argocd.py`, and the Ansible
  Collection (`argocd_manage` discovery and checkpoint validation) now accept valid digit-leading
  DNS-1123 Kubernetes namespaces (such as `9-team`) using `fullmatch`, validate explicit,
  target, and persisted Argo CD discovery namespaces raw without whitespace/newline trimming so
  malformed inputs fail closed before any cluster API call across live and dry-run runs, and
  remove Python's duplicate discovery namespace regex (#401).
- Python acquires the run lock before resetting a checkpoint, including a corrupt checkpoint.
  It rejects reset with Argo CD resume-only and preserves saved progress when validate-only
  encounters missing or mismatched contexts that would otherwise trigger a reset (#404).
- Ansible preflight preserves discovered Velero Backups when no backup needs to finish
  before validation, on the primary hub during switchover and on the target hub during restore-only (#389).
- The Ansible Collection refuses a partly supplied `acm_switchover_operation`,
  `acm_switchover_features`, `acm_switchover_execution` or `acm_switchover_rbac_bootstrap`
  before reading it, naming the dictionary and every missing key (#630). Ansible replaces a
  supplied dictionary as a whole, so a missing key used to drop its default and fail mid-run
  or split the run between defaults. Every playbook and every role that reads these
  dictionaries checks them first, whatever tags are selected; a supplied value that is not a
  mapping or does not render is refused too. Standalone decommission now also refuses
  `checkpoint.enabled: true` without a path before any read. Inventories that set only some
  keys must be completed; an RBAC bootstrap dictionary, for example, now needs
  `include_import_secret_read`. The collection's `docs/variable-reference.md` lists every
  key, and the role defaults, the example variables and the documented commands carry them.

- Standalone Ansible decommission rejects unrecognized execution modes before
  checkpoint entry or Kubernetes access, including when checkpointing is disabled (#391).
- Post-activation now waits up to 10 minutes for `observability-observatorium-api` and
  `observability-thanos-compact` to exist, in both the Python CLI and the Ansible Collection
  (#599). The Observability operator creates them some time after activation restores
  MultiClusterObservability. Python used to fail on the first read that missed one, and the
  Collection polled the Pods for 10 minutes and then failed on its first read even when both
  workloads had appeared. Nothing is scaled or restarted before both exist, a failed read
  fails at once, and the failure names every workload still missing. The Collection reads both in
  one pass with the new read-only `acm_observability_workloads` module, which no longer takes an
  HTTP 400 or a failed `apps/v1` discovery for a missing workload, and it no longer runs the
  rollout or Pod wait while a workload is missing (#641 item 4).
- Post-activation passes only when every desired replica of both Observability workloads is ready,
  in both the Python CLI and the Ansible Collection (#599). A Python resume skipped the checks that
  an earlier attempt had completed, so it could finish while a workload had no ready replica; it
  now repeats every check and skips only a recorded restart. Both used to pass while
  `observability-thanos-compact` had no Pod at all. A reply that names another object, kind or
  API version, or whose replica count is missing or invalid, is now a failed read and changes
  nothing; the CLI checks the count as the Kubernetes client library decodes it. The CLI no longer
  waits for observatorium-api Pods between a scale-up from 0 and the restart, so a broken
  observatorium-api gets the restart in the first attempt. The Collection's published result lists
  the workloads that are not ready in `failures.not_ready_workloads`.

- Post-activation verifies the observatorium-api rollout in both the Python CLI and Ansible
  Collection. Python reads the SDK's Deployment status fields and Ansible evaluates both rollout
  conditions successfully (#388, #392).
- Collection `acm_switchover_execution.mode: validate` no longer mutates anything in
  `primary_prep`, `argocd_manage` or `rbac_bootstrap` (#284). Their writes (the BackupSchedule
  pause, the disable-auto-import annotations, the Thanos compactor scale, the Argo CD pause and
  resume patches, the RBAC manifests and the generated service-account kubeconfigs) ran under a
  `!= 'dry_run'` gate that `validate` passed; they now run only in `execute`. `rbac_bootstrap` and
  `playbooks/argocd_resume.yml` refuse `validate` and any unknown mode before any read, as the
  Python CLI refuses `--validate-only` with `--setup` or `--argocd-resume-only`; a direct
  `primary_prep` entry refuses an unknown mode before its first checkpoint action. In `validate`
  and `dry_run` the published results now report what was planned, not applied: the compactor
  result reports `scaled: false` with `planned`, the BackupSchedule result `applied: false`, the
  phase result `preview: true` and `reason`, the Argo CD summaries `planned_pause` and
  `planned_resume` beside zero applied counts, and the RBAC dry run `planned_assets` and
  `planned_kubeconfigs` with empty applied lists. Visible `dry_run` change: before, the compactor
  result read `scaled: true` and the RBAC result listed its plan as `assets_applied`.
  `execute` results are unchanged. Native `--check` no longer fails on the Argo CD post-pause
  re-read (the patch is a server-side dry run) or after a five-minute wait for compactor pods
  that a check-mode scale never stops. The static guardrail from #335 now covers every role and
  shipped playbook: it resolves each task's action with Ansible's parser, refuses non-canonical
  or unresolvable actions, then requires an execute gate on everything outside a read-only
  allowlist. The `argocd_manage` fallback to the ambient kubeconfig on a direct entry is not
  changed here. Fake-backed and static evidence only; not live certification.
- **Argo CD managed pause judges Applications by fields that exist, and refuses a child Application
  its parent can turn back on (#638). A run can now be refused where it was not before.** The rules
  are the same in the Python CLI and the Ansible Collection.
  - New refusal: an auto-sync Application that touches ACM and is a child of another Application
    (app-of-apps) stops the run instead of being paused when an Application on the same hub that may
    be its parent has auto-sync on, or when the child names a parent that could not be identified on
    that hub. Before, the child was paused and the parent could turn its auto-sync back on during the
    switchover. Turn off auto-sync on the Applications named in the message first. An Application may
    be the parent when its `status.resources` lists the child, or when the child's
    `argocd.argoproj.io/tracking-id` annotation or `argocd.argoproj.io/instance` label names it. A
    name without a namespace means every Application with that name on the hub. When the annotation
    and the label name different parents, both must be found.
  - New refusal: the generic `app.kubernetes.io/instance` label on such a child also stops the run
    when an Application with that name on the same hub has auto-sync on. Argo CD 2 uses this label
    for tracking by default, but Helm sets it too, so a child with a Helm label can be refused because
    of an unrelated Application with the same name. The message names the label.
  - New refusal in the collection: when `acm_switchover_argocd.namespace` limits discovery to one
    namespace, a child that names its parent without a namespace is refused, also when that parent
    has auto-sync off. Unset the variable, so that the whole hub is checked.
  - A retried pause and the collection's resume now read the Applications of the whole hub, as the
    first pause does; only an explicit `acm_switchover_argocd.namespace` limits them. Before, they read
    only the namespaces saved by the first pause and could miss an Application added since. The saved
    namespaces are now written only for older versions. An older version that resumes a checkpoint of
    this version can miss an Application in a namespace that is not on the saved list, and leave it
    paused.
  - New refusal: a malformed entry in `status.resources` makes the ACM impact unknown, which stops
    the run for an auto-sync Application.
  - `syncPolicy.automated.enabled: false` now counts as auto-sync off. Such an Application is not
    paused and does not block, except that a child of an ApplicationSet that touches ACM still blocks
    when its auto-sync is off. The advisory of the collection's preflight and of the CLI now counts
    only Applications whose auto-sync is on.
  - The check for a stale `status.resources` is removed. It compared `status.observedGeneration`,
    which Argo CD Applications do not have, so it never took effect. Applications are judged by the
    resource list Argo CD last reported.
  - The collection now checks the Applications of both hubs for these blockers before it pauses any,
    in primary prep and in the re-pause on a retry, as the Python CLI already did. Before, an
    Application that could not be paused safely on the secondary hub stopped the run after the
    primary hub's Applications were paused. This reads the secondary hub's Applications one more
    time; it needs no new permission. Each hub is still discovered again when its own pause starts.
    A blocker that appeared on the secondary hub in between, or the refusal to overwrite the saved
    sync policy of another run, can therefore leave the primary hub's Applications paused.

- The Python CLI and Ansible Collection distinguish an unserved Argo CD Application API
  from a failed cluster-wide discovery or LIST. Both require fresh API discovery to establish
  absence. A valid empty inventory succeeds. Failed or malformed responses, including a LIST 404
  on a discovered route or an Application without a usable name and namespace, stop managed
  discovery and produce sanitized warnings during advisory discovery (#390).

- Kubernetes API response text and transport-error text no longer leave `KubeClient` for logs,
  exception text, tracebacks, the state file `errors[]` or the report JSON (#283). Every hub request
  `KubeClient` makes through the Kubernetes client (generated Core, Apps and Custom Objects calls,
  raw guarded requests including their body read, discovery and strict reads) now runs inside one
  boundary that replaces any failure with a fresh exception built from safe facts only: an API
  error keeps its HTTP status and the client's own exception class, with the standard HTTP phrase as
  its reason; a failure without a usable status (TLS, a timeout, a dropped connection, a malformed
  status line or chunk, an undecodable or unknown-charset response) keeps its exception family and
  errno and carries a fixed diagnostic such as `Kubernetes API request failed: TLS error`. Python
  `warnings` raised by the client libraries are not covered (#385). Retry decisions, attempt counts, and
  404/409/410/412/422 handling are unchanged. While a request runs, the Kubernetes client's and
  urllib3's own log records (response bodies at DEBUG, connection-failure warnings) are dropped, and
  retry log lines name only the HTTP status or the fixed category. Visible changes: some transport
  failures surface as a less specific class of the same family (for example urllib3 `HTTPError`
  for `MaxRetryError`, `ValueError` for a pydantic validation error, `UnicodeError` for
  `UnicodeDecodeError`); an unknown response charset on a custom-resource read is reported as a
  malformed response; a retryable `patch_custom_resource` failure no longer logs an ERROR line
  before it retries, its unexpected-exception log names only the exception type, and its success
  debug log gives a key count instead of the response's keys. A failed strict read or discovery
  check now logs a WARNING naming the HTTP status or a fixed failure category. Python CLI only; the Ansible
  Collection, direct spoke-client paths and the direct RBAC permission check are not changed.
- Python finalization Backup continuity now requires a positively complete strict inventory
  before recording or reusing a Backup name. Failed polls retain the existing baseline
  and retry within the existing wait; the integrity fallback also uses strict inventory.
  This prevents a baseline LIST 404 followed by a recovered old Backup from certifying
  continuity (#342). Historical names and verification markers now require fresh, read-only
  Backup creation and terminal-health proof against the persisted enable boundary in both
  form factors. A refused COMPLETED assessment preserves checkpoint bytes and does not replay
  phases. Missing or ambiguous proof remains held outside the approved active procedure.
  Canonical history-free cleanup can resume or consume its existing audited repair,
  including `not_started` with fresh prerequisite checks. Valid terminal cleanup with no
  Backup history can attempt ordinary new enablement and strict post-boundary proof,
  preserving existing pre-enable observability ordering. It does not establish historical
  enablement or permit historical restore-only no-schedule success. A Python retry that
  re-enters enablement after its boundary was saved keeps that proved boundary instead of
  replacing it. No checkpoint schema, reset or history rewrite is introduced. Refs #342; the separate #352 provenance hold remains.
- Backup continuity proof in both form factors again waits while a selected Backup is in Velero's
  `WaitingForPluginOperations` phase, as the pre-#342 polls did, instead of refusing it as not completed.
  `WaitingForPluginOperationsPartiallyFailed` and `FinalizingPartiallyFailed` still refuse, and
  `Completed` remains the only accepted terminal phase. Refs #342.
- Reconcile testing documentation with the implemented PBT suites, manual mutation tooling,
  default test selections, and concrete scenario evidence. Distinguish coverage goals from
  enforced gates and retain the tracked root-import, profile, and live-certification gaps.
  No test selection, dependency, workflow, runtime, or capability-parity behavior changes.

- Collection finalization now renders BackupSchedule cadence timeouts in execute mode.
  Correct the unmatched Jinja parenthesis and interval-capture escaping while preserving
  the existing 600-second minimum, completion grace, fixed cadences, and fallback.

- Python post-activation now uses `verify_klusterlet_connections_v2` at both existing gate
  call sites, so a legacy unversioned completion cannot skip the gate on normal phase
  entry. Historical entries and state/journal schemas remain intact; successful new
  completions retain the existing retry skip and documented non-fatal skip behavior.
  This is bounded partial remediation for [#352](https://github.com/tomazb/rh-acm-switchover/issues/352),
  under its [operator approval](https://github.com/tomazb/rh-acm-switchover/issues/352#issuecomment-6216683521).
  Finalization and COMPLETED checkpoints are not rewound or made safe. Unknown legacy
  provenance requires the [operator hold](docs/operations/usage.md#legacy-python-klusterlet-checkpoint-hold);
  the out-of-phase residual stays open in #352 pending an evidence-based disposition.

- Python klusterlet remediation refreshes strict ManagedCluster discovery at selection
  and before worker dispatch (#362). Name, UID or normalized API URL drift, missing
  identity and failed inventory reads refuse the whole remediation batch without
  spoke writes or a completion marker. Existing credential snapshots and endpoint
  checks remain in force. Collection per-invocation target proof already provides
  the corresponding safety behavior; capability parity is unchanged. The final read
  is a batch boundary, not an atomic hub/spoke transaction.

- Strict LIST readers in Python and the Collection reject non-string pagination
  continuations (#345). Malformed pages cannot become complete inventories or bypass
  deletion safety checks; accumulated items and revisions are discarded. Missing, null
  and string continuation handling remains compatible.

- **Opt-in import Secret read extension (#628; Python + Collection).** Klusterlet
  verification after activation reads Secret `<cluster>-import` on the new hub, which the
  baseline operator role does not grant. A separate, default-off extension now grants the
  operator service account cluster-wide `get` on Secrets (no `list` or `watch`):
  `deploy/rbac/extensions/import-secret-read/` and its bundled collection copy, Helm
  `rbac.includeImportSecretReadClusterRole`, `setup-rbac.sh --include-import-secret-read`,
  `check_rbac.py --include-import-secret-read` and `rbac_bootstrap`
  `include_import_secret_read`. The base operator role and the ACM policy are unchanged, and
  the validator role refuses the extension. When managed clusters are mapped, preflight
  reviews the read on the secondary hub for each mapped cluster's namespace and fails
  critically, naming the extension, when it is not granted; with no mapped clusters nothing
  changes. A 403 on the read in post-activation now names the Secret and the extension
  instead of an unnamed failure. The RBAC documents no longer say the baseline role is
  enough for post-activation. The Helm chart now ships `values.schema.json`, which types
  every on/off value as boolean: a string such as
  `--set-string rbac.includeImportSecretReadClusterRole=false` (or the decommission switch)
  used to render the grant and is now refused. The RBAC cleanup removes both opt-in
  extensions explicitly and checks that the operator service account lost the grants. To add
  the extension to an existing Helm release, upgrade with `--reset-then-reuse-values` (Helm
  3.14 or later): `--reuse-values` alone keeps the old chart's defaults, which lack the
  extension's name, and the render fails.

- **Snapshot-built klusterlet spoke clients (R4-06 PR 3, #357; Python + Collection).** Every
  spoke client is built from one snapshot of the selected kubeconfig context, captured when the
  cluster is selected and never re-read: credential file contents are read once (`O_NOFOLLOW`,
  `fstat` on the open descriptor), materialized into `0600` files in a private `0700` directory
  that is removed after every worker finishes, with the token passed in memory and the context
  named explicitly. The client loader's content-keyed temp-file cache is never used.
  `exec`/`auth-provider` users, empty or undecodable credentials, dangling users and settings
  that disable TLS verification (including the string `"false"` for
  `insecure-skip-tls-verify`) are refused before any client exists; after construction the
  client must prove TLS verification, its own credential files, the captured token and the
  proven endpoint. Workers finish before cleanup; a collection worker that misses its deadline
  is still a failure but reports its real `changed` state (`completed_after_timeout`). New CI
  job `kubernetes-min-client` ran the real-loader regressions on kubernetes 28.1.0; it is now
  split into `kubernetes-min-client-cli` and `kubernetes-min-client-collection` (see Changed, #358).
- **Klusterlet endpoint identity (R4-06 PR 2, #355; Python + Collection).** A managed cluster is
  inspected only after its target is proven, and only a genuinely different hub host is
  remediated (`docs/plans/2026-10-15-r4-06-current-base-amendment.md`):
  - endpoints are compared as complete normalized URLs (scheme, case-insensitive host,
    canonical IPv6, default port equal to an omitted one, path without trailing `/`);
    malformed or credential-bearing URLs are rejected and never echoed;
  - a klusterlet hub that differs only in scheme, port or path, or that the previous
    hostname-only comparison called equal, is `unverified` (`endpoint_mismatch_unverified`):
    never verified, never auto-remediated, no bypass;
  - the name-only context fallback is removed: without a usable ManagedCluster API URL the
    cluster fails with `endpoint_unavailable`, retryably, and nothing is inspected;
  - **behavior change:** the expected hub is now each cluster's `<cluster>-import` bootstrap
    server in both form factors. The Python CLI previously expected the `--secondary-context`
    server: a cluster without a usable import secret now fails
    (`expected_endpoint_unavailable`) instead of passing, and a klusterlet on a genuinely
    different host from the import secret is remediated, as the collection already did;
  - every spoke client is bound to the proven URL before any read (`client_endpoint_mismatch`);
  - any unverified, failed or timed-out cluster fails the step before any remediation in the
    run, in both form factors;
  - Python: spoke contexts are selected by URL from the validated merge (first context for one
    cluster entry, `context_ambiguous` for distinct entries); a differing duplicate name
    anywhere in `KUBECONFIG` fails with `kubeconfig_duplicate_conflict`, identical ones are used
    once; YAML sets and recursive aliases are refused;
  - Collection: each mapped kubeconfig is validated, its selected context's server must equal
    the ManagedCluster URL (`target_identity_mismatch`), `:` paths are refused, the remediate
    module re-reads the URL and re-classifies before mutating (two phases; any refused cluster
    blocks the batch), pending clusters are no longer remediated for being pending, and the
    klusterlet worker counts are capped at 32.

  Recorded as by-design input-model differences in `coexistence.md`; no parity-status, RBAC or
  support-boundary change. The pre-fix completion-marker residual stays tracked in #352.
- **Klusterlet verification no longer skips silently on a bad kubeconfig (R4-06 PR 1 / GLM-H3, #349,
  Python).** Post-activation used to skip the klusterlet wrong-hub gate, report success and
  checkpoint the step whenever the local kubeconfig could not be loaded or the new hub's API server
  could not be found. Missing, unreadable, oversized or invalid files were dropped, and one bad file
  could empty the whole merge. The load is now fail-closed (design 2026-07-29 §1):
  - `KUBECONFIG` is read left to right, each file once;
  - every file is bounded by the 10 MiB limit, which `ACM_KUBECONFIG_MAX_SIZE` can no longer
    disable (`0` and negative values now mean the default, and the internal `max_size=0` bypass is
    gone);
  - YAML with duplicate keys, YAML merge keys (`<<`) and structurally invalid documents are refused;
  - any failure aborts the step with a sanitized reason code (`kubeconfig_load_failed (missing)` and
    so on), without parser text or key material.

  `verify()` then fails, and the step stays uncheckpointed so a resume re-runs it. A stale or missing
  `KUBECONFIG` entry now fails post-activation instead of being ignored. The collection already
  failed closed here. Fake- and fixture-backed coverage only; not live certification evidence.
- **ManagedCluster expectation safety (#340, both form factors).** Preflight derives the expected
  ManagedCluster names/count only from a positively complete strict primary inventory
  (`list_managed_clusters_strict` / `acm_k8s_read_outcome`); an unreadable or unserved API, an
  incomplete or malformed read, a nameless member or a repeated name now fails preflight
  (`ManagedCluster inventory` / `preflight-managed-cluster-inventory`) instead of deriving zero
  expected clusters, which with an omitted floor could admit an empty destination. The collection's
  executing preflight always reads the primary inventory live through the shared strict-read seam
  (a pre-seeded read is honoured only in dry_run/validate). A nameless destination ManagedCluster
  is now malformed at activation as at post-activation. Activation now applies
  post-activation's `inventory_empty` rule: with recorded names, a waiver plus
  `--min-managed-clusters 0` no longer admits a destination with no ManagedCluster at all, so a run
  can no longer pass activation and then refuse every post-activation retry. Coverage is
  fake-backed, fixture-backed and static only; it is not live certification evidence.
- The final pre-PATCH hive/cluster credential prediction of a legacy `passive_patch` now requires
  the latest Credentials Backup to equal the frozen seven-field projection, not just its name; a
  same-name replacement refuses with `credential_variant_source_mismatch` (both form factors).
- A guarded Restore PATCH or CREATE response whose `metadata.generation` is present but not a
  positive integer is `malformed_response` and records no applied evidence. Only an omitted PATCH
  response generation falls back to the strict re-read; CREATE requires the response generation
  (both form factors).
- Collection restore-only no longer derives post-activation expected ManagedCluster names or a
  count floor from `acm_switchover_managed_clusters`: as in the Python CLI it records no expected
  name, and the floor is one (or the explicit minimum).
- A restore-only ManagedCluster expectation waiver is refused in every scope with
  `waiver_expected_names_empty`; the collection no longer accepted a `post_activation` waiver on
  the strength of `acm_switchover_managed_clusters`.
- The collection `switchover` and `restore_only` playbooks refuse execute mode without
  `checkpoint.enabled: true` at the identity barrier, before `primary_prep` or the Argo CD pause;
  the shipped `examples/group_vars/all.yml` enables checkpointing.
- The collection `post_activation` dry run refuses an invalid recorded migration journal, as the
  Python CLI does, instead of previewing it as skipped.
- A Python `--dry-run` that refuses an invalid recorded migration journal at a completed
  post-activation phase, or an expectation waiver with no recorded name to waive before primary
  preparation or finalization, now writes nothing to the state file, also when it retries a `failed`
  state: the refusal is logged rather than recorded as a run error or a `failed` phase, a dry-run
  recovers the retry phase in memory and records no resume summary, and the dry-run state rollback
  skips a rewrite when the file already holds the original state. Such a refusal is not a phase
  failure, so `--argocd-resume-on-failure` does not run for it.
- A refused journaled-Restore DELETE in collection finalization now reports
  `delete_not_accepted` with its reason instead of a censored `no_log` failure.
- The Observability bypass now behaves the same on a resume in both form factors (#635). The Python
  CLI read `--skip-observability-checks` only in preflight, so a resume past preflight that added the
  flag still ran the blocking Observability work and said nothing. Adding the flag on a resume is now
  honoured from the resumed phase on (the collection's
  `acm_switchover_features.skip_observability_checks` already was): primary preparation skips the
  Thanos compactor scale-down, post-activation skips the Observability verification, and
  finalization skips the old hub's MultiClusterObservability deletion. Each affected phase says once
  that the flag was added on this resume and what it skips. An added flag does not change what an
  integrated decommission tears down on the old hub. Dropping the flag on a resume of a run that
  started with it while Observability was detected is now refused before the first phase runs,
  because preflight did not validate the Observability permissions for that run; the message names
  the recorded decision and the next step (resume with the flag, or, before activation only, start
  a new run with `--reset-state` / `checkpoint.reset: true`). A Python `--dry-run` logs the
  refusal and writes nothing. A pending Argo CD re-pause runs before the refusal on both sides, and
  a direct collection role entry refuses before its phase block, outside the phase rescue, so a
  refused resume records no failure and no new re-pause obligation. Collection preflight now also
  records raw Observability detection in the checkpoint
  (`operational_data.primary_observability_detected` and `secondary_observability_detected`). A
  checkpoint written before this change still resumes with its recorded decision, and the run says
  that a dropped flag cannot be detected for it.

- The Python refusal of a resume at finalization whose migration journal lacks
  `restore.completed_at` or `post_activation.completed_at` now says the journal is unchanged, that a
  plain re-run refuses again, and which `current_phase` to set in the state file to re-record the
  evidence (or, for an invalid journal, to repair it); it names `--reset-state` as the discarding
  alternative.
- **The collection's `rbac_bootstrap` no longer applies RBAC to the kubeconfig's current-context
  (#714).** Its RBAC writes, the Observability namespace read and the permission checks passed
  `acm_switchover_hubs.primary.context | default(omit)`, and kubeconfig generation passed an
  empty context and kubeconfig to `generate-sa-kubeconfig.sh`. With the context omitted, null or
  empty, `kubernetes.core` and `kubectl` used the kubeconfig's `current-context`, and with the
  kubeconfig omitted or empty the default kubeconfig discovery: a multi-cluster admin kubeconfig
  got the `acm-switchover` Namespace, ServiceAccounts, ClusterRoles and ClusterRoleBindings,
  including the opt-in cluster-wide Secret read and the decommission ClusterRole, on whichever
  cluster was current, and the run ended rc 0. The role now refuses at its entry, before any
  cluster read or write, in every mode and under native check mode, unless
  `acm_switchover_hubs.primary.kubeconfig` and `.context` are both non-empty strings (vaulted
  strings included); the refusal names the field and never its value. Each cluster call passes the
  checked values itself through the new `tomazb.acm_switchover.acm_hub_connection` filter, so no
  tag selection, `--skip-tags always` included, reaches a call without the check. This matches
  `scripts/setup-rbac.sh` and `acm_switchover.py --setup`, which already require both; the
  Python side is unchanged.
- The activation count-floor refusal no longer says the floor came "from primary preflight", which
  was wrong for an explicit `--min-managed-clusters N`; both form factors now report
  `Expected at least N ManagedCluster(s) after restore, but found only M: [...]`.
- The Python CLI now works with the `kubernetes` Python client 37.x without dropping older
  clients (#336). It was tested with 29.0.0, 36.0.3 and 37.0.1. The installable client versions
  are those that also satisfy the rest of the dependency set: 28.x requires `urllib3<2`, which
  conflicts with the `urllib3>=2.6.3` requirement. Client 37 split request preparation
  (`param_serialize`) out of `call_api`, which rejects the older keywords. Before this fix,
  every strict-read discovery probe returned `discovery_unverifiable`, and every guarded Restore
  JSON Patch reported `unverifiable` (not accepted) without sending a request. Both now go
  through one adapter that detects the client by feature, not by version. On client 37 a
  non-2xx response still raises the client's own `ApiException`, so the 404 and 409/412/422
  handling is unchanged. ConfigMap and bootstrap Secret creates now send typed
  `V1ConfigMap`/`V1Secret` bodies; the Secret is converted whole by the client, so every
  manifest field is kept. The code type-checks under 37's inline annotations. A 2xx
  custom-object response that is not a JSON object, or whose body the client cannot decode,
  now raises `MalformedResponseError` instead of being read.
  Backup-coverage preflight reports it as a critical failure: it no longer swallows it as a
  timestamp problem, and a bad timestamp no longer skips the remaining clusters. RBAC preflight
  reports it as a critical RBAC validation failure. An activation Restore create whose response
  cannot be decoded or is malformed has an unknown outcome: the journaled create reports it as
  not accepted and refuses, and nothing is mutated again (activation has no passive-Restore
  rollback; see Changed). This client support needed no collection change; the guarded DELETE
  response check below changes the collection module.
- The Python guarded Restore CREATE now sends its one POST through the same transport adapter as
  the guarded PATCH and decodes the response itself, so a 2xx whose body is not a decodable JSON
  object is `malformed_response` (not accepted, no applied evidence, nothing mutated again) on
  every supported `kubernetes` client version, as in the collection; on 37 it was reported as
  `unverifiable`.
- BackupSchedule collision repair now proves the journaled Restore locator empty as the last step
  before it deletes the BackupSchedule, and no longer between the delete and the re-create, in both
  form factors. A locator refusal or a transient read failure now leaves the existing BackupSchedule
  untouched and a plain retry repairs it; before, it could leave the hub with no BackupSchedule and a
  retry that failed with "No BackupSchedule found". The Python refusal is no longer wrapped as
  "Failed to recreate BackupSchedule".
- Post-activation readiness with a zero ManagedCluster floor and no expected name (for example an
  explicit `min_managed_clusters: 0` / `--min-managed-clusters 0` empty target) now accepts an
  empty ManagedCluster inventory, as activation already did: a hub with self-management disabled
  has no `local-cluster`. Any expected name or positive floor keeps the `inventory_empty` wait
  (both form factors).
- A guarded Restore DELETE answered 2xx with a body that is not a decodable JSON object is now
  `malformed_response` (not accepted, `http_accepted` true) in both form factors, on every
  supported `kubernetes` client version. Python accepted a `null`, list or string body (and, before
  client 37, invalid JSON), and the collection accepted invalid JSON; both now refuse it like any
  other unaccepted delete. Both form factors read the raw DELETE body themselves, as for PATCH and
  CREATE: the Python guarded DELETE goes through the transport adapter, and the collection DELETE
  is sent with `serialize=False`. A 202 with a JSON object body is accepted like a 200 (the
  generated clients decode a DELETE body for a 200 only). Decommission's preconditioned delete is
  unchanged. In both form factors a guarded Restore CREATE, PATCH or DELETE response that carries
  `NaN`, `Infinity` or `-Infinity` is not JSON and is `malformed_response`, and a response
  `metadata.uid` or `metadata.resourceVersion` that is blank or carries surrounding whitespace
  is `malformed_response` with no identity evidence.

- A corrupt collection checkpoint now keeps blocking (R4-04 PR B, aligned with Python). A
  checkpoint that is not valid JSON (including invalid UTF-8) or whose top level is not a JSON object is copied to
  `<path>.corrupt-<UTC timestamp>`, left in place, and the run fails, so every later run stays
  blocked until the operator repairs or removes it or sets `checkpoint.reset: true`. Previously
  the file was moved aside and the next run silently started from an empty checkpoint; a
  non-object top level crashed the action. A failed copy fails without touching the original;
  non-mutating runs make no copy.

- State and checkpoint replacement is now durably acknowledged (R4-04 PR A, the narrow R4-05
  §2 prerequisite before R4-04 journal writes). Python `StateManager` fsyncs the state
  directory after `os.replace`, and the collection checkpoint save no longer suppresses a
  failed directory open or fsync. Either failure fails the write — `ENOTSUP`/`EINVAL`
  included, since no up-front filesystem capability determination is made — and is reported as
  an indeterminate outcome, never as success or as the previous state still holding: a failed
  or interrupted Python flush or save leaves the state dirty so the next flush rewrites the
  current in-memory state, an interrupted CLI run says "State saved" only after a successful
  write (otherwise it reports the state file as indeterminate), and the collection checkpoint
  action fails with an indeterminate-outcome message. The collection's dry-run, check and
  validate modes still write no authoritative checkpoint. Operators: keep the state and
  checkpoint directories on a filesystem that supports directory fsync; on one that rejects
  it, state writes now fail instead of silently losing durability. Other R4-05 durability
  points (the corrupt-checkpoint quarantine rename, absent-file restoration, retry of the
  direct restore writes) are unchanged.

- Python's custom-resource discovery proof (`KubeClient._discovery_serves`, used by
  `get_custom_resource_strict` and `list_custom_resources_strict`) now requires the discovery
  document to declare the requested group/version (#321). A readable `APIResourceList` whose
  `groupVersion` is missing, empty, not a string, or another group/version is `ERROR`
  (`discovery_unverifiable`) before any verdict, so it can no longer establish `CRD_ABSENT`,
  `OBJECT_ABSENT` after a named 404, or a served kind that lets a read return `ITEMS`. The
  collection has enforced the same rule since #317, so the operator-approved #317 `groupVersion`
  divergence and its PR #324 extension to custom-resource success paths are retired, and parity
  vectors now hold the malformed shapes equal. Only non-conformant discovery reaches the change;
  every Python caller already fails closed on `ERROR`. Collection behaviour is unchanged.

- Collection `strict_read` (`acm_k8s_read_outcome`, `acm_pod_owner_classify`) now confirms the
  route before any request (#320, #322). A route kubernetes.core resolved to a group/version
  other than the requested one, to a plural other than the canonical resource name, or as
  cluster-scoped for a request that names a namespace is `error`, and nothing is read: a stale or
  foreign cached `namespaced: false` previously sent a namespaced LIST to the cluster-wide URL and
  published every namespace's objects, or an empty cluster-wide answer, as the requested
  namespace's inventory (#320). A custom resource (any group/version other than `v1` and
  `apps/v1`) is now read only after a live discovery read of its group/version is readable and
  lists the resource name; unreadable discovery is `error` and an omitted name is `kind_not_served`, with no object request, for GET and LIST. That is Python's
  existing order, so a successful custom-resource GET or LIST is no longer published as `ok`
  while Python reports `ERROR` (#322). A custom-resource read costs one more bounded request;
  built-in reads are unchanged, and a custom-resource named 404 reuses the same discovery read.
  The route refusal is collection-internal and fail-closed, recorded in
  [coexistence.md](ansible_collections/tomazb/acm_switchover/docs/coexistence.md); the Python CLI
  is unchanged. A malformed discovery `groupVersion` also fails such a read; that was a temporary,
  operator-approved difference from Python until #321, above, aligned it.

- Collection `strict_read` (`acm_k8s_read_outcome`, `acm_pod_owner_classify`) no longer reports
  a named-GET 404 as `not_found` unless a live, bounded discovery read of the requested
  group/version confirms that group/version, the requested kind, and the exact route the GET
  used (#317). kubernetes.core resolves kinds from a discovery cache it shares on disk with
  every earlier run against the same API host and user, and the dynamic client builds the object
  route from the cached plural and scope. A kind that had stopped being served still resolved
  and its 404 was published as an absence proof; a stale cached scope sent the GET to a route
  that 404s while the object exists. Both were reproduced read-only against a live API server. A
  named 404 is now `kind_not_served` when live discovery omits the resource name, and `error`
  when discovery cannot be read or does not declare the requested group/version (`groupVersion`
  missing, empty, non-string, or different), when the resolved group/version is not the
  requested one (kubernetes.core resolves a core `v1` kind whose core lookup misses in any group
  at `v1`), when the resolved plural is not the canonical resource name, when the live entry's
  kind is not the requested kind, when its scope does not match the route read, or when a
  namespaced kind was read without a namespace. Successful reads are unchanged and the shared
  cache is not rewritten. For a removed CRD whose group/version is still served, the CRD-backed
  named reads (MultiClusterHub, ManagedCluster, ClusterServiceVersion) gate as before, since
  they already accepted `not_found` and `kind_not_served` alike, but the recorded evidence
  becomes `crd_absent` instead of `object_absent` (`teardown_one_managed_cluster.yml`,
  `delete_multiclusterhub.yml`). If the removed CRD was the last resource in its group/version,
  the discovery read itself returns 404 and the named read is `error`, as in Python and as it
  already was without a stale cache. For every kind, CRD-backed or built-in (ConfigMap, Namespace,
  Deployment, ReplicaSet), a named 404 whose discovery read fails or whose served entry does not
  match the requested kind or route read now fails closed to `error`; for CRD kinds whose live
  discovery cannot be read, that matches Python. The Python CLI is not changed by this fix: it uses
  typed clients with fixed routes and no discovery cache, so it is not exposed to the stale
  cache, and its custom-resource strict reads already prove the kind served before the request.
  Three operator-approved, fail-closed parity divergences remained (the second was later aligned
  by #321), each recorded in
  [coexistence.md](ansible_collections/tomazb/acm_switchover/docs/coexistence.md) and the
  [parity matrix](docs/ansible-collection/parity-matrix.md); both capabilities stay
  `dual-supported`. First, Python's typed built-in reads still take a 404 as absence without
  discovery, so a built-in 404 that live discovery does not confirm is absence in Python.
  Second, before #321, Python's custom-resource discovery prover did not validate
  `groupVersion`, so for a custom resource whose live discovery document was readable but had a
  missing, empty, non-string, or different `groupVersion`, the collection returned `error` while
  Python could report the object or CRD absent. Only a non-conformant discovery response reached
  that case. It was approved after the collection check was implemented, and it was retired when
  #321 aligned Python with the collection. Third, for a custom-resource named GET that returns 404 on a route resolved
  from a stale discovery cache, where the resolved plural is not canonical or live discovery shows
  a different kind or scope, the collection returns `error` while Python, which reads the caller's
  fixed route, can read the object or report it or its CRD absent. Only cached discovery that no
  longer matches the live API server, such as after a custom resource definition's plural, kind,
  or scope changed, reaches the third case. It was also approved after the collection checks were
  implemented; it does not cover LIST routing (#320).

- Each call to the collection test helper `tests/conftest.py::_ansible_env` now sets `TMPDIR`
  to a fresh, short directory (#314). kubernetes.core and kubernetes.dynamic cache API
  discovery in the system temp directory, keyed by the API server host:port (and, for
  kubernetes.core, the login user). A run whose fake API reused an earlier run's ephemeral
  port, in the same test or another, could therefore load that run's stale discovery and skip
  its own. The directories sit under one per-process root in the system temp directory, which
  is removed when the test process exits, and not under the test's `tmp_path`: ansible-core
  2.21 binds a Unix socket beneath `TMPDIR`, and pytest-xdist `tmp_path`s are too deep for
  Linux's socket path limit. A runtime regression in `test_k8s_read_outcome_runtime.py` runs
  the read module twice against one host:port whose served resources change in between, and
  requires the second run to rediscover them. Another runs the module from a `tmp_path`
  deeper than that limit. Test-harness only; no collection or CLI behaviour changes. The same
  shared cache can still reach `strict_read`-based modules at runtime; that exposure is
  tracked in #317.
- `tests/release/conftest.py` now fails every `tests/release` test, helpers and the
  `release`-marked certification alike, that runs inside a pytest-xdist worker, before any
  fixture, profile load, artifact directory, or scenario runs (#315). Since #312 installs
  pytest-xdist, an explicit or inherited `-n`, `--dist` or `--tx` was accepted and could split
  helpers across workers or, with `--dist each`, duplicate live certification. Serial runs, `-n 0`,
  `--collect-only`, and the root lane are unaffected. `tests/test_ci_guardrails.py` covers the
  refusal for direct, `tests/` parent, testpaths, `-k`/`-m` and `PYTEST_ADDOPTS` selection
  without a release profile. Its serial and `-n 0` acceptance cases for both the E2E and release
  guards are now real runs rather than `--collect-only`. The documented reason the release lane
  is serial no longer claims that ordinary distribution collides on the run ID.
- The Collection `decommission` role no longer reads the source
  `MultiClusterObservability` inventory when no teardown is requested. With
  `acm_switchover_decommission.has_observability` explicitly false and no durable
  teardown record, the substep now issues zero MultiClusterObservability requests and
  reports `not_requested`, matching the Python `teardown_observability` behaviour, so a
  hub whose credentials cannot list MultiClusterObservability no longer fails a
  decommission that was never going to touch it. The explicit setting is also resolved
  with the same `| bool` filter `roles/decommission/tasks/main.yml` uses, so `no`,
  `off` and `0` now mean "not requested" here as well as there.
- A top-level cancellation or a refused decommission substep now fails the run and
  exits non-zero instead of reporting success, and the Collection decommission
  artifact reports its real status rather than an optimistic one. The published
  `changed` reflects actual mutation and is kept separate from the `would_change`
  prediction a preview publishes.
- Moved the standalone decommission checkpoint lifecycle out of the shared
  `decommission` role and into `playbooks/decommission.yml`. Integrated finalization
  includes that same role from inside an established two-hub `finalization`
  checkpoint, so a role-owned lifecycle would have applied one-hub semantics to a
  full switchover. Standalone collection decommission in execute mode now
  establishes a primary-only operation identity from a live `kube-system` Namespace
  UID read before the first delete, re-proves it on every later transition, refuses a
  kube context repointed at a different physical cluster, and refuses the
  `checkpoint.reset` / `checkpoint.reset_from` flags that would bypass identity
  validation. Standalone execute mode without durable checkpointing, and `validate`
  mode for this role, both fail closed before any teardown.

- Bound the Collection `acm_k8s_read_outcome` named-GET request with the strict-read request
  timeout. Its discovery probe and every list page were already bounded, but the named GET was
  issued with no `_request_timeout`, so a hung API server could block that read indefinitely.
- Fail closed when Collection compactor drain, hub connectivity, or activation
  ConfigMap reads are failed, malformed, or otherwise unverified. Connectivity
  failures still reach the preflight report, activation stops before
  immediate-import mutation, and the Python CLI now mirrors the Collection's
  ConfigMap absence-versus-error decision.
- Pin nested identity-barrier `kubernetes.core.k8s_info` execution to the
  controller Python interpreter on ansible-core 2.16 local connections, so
  live `kube-system` UID reads reach the API instead of failing against a
  system interpreter that lacks the `kubernetes` package (#267 / #270).
- **Release RBAC live certification covers the decommission reads (#290).** The permission
  matrix now includes the `open-cluster-management` ClusterServiceVersion, Deployment and
  ReplicaSet reads when decommission scope is enabled, so the surface the certification checks
  matches the requests the teardown actually issues.
- Hardened verification tooling from #257: the default `run_tests.sh` helper lane now neutralizes inherited
  `ACM_RELEASE_PROFILE` and `PYTEST_ADDOPTS`, GitHub Actions smoke-check the real flag-only CLI surface,
  documented `while` verification loops are guarded against swallowed failures, and undeclared dead Safety
  workflow steps were removed while retaining the existing advisory `pip-audit` path.
- Fixed collection Argo CD scoped discovery so every requested namespace must
  return one positively validated result before any Application is aggregated
  or patched. Failed, skipped, unreachable, malformed, cardinality-mismatched,
  mixed present/absent, and ambiguous results now fail closed with sanitized
  diagnostics. Primary-prep retries re-pause reconciled Applications, and
  standalone two-hub resume reports exact changed-patch totals without double
  counting.
- Hardened Phase 9B read-only discovery so reader admission is side-effect-free, artifact containers are not traversed
  before opt-in, injected clocks and request deadlines fail closed, runtime connection objects are functionally bound,
  completion freshness is recomputed, Phase 9A API trust anchors participate in enrollment/physical identity, and
  public bound diagnostics state their finite hard limits. Expected physical enrollment now comes only from a frozen
  controller-owned registry supplied independently of each run; requests may reference stable enrollments but cannot
  define or replace identity, trust-anchor, origin, inventory, source, config, or profile bindings.
- Prevented public Python and collection preflight output from publishing raw validation messages, exception text, credential-derived identifiers, API details, or Argo CD Application names. Existing structured result/report contents and artifact permissions remain unchanged; recursive artifact redaction and mode hardening remain tracked as RC-G2.
- Hardened Python `StateManager` configuration ownership so nested dictionaries and lists are copied at setter and getter boundaries, preventing caller mutations from silently diverging in-memory and durable state.
- Fixed Python RBAC selector validation to reject validator-role Argo CD manage mode before installation-type filtering, matching the Ansible collection even when Argo CD is not installed.
- Fixed Python Argo CD resume marker ownership so only an exact pause `run_id` match can restore sync policy or remove the marker, matching the Ansible collection. Python and collection patches now also include the Application `resourceVersion` observed during marker validation, so a backup or concurrent-run ownership change fails closed with a conflict instead of being overwritten. Missing markers remain true no-ops, while foreign markers are left untouched and reported as mismatches even when auto-sync is already enabled. This intentionally retires the implicit stale-marker cleanup introduced by `73dd6c33`: strict resume cannot prove ownership of a foreign marker, so operators must inspect and explicitly remove one they confirm is stale.
- Fixed collection report artifact mode validation to reject permissions that omit owner read or owner write before filesystem mutation, preserving repeat-write idempotence and check-mode prediction. This collection-only mode-management correction does not change Python report content/path behavior or machine-readable report parity status.
- Fixed `StateManager` configuration persistence so explicit `None` values are stored as present JSON nulls while repeated unchanged assignments remain write-free.
- Fixed Python `--argocd-manage --dry-run` handling so switchover and restore-only flows still discover ACM-touching Argo CD Applications and report pause blockers instead of skipping the coordinator path entirely.
- Hardened Python Argo CD resume paths so legacy state files without stored hub UID bindings now fail closed before any resume patch.
- Operators must explicitly use `--force` after manual hub verification to proceed, and resume-on-failure now reuses the same validation path.
- Fixed direct collection `acm_restore_info` module use so passive Restore selection now defaults to the documented fail-closed contract requiring `spec.syncRestoreWithNewBackups=true`. The conventional-name fallback remains available only as an explicit opt-in.
- Fixed Python post-activation klusterlet probing so client construction failures, non-404 managed-cluster secret API errors, transport errors, and unexpected per-cluster probe exceptions fail closed instead of being reported as non-fatal skips.
- Fixed Python and collection klusterlet remediation to patch an existing `bootstrap-hub-kubeconfig` secret instead of deleting it before re-creating it. Managed-cluster RBAC now requires `secrets` `patch` instead of `delete`.
- Fixed collection preflight reports and checkpoint operation identities so they no longer persist kubeconfig paths. Reports and checkpoints retain hub context plus live cluster UID, and existing schema 2.0 checkpoints with legacy kubeconfig identity fields are normalized on resume.
- Fixed Python CLI Argo CD resume-only identity validation so state files with stored hub cluster UIDs fail closed when a live hub UID changes or cannot be read.
- Fixed `klusterlet` fail-closed behavior. Initial Python worker timeouts now fail post-activation. Collection probe check mode avoids live client construction. Collection probe API/client exceptions are now reported as failed probe results instead of skipped checks.
- Fixed the collection full switchover playbook to reject `restore_only=true` before any phase roles run, and tightened restore-only input validation so primary hub kubeconfig data is rejected with primary context data.
- Fixed collection preflight RBAC to fail closed on HTTP 401 during Argo CD CRD discovery, matching the Python CLI. Previously, 401 was treated the same as 403 (deferred), which could hide expired or invalid kubeconfig credentials.
- Fixed collection `find_argocd_pause_blockers` to check ApplicationSet ownership before autosync state, matching the Python fix. ApplicationSet-managed ACM apps are now always blocked regardless of current autosync state.
- Hardened Python CLI and Ansible collection report artifact writes to reject symlinked artifact destinations that escape the controller workspace and to route optional collection summaries through the shared artifact writer.
- Added least-privilege deny checks to live RBAC certification so over-permissioned service accounts fail certification instead of passing solely on required allow checks.
- Tightened decommission safety checks so ClusterDeployment matching considers additional explicit cluster identifiers, fails closed for plausible unverified relationships, requires explicit collection primary hub inputs, and keeps decommission RBAC bootstrap filtering label-positive.
- Tightened Python and collection decommission safety checks to fail closed before non-local ManagedCluster deletion when the Hive ClusterDeployment API/CRD is missing.
- Fixed collection passive activation waiting so a stale pre-activation Velero managed-clusters restore signal remains a retryable pending state instead of failing before the ACM controller publishes the new restore name.
- Fixed collection full-restore activation parity so the ACM Restore terminal phase is followed by ManagedCluster presence checks instead of waiting for a Velero managed-clusters Restore.
- Preflight now validates the synced Backups activation would select on the secondary hub in both form factors. It reports ineligible Backups before primary preparation, and activation explains how to recover if it refuses the Backup set (#634).
- Collection preflight now reads the secondary hub's Velero Backups again after it waits for in-progress
  primary Backups, and judges activation Backup eligibility on that read, as Python preflight does. Before,
  it judged the inventory read before the wait, so a Backup generation that synced to the secondary hub
  during the wait could pass preflight and be refused at activation, after primary preparation. The
  shared migration-evidence vectors now pin the full-restore preflight eligibility check, including its
  `mixed_backup_generation` refusal, for both form factors. Refs
  [#680](https://github.com/tomazb/rh-acm-switchover/issues/680).

- Tightened Python passive Restore parity so preflight and activation require a sync-enabled passive Restore (`spec.syncRestoreWithNewBackups=true`) and only exact `ManagedCluster <name> already available` `FinishedWithErrors` messages are treated as benign.
- Fixed post-remediation klusterlet rechecks so Python and collection workflows wait for hub kubeconfig secret convergence before failing persistent wrong-hub results.
- Replaced one-shot Thanos compactor scale-down checks with bounded polling, re-raised post-activation programming errors, and avoided global kubeconfig fallback/config mutation in Python client setup.
- Fixed collection parity gaps for activation resume, passive Restore fallback, primary prep Observability gating, RBAC observability permission skipping, and validate-mode checkpoint preflight execution.
- Hardened generated `kubeconfig` writes for Bash RBAC setup and merged `kubeconfig` generation. Output parent directories are now created with owner-only permissions, and token-bearing files are written under `umask 077`.
- Fixed release validation helper behavior so required scenarios fail closed on `not_applicable`, dirty certification runs fail fast unless `--allow-dirty` is explicit, configured release metadata files are validated against `release.expected_version`, and emitted manifests/recovery artifacts now reflect live git and release-metadata state instead of hardcoded placeholders.
- Fixed release validation artifact handling so static gates and stream adapters route captured stdout/stderr through the shared redaction audit, live discovery subprocess failures surface explicitly instead of degrading to empty fingerprints, and paused backup schedules no longer misclassify passive hubs as primary during baseline discovery.
- Fixed Ansible collection activation role so `activation_method: restore` (Option B) can resume after `restore-acm-passive-sync` was deleted and `restore-acm-activate` was already created. The precheck in `verify_passive_sync.yml` no longer fails with "no passive Restore" in this valid resume state; it now detects the lone-activation-restore condition, skips the passive-sync assertion, and publishes the activation Restore as the selection so the planner returns `action: none` without re-creating it. Python CLI already handled this case.
- Hardened bash completion context caching and candidate matching in `completions/` by using user-private (`0700`) cache directories, per-`KUBECONFIG` cache keys, `mktemp` staging, ownership/symlink checks with direct uncached fallback, and literal prefix matching.
- `tests/test_rbac_integration.py` now fails, instead of skipping, when a committed RBAC manifest it
  checks is missing (the Helm chart directory and its `clusterrole.yaml`, `_helpers.tpl` and
  `namespace.yaml` templates, and `deploy/rbac/role.yaml` and `deploy/rbac/clusterrole.yaml`), so
  a deleted or renamed manifest can no longer turn those checks green. A guardrail in
  `tests/test_ci_guardrails.py` parses the file and fails on any `pytest.skip` other than the local
  no-`helm` skip, and on any `skipif`, `importorskip` or `xfail` (#268 item 3).
- The Helm render tests in `tests/test_rbac_integration.py` can no longer stop running silently in
  hosted CI. Both root test jobs in `ci-cd.yml` now install Helm `v4.3.2` from `get.helm.sh` with a
  SHA-256 check before the tests, and their test steps set `ACM_SWITCHOVER_REQUIRE_HELM=1`, with
  which a missing `helm` binary fails those tests instead of skipping them; without it (local runs)
  they still skip with a reason. `tests/test_ci_guardrails.py` fails if a root job loses the pinned,
  checksum-checked install step, if a test step loses the variable or a `run:` script sets it, or if
  the tests stop honouring it (#268 item 4).

### Removed

- **Breaking (collection module interface): the BackupSchedule delete-to-pause path is gone (Python +
  Collection).** The `acm_backup_schedule` module no longer returns `action: delete` or
  `mode: delete` (`mode` is always `pause`), and it fails with "has no BackupSchedule spec.paused
  support and is not a supported version; no BackupSchedule operation is planned." for an
  `acm_version` below 2.12, with no `operation` returned. `primary_prep` loses the delete block and
  its restore-on-failure rescue. The CLI no longer deletes a BackupSchedule to pause it: primary
  preparation and finalization refuse a version below 2.12 with `SwitchoverError` before any
  BackupSchedule read or write, where they previously deleted it (pause) or skipped it ("handled via
  restore"). Preflight already refuses ACM 2.11, so a supported run never reached that path. The same
  check comes first on the path that recreates the saved schedule on a hub without a BackupSchedule:
  there too, the CLI and the collection refuse a version below 2.12, or one that does not parse,
  before any BackupSchedule write. Refs
  [#422](https://github.com/tomazb/rh-acm-switchover/issues/422).

- **Breaking: Python 3.10 is no longer supported by the Python CLI.** Python 3.10 reached end of
  life on 2026-10-01. `setup.cfg` now declares `python_requires = >=3.11`, mypy targets 3.11, and
  the root test matrix no longer runs 3.10. RHEL 8 and 9 ship Python 3.11 and 3.12 in AppStream.
  Refs [#427](https://github.com/tomazb/rh-acm-switchover/issues/427).

- **Removed unsupported `deploy/kustomize/` manifests and `quick-start.sh` wizard (#467, #474).**
  `deploy/kustomize/` failed Kustomize load-restrictor and multi-namespace Role ID validation and
  `quick-start.sh` predated required 2.0 CLI flags; both and their active documentation/remediation
  references have been removed. Use `deploy/rbac/`, the Helm chart (`deploy/helm/acm-switchover-rbac/`),
  ACM Policies (`deploy/acm-policies/`), or the collection `rbac_bootstrap` playbook for RBAC deployment,
  and invoke `acm_switchover.py` or collection playbooks directly.

- The collection operator variable `acm_switchover_operation.allow_conventional_passive_restore_fallback`
  is no longer read anywhere: preflight and activation require a sync-enabled passive Restore, as
  the Python CLI does. The `acm_restore_info` module option `allow_conventional_name_fallback` is
  unchanged.

- Removed the deprecated `scripts/argocd-manage.sh` and its `.state/argocd-pause-state.json`
  register (with `tests/test_argocd_manage_script.py`). Use `acm_switchover.py --argocd-resume-only`
  or the `argocd_manage` collection role; each form factor keeps exactly one pause register
  (ADR-0001, #207).
- Removed the production-dead `build_pause_patch()` helper from the collection `module_utils/argocd.py`
  and the unit tests certifying its unshipped patch shape; parity tests now guard the shipped
  `pause.yml`/`resume.yml` task YAML directly.
- Removed the deprecated `modules/preflight_validators.py` compatibility shim (past its announced 2026-06-30 removal date) and its backward-compatibility test. Downstream code importing `modules.preflight_validators` now raises `ModuleNotFoundError`; import validators directly from `modules.preflight` instead.
- Removed the deprecated bash E2E scripts `tests/e2e/quick_start_e2e.sh`,
  `tests/e2e/e2e_test_orchestrator.sh` and `tests/e2e/phase_monitor.sh`, as announced for 2.0.
  Run E2E tests with pytest (`pytest -m e2e tests/e2e/`). The real-time resource poller
  (`phase_monitor.sh`, also started by the Bash orchestrator) is gone with no pytest replacement in
  2.0: the pytest workflow records cycle and phase metrics only and raises no alerts; wiring the
  monitor in is tracked in #610. `tests/e2e/MIGRATION.md` maps each old invocation to its pytest
  equivalent, and `tests/e2e/e2e_analyzer.py` remains for the report workflow (#268 item 8).

## [1.7.10] - 2026-05-12

### Added

- Added a release certification framework with static gates, lab readiness, baseline snapshots, Python/Ansible/Bash stream adapters, runtime parity comparison, final baseline checks, summary generation, and durable release artifacts.
- Added release parity guardrails for switchover, restore-only, decommission, RBAC/bootstrap, checkpoint, and report artifacts so shared production contracts are checked before certification.
- Added bounded-concurrency Ansible klusterlet probe and remediation modules with per-cluster structured results, 10-worker defaults, request timeouts, worker future timeouts, and optional strict remediation failure behavior.

### Changed

- Public interface: omitted `min_managed_clusters` now derives expected non-local ManagedCluster names/count from preflight in both the Python CLI and Ansible collection; explicit `0` still allows an empty hub, and restore-only pins the expectation to `0`.
- Public interface: Observability verification is blocking by default when Observability checks are enabled. Thanos scale-down, post-activation Observability scale-up/readiness/restart checks, and old-hub Observability termination must succeed unless `--skip-observability-checks` or `acm_switchover_features.skip_observability_checks` is set.
- Public interface: post-activation klusterlet remediation is stricter in both implementations. Wrong-hub klusterlets are re-checked after remediation and fail the workflow if remediation failed or the klusterlet still points at the wrong hub; missing managed-cluster kubeconfigs remain explicit non-fatal skips when ManagedCluster readiness is healthy.
- Local `run_tests.sh` now excludes the release validation framework by default; run `python -m pytest tests/release -q` for framework tests and supply `--release-profile` for live release certification.
- GitHub Actions workflows now use Node 24-backed `actions/checkout@v6` and `actions/setup-python@v6`, and MyPy checks cover Ansible collection plugins/tests with explicit package bases.
- Refreshed collection migration, artifact, variable reference, RBAC, and operator usage docs for checkpoint, validate/dry-run, safe-path, RBAC bootstrap, timeout, report artifact, and klusterlet concurrency interfaces.

### Fixed

- Bounded Python Kubernetes API read/list/create/patch/scale/log requests with explicit per-call timeouts, capped generic polling sleeps to the remaining timeout budget, and replaced BackupSchedule collision repair's fixed delete sleep with bounded deletion polling.
- Bounded collection klusterlet probe/remediation Kubernetes requests and worker futures so stalled managed-cluster API calls produce failed worker results instead of hanging indefinitely.
- Hardened Python CLI and Ansible collection Argo CD management to fail closed for unsafe auto-sync cases, including ApplicationSet-managed child Applications, empty or stale `status.resources`, and Applications that still have auto-sync after pause verification.
- Updated Python and collection RBAC validation/bootstrap manifests to include `MultiClusterObservability` delete permission for normal old-hub finalization when observability is detected, while keeping `ManagedCluster` and `MultiClusterHub` teardown deletes in the opt-in decommission extension.
- Hardened Python and collection decommission to fail closed before non-local `ManagedCluster` deletion when matching Hive `ClusterDeployment` resources are unsafe or cannot be verified.
- Fixed collection preflight, primary prep, finalization, checkpoint resume, validation, report writing, activation, and decommission paths to preserve Python CLI parity and fail before unsafe mutation.
- Fixed Python phase orchestration to fail instead of reporting completion when a successful handler leaves state in an unexpected phase.

### Removed

- None.

## [1.7.9] - 2026-05-05

### Fixed

- Collection activation now re-reads live Restore resources at activation time, ignores stale preflight Restore facts, fails before mutation when the selected passive Restore is not ready, and includes Restore `resourceVersion` in activation patches when available.

## [1.7.8] - 2026-05-04

### Added

- Added Python CLI `--report-dir` support for schema-versioned JSON artifacts (`preflight-report.json`, `switchover-report.json`, `restore-only-report.json`, and `decommission-report.json`) aligned with collection report fields.

### Changed

- Collection decommission now defaults `has_observability` to `auto`, discovers the observability namespace, and uses the effective value for RBAC checks and deletion tasks while preserving explicit `true`/`false` overrides.
- Collection preflight now enforces exact ACM version equality, waits for in-progress Velero backups, validates the latest backup phase, and fails when joined clusters are not covered by a completed managed-clusters backup.
- Collection discovery remains dual-supported as classification and bridge guidance; full live context enumeration remains the supported `scripts/discover-hub.sh` bridge.

### Fixed

- Aligned collection decommission, activation, finalization, post-activation, preflight, RBAC, and Thanos-selector behavior with the Python CLI parity contract.
- Hardened collection RBAC validation to fail closed on malformed access-review responses and aligned bootstrap manifests with namespaced `MultiClusterHub` decommission permissions.
- Fixed Python RBAC SelfSubjectAccessReview construction for Kubernetes subresources such as `statefulsets/scale`.
- Fixed Python full-restore `--min-managed-clusters` enforcement so the threshold is checked after restore completion.
- Added collection BackupSchedule collision repair and normal-mode missing-schedule fail-fast behavior to match Python finalization safety.
- Preserved collection Argo CD pause `run_id` across resume-on-failure retry paths so retries do not strand applications under an older pause marker.

## [1.7.7] - 2026-04-30

### Added

- Added a pytest-native release validation framework for profile-driven ACM switchover certification across Python, Ansible, and Bash surfaces.

### Changed

- Local `run_tests.sh` now separates strict and advisory quality gates with `STRICT_QUALITY=1`, while keeping formatter checks scoped to tracked source trees.
- CI now skips E2E tests in the root unit-test job, syntax-checks `restore_only.yml`, and runs collection integration and scenario tests in the collection foundation workflow.

### Fixed

- Passive-sync preflight now treats `Restore` phase `Unknown` as not activation-ready in both Python and collection paths, with explicit wait guidance.
- Python klusterlet remediation now fails visibly on bootstrap secret create errors and secret visibility timeouts instead of restarting agents after a failed re-import.
- Python and collection BackupSchedule planning now fail fast when multiple `BackupSchedule` resources are present instead of choosing an arbitrary first item.
- Collection input validation now reports missing required kubeconfig paths, and `acm_rbac_validate` converts invalid role combinations to Ansible `fail_json` responses.
- Collection summary-path and BackupSchedule version handling now use the safe-path validator for optional Argo CD test summaries and fail on missing MCH versions instead of assuming ACM 2.12 behavior.
- CI version display checks now use runtime package metadata rather than a stale hard-coded version grep.

## [1.7.6] - 2026-04-27

### Fixed

- **Dry-run state safety**: Python full switchover and restore-only dry-runs now restore the complete pre-run state after rehearsal, collection checkpoints no longer persist pass/fail/reset transitions in dry-run mode, and Argo CD live resume patches are guarded against dry-run execution.
- **Resume and dry-run safety regressions**: Python Argo CD resume-on-failure now rewinds retries to re-run the pause step, and the collection restores passive Restore fallback parity, checkpoint activation rediscovery, benign `FinishedWithErrors` handling, and dry-run guards around live Argo CD, auto-import, ManagedCluster, and post-activation mutations.
- **Collection artifact and decommission summaries**: Report artifact paths now allow new directories below an existing allowed ancestor, and decommission now honors the shared `summary_path` summary-output variable while retaining the legacy prefixed variable.
- **RBAC kubeconfig generation**: Service-account kubeconfig generators now fail fast when cluster `certificate-authority-data` cannot be read instead of emitting an invalid kubeconfig with an empty CA field.
- **Review regression hardening**: Finalization now honors skipped observability before deleting old-hub `MultiClusterObservability`, RBAC validators require namespace `list` for preflight discovery, and collection RBAC bootstrap now generates durable service-account kubeconfigs and validates the bootstrapped service account rather than the admin credential.
- **Collection review regressions**: Fixed collection finalization debug/runtime failures, preserved restore-only backup verification skips, made Argo CD pause patches actually remove automated sync, paused Argo CD before primary_prep ACM mutations, and excluded `local-cluster` from managed-cluster readiness accounting.
- **Ansible finalization old-hub read safety**: Collection finalization now fails closed when unexpected old-hub `MultiClusterObservability`, `ManagedCluster`, or `BackupSchedule` reads fail during finalization, while still treating absent MCO API resources as a no-op.
- **Argo CD resume-on-failure retry safety**: Python resume-on-failure now clears durable Argo CD pause state only after every recorded Application is restored or already resumed, and the collection resets the `primary_prep` checkpoint after best-effort resume so retries re-pause GitOps before continuing.
- **Validate-only FAILED-state preservation**: Python validate-only checkpoint restore now preserves durable error history, preventing transient preflight failures from changing the later retry phase.
- **Observatorium rollout readiness**: Python and collection post-activation checks now require updated, available, ready, current, and unavailable replica counters to confirm the new `observatorium-api` ReplicaSet has rolled out before reporting ready.
- **Collection checkpoint reset**: The `checkpoint_phase` action plugin now supports `status: reset` to remove a phase from `completed_phases` without appending an error.

## [1.7.3] - 2026-04-23

### Added

- **ArgoCD resume-on-failure**: New `--argocd-resume-on-failure` CLI flag (Python) and `acm_switchover_features.argocd.resume_on_failure` variable (Ansible) to attempt best-effort resume of paused ArgoCD Applications when a switchover fails. Prevents apps from being left indefinitely paused after failures. Resume errors are logged but do not compound the original failure.
- **Ansible activation**: Auto-import strategy management (`manage_auto_import.yml` / `reset_auto_import.yml`) — disables auto-import before activation and re-enables afterward, matching Python CLI behavior (ACM 2.14+)
- **Ansible post_activation**: Klusterlet auto-remediation (`fix_klusterlet.yml`) — automatically patches degraded klusterlet agents after switchover, matching Python CLI behavior
- **Support-surface guardrails**: Added completion parity tests and documentation regression checks to catch stale shell completions, incomplete completion installs, and active operator docs that drift back to deprecated Argo CD guidance.
- **Controller-side safe-path module**: Added `acm_safe_path_validate` to apply the collection safe-path policy before playbooks read local files such as persisted checkpoints.

### Fixed

- **Runbook-aligned secondary observability handling**: Python finalization and collection finalization now delete `MultiClusterObservability` automatically when the old hub is kept as `secondary`; old-hub verification no longer scales observability workloads to zero, and the legacy `--disable-observability-on-secondary` switch is now a deprecated compatibility flag.
- **Python post-activation observability rollout gate**: Restart verification for `observatorium-api` now waits for the full Deployment rollout (`readyReplicas >= spec.replicas`) instead of accepting a single ready pod on HA deployments.
- **Python old-hub passive restore recreation**: Finalization now always deletes and recreates `restore-acm-passive-sync` on the old hub so stale controller state cannot leave failback with an unusable passive-sync restore.
- **Ansible report artifact path validation**: Collection report writes now enforce the shared safe-path policy for `preflight-report.json`, `switchover-report.json`, and `restore-only-report.json`, preventing unsafe `report_dir` values from creating controller-side artifacts after validation failures.
- **Collection RBAC parity**: Collection preflight RBAC validation now mirrors Python hub validation more closely. It derives Argo CD RBAC mode from `skip_gitops_check` / `argocd.manage`, distinguishes `applications.argoproj.io` absence from vanilla/operator installs, stops requiring managed-cluster `open-cluster-management-agent` permissions during hub preflight, and now rejects `validator` + decommission combinations consistently in both `acm_rbac_validate` and `rbac_bootstrap`.
- **Bash argument parsing**: `preflight-check.sh`, `postflight-check.sh`, and `discover-hub.sh` now reject missing option values with a clear invalid-arguments error instead of crashing under `set -u`.
- **Python auto-import management**: `activation.py` now fails closed when explicit `--manage-auto-import-strategy` updates cannot be read or patched, while detect-only mode remains warning-only.
- **Collection metadata drift**: Bumped collection version to `1.7.1` and aligned role metadata licenses to `MIT` to match the repository license and release version.
- **Ansible ArgoCD namespace parity**: Collection ArgoCD filtering now treats `open-cluster-management-*` sub-namespaces as ACM-managed, matching the Python and Bash implementations.
- **Ansible path validation parity**: Collection `validate_safe_path()` now resolves symlinks, rejects absolute paths with missing parent directories, and allows only `/tmp`, `/var`, workspace, and home-rooted absolute paths.
- **Checkpoint phase validation**: `checkpoint_phase` now rejects unknown phase names instead of silently persisting invalid checkpoint state.
- **Finalization and test-playbook cleanup**: Finalization now uses the shared backup schedule default name in fallback errors, phase error recording uses `Phase.*.value`, and `argocd_manage_test.yml` only writes summary output when `summary_path` is supplied.

- **Python CLI getattr defaults**: Fixed wrong `getattr` fallback (`True` → `False`) for `manage_auto_import_strategy` in activation and finalization phase runners. While argparse always sets the attribute making the fallback unreachable, the semantic intent was wrong and created latent risk.
- **Constants parity test**: Added explicit contract map test (`tests/test_constants_parity.py`) covering ~18 shared constants between `lib/constants.py` and Ansible `module_utils/constants.py` to detect drift. Previously only `ACM_KINDS` and `ACM_NAMESPACES` had parity coverage.
- **CI workflow env var**: Fixed `ANSIBLE_COLLECTIONS_PATH` in GitHub Actions workflow — `${{ env.HOME }}` doesn't resolve system env vars in `env:` blocks; moved to shell `$HOME` in `run:` block.
- **Integration test Path.cwd()**: Replaced fragile `Path.cwd()` with `_find_repo_root()` helper that walks upward from `__file__` to find `.git`, so integration tests work from any directory.
- **Integration test subprocess timeout**: Added `timeout=300` to all `subprocess.run()` calls in integration conftest to prevent stuck `ansible-playbook` processes from hanging CI.
- **Collection validate_safe_path**: Added absolute path validation with allowed prefixes (`/tmp/`, `/var/`, home dir), matching the Python CLI's `validate_safe_filesystem_path` approach. Previously `/etc/passwd` passed validation.
- **Post-activation zero-pods**: Added explicit `expected_count` to all `wait_for_pods_ready()` callers in post-activation observability scale-up, using actual target replica counts from `scaled_components` instead of relying on zero-pods-is-ready semantics.
- **E2E stale flag references**: Removed all E2E test references to `--argocd-resume-after-switchover` (removed flag). Phase 8 now tests the recommended workflow: `--argocd-manage` + separate `--argocd-resume-only`.
- **Ansible ArgoCD resume safety**: `resume.yml` now requires a non-empty `run_id` before resuming any Applications. Previously, an empty `run_id` acted as a wildcard that would unpause all Applications carrying the pause annotation — including those paused by other switchover runs or maintenance windows.
- **Ansible ArgoCD discovery safety**: `discover.yml` rescue block now distinguishes CRD-absent errors from other failures (RBAC denial, transient API errors). Only a missing Application CRD is treated as "Argo CD not installed"; other errors fail the play so GitOps protection is not silently skipped.
- **Ansible checkpoint path hardening**: `checkpoint_phase` now validates `checkpoint.path` before any controller-side read/write, preflight validates inputs before entering checkpointed execution, and standalone `argocd_resume.yml` validates the checkpoint path before `stat`/`slurp`.
- **Ansible input validation**: `validate_operation_inputs()` now validates enum values for `method` (passive/full), `old_hub_action` (secondary/decommission/none), and `activation_method` (patch/restore). Previously, typos like `method: pasive` passed preflight and only failed during activation after primary_prep had already paused backups.
- **Ansible restore_only playbook**: `restore_only.yml` now pins `restore_only: true`, `method: full`, `old_hub_action: none` via `pre_tasks`, preventing role defaults from silently overriding restore-only semantics.
- **Ansible preflight/activation alignment**: Preflight passive restore validation now uses `acm_restore_info` module (checking `sync_enabled_count`) instead of raw restore count, matching activation's filter logic. Previously, preflight could pass with non-sync restores that activation would reject.
- **Passive restore stale-activation guard**: `verify_passive_sync.yml` now requires `sync_enabled_count > 0`, so a leftover `restore-acm-activate` no longer satisfies the passive switchover prerequisite when no sync-enabled passive restore exists.
- **Restore-only backup validation**: Python preflight now validates backup presence on the secondary hub in `--restore-only` mode, and the collection now discovers and checks secondary backup artifacts before allowing restore-only activation. Previously, a reachable BackupStorageLocation with an empty or wrong bucket could still pass validate-only.
- **Argo CD resume recovery**: `--argocd-resume-only` no longer requires a dummy `--primary-context` after restore-only runs, collection activation resume now honors `activation_method: restore`, the collection persists the generated Argo CD `run_id` into report/checkpoint data, and `argocd_resume.yml` now reloads `operational_data.argocd_run_id` from the checkpoint before standalone resume.
- **Ansible post-activation polling**: Rewrote `verify_managed_clusters.yml` polling `until` clause to use totality model (all clusters both Available AND Joined) matching the Python CLI. Additionally added a top-level `resources.length > 0` guard so an empty resource list (no ManagedClusters discovered yet) keeps the loop polling instead of trivially satisfying `0 == 0` totality, which was the remaining short-circuit after the initial fix.
- **Ansible klusterlet re-verification**: After klusterlet remediation in `verify_klusterlet.yml`, the role now re-runs `verify_managed_clusters.yml` to refresh the cluster status snapshot. Previously, a successful fix still left the playbook using the stale pre-remediation result, causing false failures.
- **Ansible auto-import reset timing**: Moved `reset_auto_import.yml` from activation to finalization, matching Python CLI behavior (`modules/finalization.py`). The reset now runs after `cleanup_auto_import_annotations.yml` in post_activation closes the mutation window, so ManagedClusters retrying import during post_activation benefit from the `ImportAndSync` strategy throughout.
- **Ansible negative threshold validation**: `validate_operation_inputs()` now rejects `min_managed_clusters < 0`. The `acm_cluster_verify` module also guards against negative values as defense-in-depth. Previously, negative thresholds silently disabled the cluster readiness safeguard.
- **Ansible ArgoCD resume**: `discover.yml` no longer generates a fresh `run_id` in resume mode, allowing the safety fallback in `resume.yml` to resume all paused applications when no explicit `run_id` is provided.
- **Python finalization**: `--restore-only` finalization now treats a missing `BackupSchedule` as expected, warning instead of failing backup enable/continuity/integrity checks until operators create a new schedule manually.
- **Python activation**: restore wait no longer treats the non-existent `FailedWithErrors` phase as terminal failure; real ACM terminal failures remain unchanged.
- **Python state handling**: `StateManager` now exposes retry-baseline accessors so resume logic no longer reaches into private state internals.
- **Python kube client**: `wait_for_pods_ready()` now treats zero pods as ready when no explicit `expected_count` is required, avoiding false hangs on empty namespaces.
- **Python RBAC**: namespace permission maps now use centralized namespace constants instead of duplicated literals.
- **Bash security**: `generate-merged-kubeconfig.sh` now writes merged kubeconfig output with owner-only permissions.
- **Completion parity**: Refreshed bash completions for `acm_switchover.py`, `check_rbac.py`, pre/postflight helpers, and kubeconfig generators; added the missing `generate-merged-kubeconfig.sh` completion and tightened `install-completions.sh` verification to cover the shipped completion set.
- **Stale support docs**: Refreshed contributor, test, docs-index, and Kustomize deployment docs to match the current Python CLI, Ansible collection, and RBAC extension layout.
- **Deprecated Argo CD guidance**: The protected runbook and synced preflight skill no longer present `scripts/argocd-manage.sh` as an active operator workflow, steering operators to the supported Python and Ansible paths instead.
- **Ansible safety defaults**: destructive roles now fall back to `dry_run` when `acm_switchover_execution.mode` is missing instead of evaluating as live execution.
- **Ansible activation**: immediate-import task failures are no longer swallowed; patch errors now fail the phase visibly.
- **Ansible backup continuity**: primary prep now persists full `BackupSchedule` state so finalization can recreate a missing schedule, including ACM 2.11 delete/recreate paths.
- **Ansible finalization**: restore-only runs now skip backup verification cleanly when no `BackupSchedule` exists yet instead of failing.
- **Ansible preflight**: kubeconfig reachability now uses a direct API probe instead of depending on `MultiClusterHub` discovery, preflight now warns or fails on kubeconfig token expiry via static auth inspection, and it enforces `useManagedServiceAccount`, `preserveOnDelete`, OADP/Velero presence, DPA `Reconciled=True`, and joined clusters imported after the latest managed-clusters backup.
- **Ansible old-hub handling**: `primary_prep` now adds real `disable-auto-import` annotations before activation, and finalization now wires `disable_observability_on_secondary` / old-hub verification into concrete task files.

- **Python error handling**: Replace redundant `except (ApiException, Exception)` with `except Exception` in best-effort paths in `post_activation.py` (C1)
- **Python not-found detection**: Fix string-based `"not found" in str(e).lower()` check in `_restart_observatorium_api` — now uses `e.status == 404` (C2). Previously `ApiException(status=404)` without a reason was incorrectly re-raised; `ApiException(status=403)` with "not found" in reason text was incorrectly swallowed.
- **Python asserts replaced**: Remove dead `assert` statements in `activation.py`, `finalization.py`, and `post_activation.py`. In `finalization.py`, two asserts protecting `_scale_down_old_hub_observability` and `_wait_for_observability_scale_down` are replaced with `raise FatalError(...)` for explicit diagnostics (C3).
- **Restore-only noop banner**: `_log_completed_noop()` now accepts `operation_label` parameter; restore-only reruns now log `RESTORE ALREADY COMPLETED` instead of `SWITCHOVER ALREADY COMPLETED` (L1).
- **Preflight temp file cleanup**: Add `trap 'rm -f "${IN_PROGRESS_ERR_FILE:-}"' EXIT` after `mktemp` in `preflight-check.sh` to ensure cleanup on unexpected exit.

### Changed

- **`scripts/setup-rbac.sh` deprecation warning**: Script now emits a runtime `WARNING` to stderr pointing operators to `playbooks/rbac_bootstrap.yml`.
- **`scripts/README.md` version refresh**: Example output in README now shows current script version (`v1.7.0`) instead of stale `v1.5.3`.
- **`lib/argocd.py` comment**: Updated annotation key comment to reference the Ansible `argocd_manage` role instead of the deprecated `scripts/argocd-manage.sh`.
- **`postflight-check.sh` variable rename**: `BACKUP_SCHEDULE_ENABLED` renamed to `BACKUP_SCHEDULE_PAUSED` to accurately reflect that it stores the `spec.paused` field value.
- **pytest filterwarnings**: Added `ignore::DeprecationWarning:modules.preflight_validators` in `setup.cfg` to suppress expected deprecation noise from the compatibility shim during test runs.

- **RBAC decommission rerun**: `validate_decommission_permissions` now succeeds when ACM namespace is already deleted — allows idempotent decommission reruns without false RBAC failures
- **Ansible ArgoCD primary resume guard**: `argocd_resume.yml` and `switchover.yml` rescue block now check kubeconfig/context are non-empty strings (not just `is defined`) — prevents `kubectl` errors when primary hub vars exist but are blank
- **dry_run_skip null-safety**: Decorator now skips (safe) instead of executing when intermediate attribute path is broken (e.g., `self.client` is None)
- **Ansible ArgoCD**: Fix hub hardcoding in `pause.yml`/`resume.yml` — now uses parameterized `_argocd_discover_hub` lookup matching `discover.yml` pattern (broken in restore-only mode)
- **Ansible ArgoCD**: Expand `ACM_KINDS` from 6 to 14 entries (matching Python) — Applications touching Policy, Placement, ManagedClusterSet, etc. were not detected
- **Ansible ArgoCD**: Fix empty `run_id` default causing blank `paused-by` annotations — now generates UUID when not provided
- **Ansible ArgoCD**: Add clobber guard to pause task — prevents overwriting `original-sync-policy` on retry
- **Ansible ArgoCD**: Pause/resume ArgoCD on both hubs during switchover (matching Python behavior)
- **Ansible finalization**: `handle_old_hub.yml` now uses delete+wait+create cycle instead of patch (`state: present, apply: true`) when setting up passive sync restore on old hub — matches Python `_setup_old_hub_as_secondary()` behavior and prevents stale status fields from blocking ACM backup controller re-processing

### Changed

- **Bash**: Deprecated `argocd-manage.sh` — use Python CLI (`--argocd-manage`) or Ansible collection (`argocd_manage` role) instead
- Removed unused `restore_only` parameter from `_resolve_state_file()` — dead code cleanup

### Removed

- **`--argocd-resume-after-switchover` flag removed** — automatic ArgoCD resume during finalization was problematic because it could fight with recent switchover changes before Git/desired state is updated. Operators must now resume explicitly with `--argocd-resume-only` (Python CLI) or `ansible-playbook tomazb.acm_switchover.argocd_resume` (Ansible) after updating Git repos/paths for the new hub.
- **Ansible `resume_after_switchover` variable removed** — `acm_switchover_features.argocd.resume_after_switchover` is no longer recognized; finalization emits an advisory message instead of auto-resuming.

### Fixed (Ansible ArgoCD)

- **Ansible ArgoCD resume**: Now checks `run_id` marker before resuming — only resumes apps paused by the same run, warns about apps paused by a different run

### Added

- Cross-form-factor parity tests for `ACM_KINDS` and `ACM_NAMESPACES` between Python and Ansible
- `has_applicationset_owner()` helper in Ansible `module_utils/argocd.py` for ApplicationSet detection
- Debug logging for empty `status.resources` in Python `find_acm_touching_apps`
- Patch divergence equivalence test (`build_pause_patch` vs Jinja logic)
- Integration test fixtures for restore-only and re-pause clobber scenarios
- **Ansible Collection restore-only support** — full `restore_only` mode for the Ansible collection (`tomazb.acm_switchover`):
  - New `restore_only.yml` playbook: preflight → ArgoCD pause (optional) → activation → post_activation → finalization
  - Validation rules in `validation.py` and `acm_input_validate.py`: forces method=full, old_hub_action=none, allows `argocd.manage`
  - Preflight guards: all primary-hub-only discovery and validation tasks are skipped in restore-only mode; secondary-only checks remain active
  - Finalization guards: old hub disposition and ArgoCD auto-resume are skipped
  - Role defaults: `restore_only: false` added to preflight, activation, and finalization roles
  - E2E vars: `restore-only.yml` and `restore-only-argocd.yml` for dry-run testing

### Changed

- **Python CLI: `--argocd-manage` now allowed with `--restore-only`** — pauses ACM-touching ArgoCD Applications on the secondary hub before restore activation, preventing ArgoCD from reverting restored resources. Operators must retarget git repos/paths then resume manually via `--argocd-resume-only`.

## [1.6.10] - 2026-04-13

### Added

- **Single-Hub Restore Mode (`--restore-only`)** — a new operational mode for restoring managed clusters from S3 backups onto a fresh ACM hub when the original hub is permanently unavailable (disaster recovery, decommissioned, or unreachable). Key capabilities:
  - Runs a reduced phase flow: `PREFLIGHT → ACTIVATION → POST_ACTIVATION → FINALIZATION` (skips `PRIMARY_PREP` entirely since there is no source hub connection)
  - Secondary-only preflight validates ACM version, OADP/Velero, BackupStorageLocation (BSL) connectivity, and required namespaces — without needing a primary hub connection
  - Creates a one-time full Restore from the latest S3 backup to import all managed clusters
  - Automatically enables BackupSchedule on the restored hub so it becomes the new primary
  - Compatible with `--dry-run` and `--validate-only` for safe pre-execution checks
  - Implies `--method full`; rejects incompatible flags (`--primary-context`, `--method passive`, `--old-hub-action`, `--decommission`, `--setup`, `--argocd-resume-only`)
  - New Claude SKILL (`.claude/skills/operations/restore-only.skill.md`) for interactive operator guidance
  - Updated README with usage examples and Mermaid flow diagram
  - Updated `discover-hub.sh` to suggest `--restore-only` when no secondary hub is detected
  - Updated `scripts/README.md` with restore-only workflow diagram and best practices

### Fixed

- **Restore-only RBAC preflight regression**: `--restore-only` no longer skips RBAC validation entirely; secondary hub write permissions (Restore, BackupSchedule, ManagedCluster) are now validated during preflight, so `--validate-only` catches missing permissions early instead of failing at activation.
- **Restore-only ArgoCD safety**: `--argocd-manage` is supported with `--restore-only` for pausing ACM-touching Applications. A restore-only-specific advisory warns when ACM-touching Argo CD Applications with auto-sync are detected on the target hub.
- Container release workflow now skips Quay publishing cleanly when `QUAY_USERNAME` / `QUAY_PASSWORD` secrets are absent and continues with GHCR-only publishing.
- Standalone decommission RBAC validation now checks the actual teardown permission surface, including namespaced MultiClusterHub and pod-read access, without requiring full switchover namespace permissions.

## [1.7.0] - 2026-04-10

### Added

- **`tomazb.acm_switchover` Ansible Collection** — full ACM hub switchover automation for `ansible-core` CLI and Ansible Automation Platform (AAP), with feature parity to the Python CLI.
- **Roles** (9): `preflight`, `primary_prep`, `activation`, `post_activation`, `finalization`, `decommission`, `argocd_manage`, `rbac_bootstrap`, `discovery` — each corresponding to a Python CLI phase module.
- **Playbooks** (7): `switchover.yml`, `preflight.yml`, `decommission.yml`, `rbac_bootstrap.yml`, `discovery.yml`, `argocd_resume.yml`, `argocd_manage_test.yml`.
- **Custom modules** (11): `acm_backup_schedule`, `acm_checkpoint`, `acm_cluster_verify`, `acm_discovery`, `acm_input_validate`, `acm_managedcluster_status`, `acm_preflight_report`, `acm_rbac_bootstrap`, `acm_rbac_validate`, `acm_restore_info`, `acm_argocd_filter`.
- **Checkpoint and resume**: `acm_checkpoint` module and action plugin provide phase-level idempotency; interrupted playbook runs resume from the last completed phase.
- **Structured preflight report**: `acm_preflight_report` module writes a go/no-go preflight report to disk.
- **Argo CD management**: `argocd_manage` role and `argocd_resume.yml` playbook detect and pause/resume Argo CD auto-sync during switchover.
- **RBAC bootstrap**: `rbac_bootstrap` role and playbook automate service account, ClusterRole, and kubeconfig creation for both hubs.
- **Discovery playbook**: standalone resource discovery across both hubs without running switchover phases.

### Fixed

- **Preflight**: namespace discovery added; Hive CRD and ManagedClusterBackup checks downgraded from required to advisory.
- **Preflight**: validate mode now stops after preflight without continuing into switchover phases.
- **Activation**: passive restore wait now accepts `Finished` and `Completed` as terminal success phases (matches ACM 2.14 behavior).
- **Activation**: default guard added for `activation_method` in the immediate-import path to prevent task failure on undefined variable.
- **Activation**: Velero restore wait result guarded against tasks skipped in dry-run mode.
- **Finalization**: old hub restore patched to passive mode in-place instead of delete-and-recreate, avoiding MCH reconciliation race.
- **Finalization**: stale active restore on old hub reset to passive before finalization proceeds.
- **Finalization**: MCH refresh task guarded with `is not defined` check to prevent redundant re-discovery.
- **Post-activation**: cluster readiness check retries with backoff instead of failing on a single probe.
- **Post-activation**: pre-pause inserted before cluster verification to clear stale Velero data from the previous restore.
- **RBAC**: `namespaces:list` added to operator and validator ClusterRoles (required for namespace-scoped resource enumeration).
- **Reports**: `report_dir` and `summary_path` resolved to absolute paths relative to the invocation working directory.
- **Argo CD**: mode routing and hub-context corrected in `argocd_manage` role.
- **Input validation**: kubeconfig paths with leading `~/` are now accepted.
- **Checkpoint**: corrupted checkpoint files, disk-full errors, and unknown status values handled gracefully.
- **BackupSchedule module**: malformed ACM version strings now produce a clear error instead of a raw exception.
- **Preflight report module**: I/O errors during report write produce `fail_json` instead of an unhandled exception.
- **Restore info module**: diagnostic counts returned when no passive sync restore is found.
- **License**: collection module headers and `galaxy.yml` aligned to MIT.

## [1.6.3] - 2026-04-07

### Changed

- Dropped Python 3.9 support; Python 3.10 is now the minimum supported version.
- Removed the Python 3.9 CI lane and updated support/install documentation to reflect Python 3.10+ and the current Python 3.12 container runtime.

### Fixed

- Container runtime image now installs `curl-minimal` instead of `curl`, avoiding the `curl` vs `curl-minimal` package conflict on `ubi-minimal`
- Raised dependency floors for `black`, `pyasn1`, `pygments`, and `requests` to exclude versions flagged by `pip-audit`

## [1.6.2] - 2026-04-07

### Fixed

- `--argocd-resume-only` now reuses the reversed default state file when swapped contexts match exactly one existing state file
- Retried phase failures now record a fresh wrapper error when no new same-attempt phase error was added
- `FinishedWithErrors` restore phase now treated as success when all messages indicate managed clusters are "already available" (expected for consecutive switchovers)
- Bandit now uses a repo-level `.bandit` config in CI/local tooling, avoiding `.venv` scan noise and malformed `# nosec` warning output

## [1.6.1] - 2026-04-05

### Fixed

- Dry-run no longer marks `reset_auto_import_strategy` step as completed, preventing broken resume
- Secondary MCO preflight check no longer uses incorrect namespace flag for cluster-scoped resource
- ArgoCD CRD probe distinguishes indeterminate errors (403/timeout) from "not found", returning `unknown` install type
- `argocd-manage.sh` CRD probe uses `run_json_query` to properly handle auth/network errors
- Backup integrity verification uses `_list_acm_owned_velero_backups()` helper for consistent error handling

### Changed

- `setup-rbac.sh` hash function falls back to `shasum` when `sha256sum` is unavailable
- Install docs now include namespace creation before service account setup
- CHANGELOG compare links added for v1.5.14–v1.6.0

## [1.6.0] - 2026-04-04

### Changed

- ArgoCD deep-dive detection now runs automatically during preflight when Applications CRD is found on either hub
- Read-only ArgoCD RBAC permissions are validated automatically when CRD is detected
- Advisory warning shown when ACM-touching Applications with auto-sync are detected without `--argocd-manage`
- Bash preflight and postflight scripts auto-detect ArgoCD CRD presence

### Removed

- `--argocd-check` CLI flag (Python tool and bash scripts) — replaced by automatic detection

### Fixed

- **Full restore fails when passive-sync restore is active**: `_create_full_restore()` now deletes any existing passive-sync Restore resource before creating the full restore, preventing ACM from rejecting the new restore with "FinishedWithErrors" because only one active Restore is allowed at a time.
- **Context name validation rejects `@` character**: The `InputValidator` context name pattern now allows `@`, which is valid in Kubernetes context names and used by `--setup`-generated service account kubeconfigs (e.g., `mgmt1_abc123-validator@mgmt1-cluster`).

## [1.5.16] - 2026-04-02

### Fixed

- **ManagedCluster cleanup patching**: Post-activation disable-auto-import cleanup now calls `KubeClient.patch_custom_resource()` with the supported `patch=` keyword, so stale annotations are actually removed instead of failing behind a swallowed `TypeError`.
- **Argo CD pause retry state persistence**: `argocd-manage.sh --mode pause` now reuses the recorded per-context `run_id` and merges previously paused apps when retried with the same state file, keeping later resume operations reversible.
- **Argo CD JSON command handling**: Successful `oc`/`kubectl` warnings on stderr are now kept separate from stdout JSON in `argocd-manage.sh`, preventing warning-prefixed output from breaking downstream `jq` parsing.
- **Full-validation Argo CD discovery failures**: `get_argocd_apps()` now fails fast on command and JSON errors so E2E flows do not silently treat auth/API failures as “no Argo CD apps”.
- **Soak resume-only hub mapping**: The soak `argocd-pause` path now resumes against the same hub pair that created the state file, avoiding false resume failures against the wrong cluster mapping.

## [1.5.15] - 2026-03-30

### Fixed

- **State file phase safety**: invalid persisted `current_phase` values now fail fast during state load instead of being silently rewritten to `INIT`.
- **Validate-only state encapsulation**: `--validate-only` now uses a public `StateManager` runtime-checkpoint API rather than mutating internal state fields directly.
- **Post-activation step recording**: klusterlet fallback verification now records `verify_klusterlet_connections` only once, keeping resume semantics consistent.
- **Finalization step visibility**: resetting `autoImportStrategy` is now executed as an explicit `reset_auto_import_strategy` workflow step instead of a hidden side effect.
- **Passive restore discovery parity**: Python restore discovery is centralized in a shared helper and postflight now selects the newest passive-sync restore candidate.

## [1.5.14] - 2026-03-30

### Fixed

- **Shell GitOps marker precision**: Align `lib-common.sh` detection with the Python implementation so only exact `argocd.argoproj.io/*` and Flux API-group keys are flagged; unrelated domains like `rollouts.argoproj.io/*` no longer trigger drift warnings.
- **setup-rbac sanitization coverage**: Update shell integration tests to execute the real `sanitize_context()` implementation, including hashed output validation and collision-proofing coverage.

## [1.5.13] - 2026-03-28

### Fixed

- **validate-only timestamp safety (F1)**: `--validate-only` no longer refreshes `last_updated` when restoring the saved phase, preserving stale-state detection for subsequent real switchover runs.
- **Shell Argo CD detection coverage (F2)**: `check_argocd_acm_resources` in `lib-common.sh` now always scans Applications cluster-wide regardless of install type, so operator-based Argo CD watching external namespaces is no longer missed.
- **Shell Argo CD CRD error classification (F3)**: Auth/RBAC failures and transient API errors during CRD inspection now produce distinct warnings instead of being silently downgraded to "CRD not found".
- **Setup kubeconfig filename sanitization (F4)**: `setup-rbac.sh` now sanitizes context names for output filenames; contexts containing `/` or `:` (common in `oc login` defaults) no longer create broken nested paths.
- **Docker/Buildx build context (F5)**: Added `.dockerignore` symlink so Docker and Buildx honour the existing ignore rules; previously only Podman/Buildah respected `.containerignore`.
- **Preflight RBAC API error handling (F6)**: `namespace_exists()` and Argo CD discovery calls inside the RBAC validation block are now wrapped to convert non-transient `ApiException`s into structured preflight validation failures instead of uncaught top-level exceptions.
- **check_rbac.py validator+decommission false green (F7)**: `check_rbac.py --role validator --include-decommission` is now rejected with an explicit error; previously decommission checks were silently skipped, producing a misleading pass result.
- **Phase failure root-cause preservation (F8)**: `_fail_phase()` no longer appends a generic wrapper message when the phase module already recorded a specific error, keeping the most actionable message visible in resume output.
- **Argo CD RBAC over-requirement on vanilla installs (F9)**: RBAC validation no longer requires `argocds get/list` permissions on vanilla Argo CD installs; the `argocds` check is now gated on the discovered install type.

## [1.5.12] - 2026-03-27

### Fixed

- **Argo CD GitOps marker precision**: Restrict Argo CD detection to exact `argocd.argoproj.io/*` keys and exact `app.kubernetes.io/managed-by=argocd` matches so unrelated `argocd` substrings and non-Argo `*.argoproj.io` metadata no longer trigger drift warnings.

## [1.5.11] - 2026-03-20

### Fixed

- **Setup CLI requirements**: Allow `--setup` to run without the switchover-only `--method` and `--old-hub-action` flags.
- **Validate-only stale state fallback**: Allow `--validate-only` to run preflight even when a `COMPLETED` state file is missing or has an invalid `last_updated` timestamp.
- **Setup kubeconfig source**: Make `setup-rbac.sh` pass the explicit admin kubeconfig into `generate-sa-kubeconfig.sh` so generated kubeconfigs use the intended cluster metadata instead of ambient default kubeconfig state.

### Changed

- **Service account kubeconfig generation**: Add an optional `--kubeconfig` flag to `generate-sa-kubeconfig.sh` for deterministic cluster metadata and token lookups.
- **Regression coverage**: Add focused tests for setup-only parsing, validate-only stale completed-state handling, and explicit kubeconfig forwarding in shell scripts.

## [1.5.10] - 2026-03-08

### Fixed

- **Completed-state validate-only handling**: Allow `--validate-only` to run preflight even when the state file shows a recent `COMPLETED` switchover, while keeping stale completed-state protection intact.
- **Completed-state rerun messaging**: Emit an explicit no-op banner when a recent completed switchover is re-run so operators can see that no phases executed on that invocation.
- **GitOps collector reset safety**: Clear the active collector instance before resetting the singleton reference so stale test references do not retain prior detections.

### Changed

- **Regression coverage**: Add tests that codify the intended `local-cluster` Argo CD namespace matching and the existing keyword-safe dry-run pause/resume behavior.

## [1.5.9] - 2026-03-08

### Changed

- **Argo CD cleanup**: Simplify the non-blocking preflight Argo CD warning path and deduplicate pause/resume patch-failure logging.
- **Maintenance cleanup**: Remove a redundant `max_items` guard in custom-resource listing and document the GitOps collector singleton init flag.

### Fixed

- **Script integration warning**: Use a raw shell fixture string in `tests/test_scripts_integration.py` so Python no longer emits an invalid escape `SyntaxWarning`.

## [1.5.8] - 2026-03-08

### Changed

- **Audit report location**: Move the deep audit report from repository root to `docs/development/report.md`.

### Fixed

- **Argo CD impact reporting**: Keep the preflight Argo CD impact report non-blocking for unexpected exceptions while still warning operators.
- **Auto-import reset safety**: Fail finalization when this run owns the temporary `ImportAndSync` override but cannot verify the ConfigMap before restoring the default.
- **Phase failure history**: Preserve distinct failure messages within the same phase instead of deduplicating only by phase name.
- **Preflight RBAC classification**: Report only expected `ValidationError` failures as RBAC validation problems and let unexpected errors surface normally.
- **Release metadata cleanup**: Correct changelog comparison links, rename the old-hub observability helper for clarity, and fix the namespace validation comment.

## [1.5.7] - 2026-03-08

### Fixed

- **Old hub action validation**: Fail finalization with `SwitchoverError` when `old_hub_action` has an unexpected value instead of warning and silently skipping old-hub handling.

## [1.5.6] - 2026-03-08

### Changed

- **Setup flag validation**: Reject `--include-decommission` outside `--setup` instead of accepting and ignoring it.
- **RBAC self-check failures**: Surface API/auth/TLS failures as validation errors instead of misreporting them as missing permissions.

### Fixed

- **Validate-only resume safety**: Preserve the persisted phase when `--validate-only` runs against an in-progress switchover state file.
- **Finalization initial Velero list failures**: Normalize the first backup-list call so startup failures do not leak raw `ApiException`.
- **Passive restore preflight overhead**: Reuse fetched restore JSON for phase and message extraction instead of making two extra `oc get` calls.
- **Deep report manifest paths**: Correct decommission extension paths in `report.md`.

## [1.5.5] - 2026-03-07

### Fixed

- **TLS hostname verification docs**: Clarified that hostname verification remains enforced for normal CLI usage and that the insecure bypass is an internal `KubeClient` option rather than a public flag.
- **Kubeconfig redirect guidance**: Updated script help and deployment docs to use secure `umask 077` redirection for stdout-generated kubeconfigs and merged kubeconfig files.
- **Postflight ACM version tolerance**: Downgrade unknown new-hub ACM version during auto-import checks to a warning so transient empty status does not fail postflight verification.
- **Finalization backup ownership guard**: Revalidate that recorded post-switchover backups are ACM-owned before using them for integrity checks.
- **Finalization passive-sync restore errors**: Wrap old-primary passive sync restore creation failures in `SwitchoverError` with switchover-specific context.
- **Custom resource 409 reconciliation**: Use a raw non-retrying reread during `create_custom_resource()` conflict handling to avoid nested retry loops.
- **Bash Argo CD flag handling**: Warn when `--argocd-check` is ignored because `--skip-gitops-check` is set in the validation scripts.
- **Cross-platform test import**: Guard `tests/test_utils.py` against missing `fcntl` so collection does not fail on platforms without POSIX file locking support.
- **Scripts README markdown**: Collapse the shell safety note into a single contiguous blockquote to satisfy markdown linting.

## [1.5.4] - 2026-03-07

### Fixed

- **Security dependency override**: Bump `authlib` floor in `requirements-dev.txt` to `>=1.6.7` to address `CVE-2026-28802` reported by `pip-audit`.
- **Dependency audit remediation**: Dev/test installs now upgrade `setuptools` to a non-vulnerable release so `pip-audit` no longer reports the default venv bootstrap package.
- **Corrupt state safety**: Preserve unreadable state files for forensics without removing the original path, so retries stay blocked until `--reset-state` or explicit cleanup.
- **Argo CD pause crash recovery**: Persist provisional pause records before patching and confirm them after success so retries can recover paused Applications without losing resume state.
- **Argo CD preflight RBAC gating**: Skip Argo CD permission expansion when the Applications CRD is absent on both hubs, avoiding unnecessary preflight failures on clusters without Argo CD.
- **Argo CD resume-only validation**: Remove the redundant secondary-context check so `--argocd-resume-only` consistently surfaces its dedicated validation error.
- **`dry_run_skip` keyword handling**: Preserve dry-run callable return values when decorated helpers are invoked with keyword arguments.

## [1.5.3] - 2026-01-29

### Fixed

- **Backup integrity recency guard**: Skip backup age enforcement until a new backup is observed after re-enabling the BackupSchedule (avoids false failures on long cadences).
- **Schedule-aware backup timeouts**: Derive backup verification timeouts from BackupSchedule cadence to avoid premature failures on longer schedules.
- **Schedule-aware backup age threshold**: Derive backup age enforcement from BackupSchedule cadence to avoid false failures on long schedules or slow backups.

## [1.5.1] - 2026-01-29

### Changed

- **Restore activation guidance**: Documented deletion propagation wait and `FinishedWithErrors` handling for activation restores.

### Fixed

- **Restore activation race**: Wait for passive restore deletion before creating `restore-acm-activate` and treat
  `FinishedWithErrors`/`FailedWithErrors` as fatal restore phases.

## [1.5.0] - 2026-01-28

### Added

- **Activation method selection**: Added `--activation-method {patch,restore}` to support both passive activation options, including creation of `restore-acm-activate`.
- **Immediate-import annotations**: Automatically annotate non-local ManagedClusters when `autoImportStrategy=ImportOnly` (ACM 2.14+).
- **Optional MCO deletion**: Added `--disable-observability-on-secondary` to delete MultiClusterObservability on the old hub (non-decommission flows).
- **Backup integrity verification**: Finalization now validates latest backup status, age, and Velero logs.
- **Fast polling support**: `wait_for_condition` now supports fast polling intervals for quick operations (e.g., Velero restores).

### Changed

- **Auto-import strategy cleanup guard**: ImportAndSync ConfigMap is removed only when set by this switchover (state flag).
- **Preflight/postflight scripts**: Added immediate-import guidance and backup age/log checks aligned with runbook v2.
- **Timeout behavior**: Post-timeout success is now configurable and disabled by default.

### Fixed

- **Waiter timeout semantics**: Prevents silent success after timeouts unless explicitly enabled.

## [1.4.13] - 2026-01-27

### Changed

- **KISS refactor: `PostActivationVerification.verify()`**: Decomposed 75-line method into three focused sub-methods (`_verify_cluster_connections()`, `_verify_auto_import_cleanup_step()`, `_verify_observability_full()`) for improved readability and testability.

- **KISS refactor: `Finalization._verify_old_hub_state()`**: Extracted 88-line observability scale-down logic into three helper methods (`_scale_down_old_hub_observability()`, `_wait_for_observability_scale_down()`, `_report_observability_scale_down_status()`) for clearer separation of concerns.

- **Backup in-progress timeouts (scripts)**: `BACKUP_IN_PROGRESS_WAIT_SECONDS` and `BACKUP_IN_PROGRESS_POLL_SECONDS` can now be overridden via environment variables to tune preflight wait behavior.

### Fixed

- **Preflight backup in-progress handling**: Preflight now waits for in-progress backups to complete before failing, reducing false negatives during rapid E2E cycles.
- **Token expiration check**: Fixed kubeconfig token expiration check to use the correct Kubernetes client configuration class.
- **Observability pod detection**: Updated observability pod selector to a label that exists on ACM observability pods.
- **BackupSchedule deletion race condition (findings #8)**: Verify schedule UID before deletion, refresh spec from the latest object, and handle 404s cleanly during recreation.
- **Kubeconfig loading performance (findings #10)**: Added caching with mtime-based invalidation to `_load_kubeconfig_data()` in PostActivationVerification. Reduces repeated file I/O during cluster verification.
- **Resource list memory bounds (findings #12)**: Single-item list lookups now pass `max_items=1` (e.g., BackupSchedule, MCH, DPA) to avoid unnecessary pagination.
- **Deletion timeout support (findings #14)**: `delete_custom_resource()` supports request timeouts and decommission/finalization deletes now pass timeouts to avoid hanging API calls.

### Validated

- **Real-cluster preflight (mgmt1/mgmt2)**: `discover-hub.sh --auto --run` verified both hubs on ACM 2.14.1 / OCP 4.19.21 with 38/38 preflight checks passing (2026-01-28).

## [1.4.11] - 2026-01-19

### Added

- **StateManager write optimization**: Implemented dirty state tracking with `save_state()` (conditional writes) and `flush_state()` (critical checkpoints) to reduce disk I/O.

- **Automatic state protection**: Added signal handlers (SIGTERM/SIGINT) and atexit handlers to flush dirty state on program termination, preventing data loss even on unexpected exits. Includes temporary file cleanup to prevent orphaned files.

- **KubeClient `get_statefulset()` method**: Added new method to retrieve StatefulSet resources by name and namespace, complementing existing `get_deployment()` method.

- **Kubeconfig size limit**: Added `MAX_KUBECONFIG_SIZE` constant (10MB default, configurable via `ACM_KUBECONFIG_MAX_SIZE` environment variable) to prevent memory exhaustion when loading large kubeconfig files.

- **Backup schedule caching in finalization**: Implemented caching for backup schedule lookups in `Finalization` module to reduce redundant API calls during verification steps.

- **Enhanced patch verification**: Improved patch verification in activation module with better error messages distinguishing between API caching issues and incorrect patch values. Added tracking of resourceVersion changes for more accurate diagnostics.

### Changed

- **Preflight script node checking**: Optimized node health checking in `preflight-check.sh` to use single JSON API call instead of multiple `oc get` commands, reducing API calls and improving performance. Improved ClusterOperator checking with cached JSON output.

- **Preflight script variable naming**: Improved variable naming in `preflight-check.sh` to avoid conflicts (e.g., `ACM_PRIMARY_VERSION` vs `PRIMARY_VERSION`, `PRIMARY_OCP_VERSION` vs `PRIMARY_VERSION`).

- **Preflight script multiple BackupSchedule handling**: Added warning when multiple BackupSchedules are detected, checking the first one only.

### Fixed

- **State durability on termination**: Persist step completion and config updates immediately to avoid losing dirty state between phase transitions or during abrupt termination.

- **Klusterlet verification kubeconfig coverage**: Added regression coverage to ensure size limits are bypassed for klusterlet verification, preventing large kubeconfigs from being skipped.

- **State persistence in tests**: Updated test cases to use `flush_state()` for critical checkpoints and `save_state()` for non-critical updates, ensuring proper state persistence testing.

## [1.4.10] - 2026-01-05

### Added

- **Python E2E Orchestrator (Phase 1)**: Replaced bash-based E2E orchestration with pytest-native `E2EOrchestrator` class featuring automated context swapping, per-cycle manifest generation, and structured timing instrumentation. Added 56 CI-friendly dry-run tests that validate workflow without cluster changes.

- **Soak Testing Controls (Phase 2)**: Added enterprise-grade soak testing capabilities with `--run-hours` (time-boxed execution), `--max-failures` (stop after N failures), and `--resume` (continue from last successful cycle). Implemented 570-line `ResourceMonitor` for background polling of ManagedClusters, Backups, Restores, and Observability components with alert detection.

- **JSONL Metrics Export (Phase 2)**: Added `MetricsLogger` with streaming JSONL time-series output capturing `cycle_start`, `cycle_end`, `phase_result`, `resource_snapshot`, and `alert` events. Enables run-to-run analysis with P50/P90/P95 percentile calculations.

- **Failure Injection Framework (Phase 3)**: Implemented `FailureInjector` chaos engineering toolkit with 4 scenarios (`pause-backup`, `scale-down-velero`, `kill-observability-pod`, `random`) for resilience testing. Added 22 resilience tests validating recovery from injected failures.

- **Enhanced E2E Test Coverage**: Total of 99+ E2E tests across 4 test suites including monitoring tests (21 tests) and resilience tests (22 tests). All tests use pytest markers (`@pytest.mark.e2e`, `@pytest.mark.e2e_dry_run`) for selective execution.

### Changed

- **E2E Test Infrastructure**: Migrated from bash (`quick_start_e2e.sh`, `e2e_test_orchestrator.sh`) to pytest-native execution with `pytest -m e2e tests/e2e/`. Enhanced analyzer supports `--compare` mode for run-to-run analysis and graceful degradation without pandas/matplotlib.

### Deprecated

- **Bash E2E Scripts**: `quick_start_e2e.sh`, `e2e_test_orchestrator.sh`, and `phase_monitor.sh` are deprecated and will be removed in v2.0.0. Migration guide available in `tests/e2e/MIGRATION.md`. Scripts now emit deprecation warnings when executed.

### Fixed

- **E2E Resume State**: Fixed bug where `--resume` didn't preserve `swap_contexts_each_cycle` flag, causing incorrect context usage after process restart (commit `82ddb66`).

### Validated

- **4h40m Real-World Soak Test**: Validated on live ACM clusters (mgmt1↔mgmt2, ACM 2.12.7, OCP 4.16.54) with 46 completed cycles achieving 84.8% success rate. Confirmed resume capability (recovered from crash at cycle 4), 100% success for cycles 16-35 after initial timing races, and captured 300+ JSONL events. 

## [1.4.9] - 2026-01-03

### Added

- **`discover-hub.sh` context deduplication and API server display**: The hub discovery script now detects when multiple kubeconfig contexts point to the same cluster (by comparing API server URLs), groups them together in output, and displays the API server URL for each unique hub. Uses the shortest context name as the canonical name for proposed commands. Includes RBAC validation hints suggesting `check_rbac.py` commands.

### Fixed

- **Finalization respects `--old-hub-action none`**: Fixed regression where `_verify_old_hub_state()` was unconditionally scaling down observability components (thanos-compact, observatorium-api) even when `--old-hub-action none` was specified. Now properly skips old hub modifications when action is `none`, honoring the documented "leaves it unchanged for manual handling" contract.

- **ManagedClusterBackupValidator timestamp comparison**: Restored missing logic that compares each joined ManagedCluster's `creationTimestamp` against the latest backup's `completionTimestamp`. Clusters imported after the last backup now cause a **critical preflight failure** (not just a warning), preventing data loss during switchover.

- **`--force` properly resets COMPLETED state**: Fixed issue where using `--force` with a stale COMPLETED state would silently no-op instead of re-running the switchover. Now resets phase to INIT when `--force` is used with stale completed state, ensuring all phases execute.

- **Dry-run reporting for observability pod cleanup**: Fixed misleading log messages when `dry_run=True` that incorrectly reported observability components as "scaled down" even though no scaling occurred. Now properly reports `[DRY-RUN] Would scale down...` messages instead.

- **Token expiring soon is now a warning, not failure**: Reverted to pre-refactor behavior where tokens expiring within 4 hours produce a non-critical warning (`passed=True, critical=False`) instead of failing preflight. Only already-expired tokens cause critical failures.

## [1.4.8] - 2025-12-30

### Added

- **Modular pre-flight validation architecture**: Decomposed monolithic `preflight_validators.py` (1,282 lines) into focused modules under `modules/preflight/` with `BaseValidator` class and `ValidationReporter` for extensible validation framework.

- **New validator modules**: Created `backup_validators.py`, `cluster_validators.py`, `namespace_validators.py`, `version_validators.py`, and `reporter.py` with clear separation of concerns.

- **`PreflightValidator` coordinator**: New orchestrator class in `modules/preflight_coordinator.py` for managing modular validators.

- **Modular preflight tests**: Added `tests/test_preflight_modular.py`, `tests/test_preflight_backward_compat.py`, and `tests/test_preflight_validators_unit.py` for comprehensive testing of new structure.

- **Consolidated `@api_call` decorator in `KubeClient`**: Added new `@api_call` decorator that combines retry logic with standard exception handling (404 → return value, 5xx/429 → retry, other → log and re-raise). Refactored 8 methods to use this decorator, reducing ~60 lines of repetitive try/except blocks.

### Changed

- **`modules/preflight_validators.py` deprecated**: Now a backward-compatibility shim that imports from `modules.preflight` and emits `DeprecationWarning` on import.

- **Updated architecture documentation**: Refreshed `docs/development/architecture.md` and `docs/project/prd.md` to reflect the new modular preflight structure.

## [1.4.7] - 2025-12-26

### Added

- **RBAC bootstrap script (`setup-rbac.sh`)**: New automated script that deploys RBAC manifests, generates SA kubeconfigs with unique user names, and validates permissions using `check_rbac.py` - all in one command. Requires explicit `--admin-kubeconfig` flag for safety.

- **Merged kubeconfig generator (`generate-merged-kubeconfig.sh`)**: New script that generates and merges kubeconfigs for multiple clusters/contexts into a single file. Accepts comma-separated `context:role` pairs (e.g., `hub1:operator,hub2:operator`) and creates unique user names to prevent credential collisions.

- **`--user` and `--token-duration` flags for `generate-sa-kubeconfig.sh`**: Enhanced the kubeconfig generator with `--user <name>` flag to specify custom user names (default: `<context>-<sa-name>`) and `--token-duration <dur>` flag (default: 48h) for explicit token lifetime control. This prevents credential collisions when merging kubeconfigs from multiple clusters.

- **`--setup` mode for `acm_switchover.py`**: Added `--setup` flag as a mutually exclusive mode that orchestrates RBAC deployment and kubeconfig generation using the bootstrap scripts. Requires `--admin-kubeconfig` flag.

- **Kubeconfig validation in preflight**: New `KubeconfigValidator` that checks for duplicate user credentials across merged configs, expired/near-expiry SA tokens (parsed from JWT), and API connectivity issues - with actionable remediation messages.

### Changed

- **Default token duration increased to 48h**: Changed the default token validity from 24h to 48h in `generate-sa-kubeconfig.sh` to accommodate longer switchover operations on large clusters.

- **Updated documentation**: Enhanced `docs/deployment/rbac-deployment.md` with new "Automated Setup" quick start section and comprehensive documentation for new scripts and flags. Updated `scripts/README.md` with documentation for `setup-rbac.sh` and `generate-merged-kubeconfig.sh`.

### Notes

- Version 1.5.x is reserved for packaging and distribution work.

## [1.4.6] - 2025-12-25

### Fixed

- **State file writes serialized with file locking**: Added best-effort locking around state writes to reduce concurrent write clobbering.

- **Context reset for missing contexts in in-progress state**: Prevents resuming with stale state when contexts were never persisted.

- **Auto-import strategy flag cleared after reset**: Avoids repeated cleanup on later runs after restoring the default strategy.

## [1.4.5] - 2025-12-23

### Added

- **Role-aware RBAC validation with `--role` flag**: The `check_rbac.py` tool now supports `--role operator` (default) and `--role validator` flags to validate permissions for the appropriate service account role. Validators have read-only access while operators have full switchover permissions.

- **Managed cluster RBAC Policy**: New ACM Policy (`deploy/acm-policies/policy-managed-cluster-rbac.yaml`) to automatically deploy RBAC resources to managed clusters for klusterlet reconnection operations. Includes both operator (full access) and validator (read-only) roles in the `open-cluster-management-agent` namespace.

- **Managed cluster RBAC validation with `--managed-cluster` flag**: The `check_rbac.py` tool now supports `--managed-cluster` flag to validate permissions in the `open-cluster-management-agent` namespace on spoke clusters. This enables validation of RBAC deployed via ACM Policy on managed clusters.

- **Validator secrets access in backup namespace**: Added `secrets:get` permission for the validator role in the backup namespace, enabling validators to read backup-related secrets for validation purposes.

### Fixed

- **Missing `statefulsets/scale` permission for Thanos compactor**: Fixed RBAC to include the `/scale` subresource permission for StatefulSets in the observability namespace. The Kubernetes Python client uses `patch_namespaced_stateful_set_scale()` which requires this subresource permission.

- **Policy name length compliance**: Shortened managed cluster RBAC policy name from `policy-acm-switchover-managed-cluster-rbac` to `policy-switchover-mc-rbac` to comply with the 62-character limit for ACM policy names.

### Changed

- **RBAC documentation updates**: Enhanced `docs/deployment/rbac-deployment.md` with kubeconfig merge best practices, guidance on generating unique user names to prevent credential collisions, and troubleshooting section for ACM governance addon issues.

## [1.4.4] - 2025-12-23

### Fixed

- **Activation idempotent when already completed**: Fixed an issue where the tool would fail patch verification if `veleroManagedClustersBackupName` was already set to `latest` from a previous run. The tool now recognizes this as a valid idempotent state and skips the patch, allowing resume scenarios to succeed.

- **Klusterlet fix triggered automatically when clusters don't connect**: Improved post-activation verification to automatically fix klusterlet connections when managed clusters don't connect after a brief initial wait (120s). Previously, the tool would wait the full 600s timeout and fail. Now it checks if klusterlets are pointing to the old hub and applies import manifests to update them before waiting again. This is especially important for switchovers where `useManagedServiceAccount` may not have been configured on previous backups.

## [1.4.3] - 2025-12-22

### Added

- **BackupSchedule useManagedServiceAccount preflight check (CRITICAL)**: Added a new preflight check that validates the `useManagedServiceAccount` setting in the BackupSchedule resource. This setting is critical for the passive sync method - when enabled, the hub creates a ManagedServiceAccount for each managed cluster, allowing klusterlet agents to automatically reconnect to the new hub after switchover. Without this setting, managed clusters would require manual re-import because the klusterlet bootstrap-hub-kubeconfig still points to the old hub. Both Python preflight validation and bash `preflight-check.sh` (Check 10) now verify this setting.

### Changed

- **Renumbered preflight checks**: The new BackupSchedule check is Check 10, shifting ClusterDeployment (now 11), Method-specific (12), Observability (13), Secondary Hub MCs (14), and Auto-Import Strategy (15) accordingly.

## [1.4.2] - 2025-12-22

### Fixed

- **Decommission fails with "ManagedCluster resource(s) exist" error**: Fixed a race condition in the decommission workflow where the MultiClusterHub deletion was attempted before ManagedCluster finalizers completed. The MCH admission webhook would reject the deletion because ManagedClusters were still present (in deletion but not fully removed). The tool now waits up to 300 seconds for all ManagedClusters (except local-cluster) to be fully deleted before attempting to delete the MultiClusterHub.

- **Decommission considers operator pods as failure**: Fixed an issue where the decommission completion check would report failure if ACM operator pods (`multiclusterhub-operator-*`) were still running. These pods are expected to remain after MCH deletion because the operator is installed separately from the MultiClusterHub. The tool now excludes operator pods from the removal check and logs a clear message that they remain as expected.

## [1.4.1] - 2025-12-22

### Fixed

- **BackupSchedule not created on new hub in passive sync mode**: Fixed a bug where the finalization phase would fail with "No BackupSchedule found while verifying finalization" when the secondary hub was in passive sync mode (had only a Restore resource, no BackupSchedule). The tool now saves the BackupSchedule from the primary hub during PRIMARY_PREP phase (for all ACM versions, not just 2.11), allowing it to be restored on the new hub during finalization.

## [1.4.0] - 2025-12-22

### Added

- **Parallel cluster verification**: Klusterlet connection verification and reconnection now run in parallel using `ThreadPoolExecutor` with up to 10 concurrent workers (configurable via `CLUSTER_VERIFY_MAX_WORKERS`). This significantly speeds up post-activation for environments with many managed clusters.

- **New timeout constants** in `lib/constants.py`:
  - `OBSERVABILITY_POD_TIMEOUT` (300s) - Observability pod readiness wait
  - `VELERO_RESTORE_TIMEOUT` (300s) - Velero restore wait
  - `SECRET_VISIBILITY_TIMEOUT` (10s) - Bootstrap secret visibility polling
  - `SECRET_VISIBILITY_INTERVAL` (1s) - Polling interval for secret checks
  - `CLUSTER_VERIFY_MAX_WORKERS` (10) - Max parallel workers for cluster verification

### Changed

- **Replaced `time.sleep()` with proper polling**: The klusterlet reconnect flow now uses `wait_for_condition()` to poll for the `bootstrap-hub-kubeconfig` secret visibility instead of a hardcoded 2-second sleep.

- Hardcoded timeout values in `post_activation.py` now use centralized constants from `lib/constants.py`.

- **`discover-hub.sh` now displays OCP version and update channel**:
  - For ACM hubs: shows OCP version and channel alongside ACM version in Discovered ACM Hubs section
  - For non-ACM clusters: displays OCP version and channel in the "not an ACM hub (skipped)" message
  - Uses OpenShift ClusterVersion resource with fallback to server version for non-OCP clusters

## [1.3.3] - 2025-12-15

### Fixed

- Security: pin `urllib3>=2.5.0` to address CVE-2025-50181 and CVE-2025-50182.

### Changed

- Replace Safety CLI with `pip-audit` in `run_tests.sh` (avoids interactive auth prompts and deprecated `safety check`).

## [1.3.2] - 2025-12-15

### Added

- State file defaults now honor `ACM_SWITCHOVER_STATE_DIR` when `--state-file` is not provided; explicit `--state-file` always takes precedence. The state viewer aligns with the same default, and docs were updated to describe the order.

- **Atomic state file persistence**: State files are now written atomically using a temp-file + rename pattern. If the process crashes during write, the previous valid state is preserved instead of leaving a corrupted file.

- **KUBECONFIG multi-file support**: The `_load_kubeconfig_data()` method now properly handles colon-separated `KUBECONFIG` paths (e.g., `/path/one:/path/two`), merging contexts, clusters, and users from all files. Missing files are gracefully skipped.

- **Standardized dry-run handling**: Converted 8 methods across `finalization.py` and `post_activation.py` to use the `@dry_run_skip` decorator for consistent dry-run behavior:
  - `_verify_new_backups`
  - `_verify_backup_schedule_enabled`
  - `_verify_multiclusterhub_health`
  - `_decommission_old_hub`
  - `_setup_old_hub_as_secondary`
  - `_fix_backup_schedule_collision`
  - `_verify_managed_clusters_connected`
  - `_verify_klusterlet_connections`

### Changed

- Improved state file write safety with `fsync()` before atomic rename
- Better error handling for kubeconfig file loading edge cases

- Scripts use fully qualified API group names for `oc`/`kubectl` resources to avoid ambiguity.

### Fixed

- Security: sanitize kubeconfig path logging.
- Security: avoid logging secret identifiers (CodeQL-driven hardening).

#### Documentation

- Added RBAC section to main README
- Updated prerequisites to include RBAC permissions
- Added links to RBAC deployment guides

- Runbook clarifications around re-enabling Observatorium API and rollback guidance.

## [1.3.1] - 2025-12-11

### Added

#### Script Version Tracking

- **Version display in all scripts**: Scripts now display version number in output header for troubleshooting
  - `preflight-check.sh v1.3.1 (2025-12-11)` shown after banner
  - `postflight-check.sh v1.3.1 (2025-12-11)` shown after banner
  - `discover-hub.sh v1.3.1 (2025-12-11)` shown after banner
- **Version constants in `constants.sh`**:
  - `SCRIPT_VERSION="1.3.1"` - Semantic version number
  - `SCRIPT_VERSION_DATE="2025-12-11"` - Version release date
- **Version helper functions in `lib-common.sh`**:
  - `print_script_version()` - Print version line for script headers

#### Python Version Tracking

- **Version constants in `lib/__init__.py`**:
  - `__version__ = "1.3.1"` - Semantic version number
  - `__version_date__ = "2025-12-11"` - Version release date
- **Version display at startup**: `ACM Hub Switchover Automation v1.3.1 (2025-12-11)`
- **Version stored in state files**: `tool_version` field added to state JSON for troubleshooting

#### Hub Summary Section in Preflight

- **New Hub Summary display**: After ACM version checks, shows a clear summary of both hubs:
  ```
  Hub Summary
  ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━

    ● primary-hub
      Role:     primary
      Version:  2.11.8
      Clusters: 5/5 (available/total)
      State:    Active primary hub (BackupSchedule running)

    ● secondary-hub
      Role:     secondary
      Version:  2.11.8
      Clusters: 0/8 (available/total)
      State:    Secondary hub (clusters in Unknown state)
  ```
- **New helper functions in `lib-common.sh`**:
  - `get_total_mc_count()` - Get total managed cluster count (excluding local-cluster)
  - `get_available_mc_count()` - Get count of available/connected managed clusters
  - `get_backup_schedule_state()` - Get BackupSchedule state (running/paused/none)
  - `print_hub_summary()` - Print a hub summary card with role, version, clusters, state

#### Improved Secondary Hub Managed Cluster Check

- **New Section 13: "Checking Secondary Hub Managed Clusters"**: Separate check for pre-existing clusters
  - Shows available/total count (e.g., "0/8 available") for better visibility
  - Specific messaging based on cluster state (all Unknown, some Unknown, all available)
  - Runs for all ACM versions (not just 2.14+)
- **Section 14: Auto-Import Strategy** now only shows for ACM 2.14+
  - Clear skip message for older versions: "ACM 2.11.8 (autoImportStrategy not applicable, requires 2.14+)"

### Fixed

- **Managed cluster count parsing**: Fixed issue where cluster count could include newlines causing arithmetic errors
  - Changed `grep -cv` to `grep -v | wc -l` for more reliable counting
  - Added `tr -d '[:space:]'` to sanitize output
  - Added `${count:-0}` fallback for empty results

 
#### Documentation

- Added RBAC section to main README
- Updated prerequisites to include RBAC permissions
- Added links to RBAC deployment guides

#### Preflight Script Enhancements

- **Check 7: BackupStorageLocation validation**: Verifies BSL is in "Available" phase on both hubs before switchover
- **Check 8: Cluster Health validation**: Comprehensive cluster health checks per runbook requirements
  - Verifies all nodes are in Ready state on both hubs
  - Checks ClusterOperators are healthy (Available=True, Degraded=False) on OpenShift clusters
  - Validates no cluster upgrade is in progress via ClusterVersion status
  - Displays cluster version information
- Added RBAC permissions for new checks: `nodes`, `clusteroperators`, `clusterversions`, `backupstoragelocations`

 
#### Postflight Script Enhancements  

- **Check 5b: BackupStorageLocation validation**: Verifies BSL is "Available" on new hub after switchover

 
- #### KubeClient Improvements

- **`get_secret()` method**: New method to retrieve Kubernetes secrets with proper validation, retry logic, and 404→None handling
- **Per-instance TLS configuration**: Each KubeClient instance now uses its own Configuration object, preventing `--disable-hostname-verification` from affecting other clients process-wide

 
- #### Patch Verification Improvements

- **Retry loop with resourceVersion**: Patch verification now uses a bounded retry loop (5 attempts) instead of a single sleep, comparing `resourceVersion` to detect when the API has processed the patch
- **Better error messages**: Patch verification errors now include resourceVersion information for debugging

- #### Test Coverage

- Added unit tests for `get_secret()` and `get_secret_not_found` scenarios
- Added tests for `_force_klusterlet_reconnect` functionality

### Fixed

#### Security & Robustness

- **Nested retry prevention**: Removed `@retry_api_call` decorator from `secret_exists()` to avoid 5×5=25 retry attempts (it calls `get_secret()` which already has retries)
- **Explicit boolean check in dry-run decorator**: Changed from truthy check (`if obj:`) to explicit (`if obj is True:`) to prevent skipping execution when dot-path resolves to a truthy non-boolean object
- **YAML import safety**: Moved `import yaml` to module scope in `post_activation.py` to prevent `NameError` if import fails inside try block
- **Missing ApiException import**: Added missing import in `primary_prep.py` that would cause `NameError` at runtime
- **Consistent error logging**: Replaced `print()` with `logger.error()` in validation error handling for proper JSON logging support

#### Error Handling

- **Proper ApiException checks**: Changed from substring matching (`"not found" in str(e)`) to explicit status code checks (`e.status == 404`) in `primary_prep.py`
- **Domain-specific exceptions**: Replaced generic `Exception` raises with `SwitchoverError` in `post_activation.py` for better error taxonomy

#### Performance

- **Label selectors for pod queries**: Added `label_selector="app.kubernetes.io/part-of=observability"` when querying observability pods to reduce data volume

### Changed

#### Constants Centralization

- Added `THANOS_COMPACTOR_STATEFULSET` and `THANOS_COMPACTOR_LABEL_SELECTOR` to `lib/constants.py`
- Added `PATCH_VERIFY_MAX_RETRIES` and `PATCH_VERIFY_RETRY_DELAY` constants
- Replaced hard-coded namespace/name strings in `primary_prep.py` with constants

#### Path Validation

- Expanded allowed absolute paths to include current working directory and `$HOME` in addition to `/tmp` and `/var`
- Updated `K8S_NAME_PATTERN` to require first segment start with a letter (stricter DNS-1123 compliance)

### Documentation

- **TLS hostname verification**: Added dedicated section in `SECURITY.md` documenting security implications and recommendations for `--disable-hostname-verification`
- **Path validation rules**: Updated `docs/reference/validation-rules.md` with expanded path allowances

## [1.3.0] - 2025-12-03

### Added

#### ACM Version Display in Hub Discovery

- **Enhanced discover-hub.sh output**: Now displays ACM version for each discovered hub during analysis
  - Shows version inline with detection message: `ACM hub detected (version 2.11.8)`
  - Stores version in `HUB_VERSIONS` array for potential future use
  - Helps quickly identify version mismatches across hubs

#### Auto-Import Strategy Validation (ACM 2.14+)
- **New preflight check (Check 11)**: Validates `autoImportStrategy` configuration on both hubs
  - Warns if non-default strategy is configured (should be temporary)
  - For secondary hubs with existing managed clusters: provides guidance to temporarily change to `ImportAndSync` before restore
  - Links to official Red Hat documentation for explanation
- **New postflight check (Check 9)**: Ensures `autoImportStrategy` is reset to default after switchover
  - Warns if non-default strategy remains configured
  - Provides command to reset to default
- **New constants**: Added `MCE_NAMESPACE`, `IMPORT_CONTROLLER_CONFIGMAP`, `AUTO_IMPORT_STRATEGY_*` constants
- **New helper functions**: Added `get_auto_import_strategy()` and `is_acm_214_or_higher()` to `lib-common.sh`
- **Documentation**: Updated runbook prerequisites and verification checklist for ACM 2.14+ autoImportStrategy

#### RBAC Model and Security

- **Comprehensive RBAC model**: Complete role-based access control for least privilege access
  - `docs/deployment/rbac-requirements.md`: Detailed RBAC requirements documentation
  - `docs/deployment/rbac-deployment.md`: Step-by-step deployment guide
  - `lib/rbac_validator.py`: RBAC permission validation module
  - `check_rbac.py`: Standalone RBAC checker tool

#### Deployment Options

- **Kustomize integration**: Base and overlay configurations in `deploy/kustomize/`
  - Base RBAC manifests for all environments
  - Production and development overlays
  - Comprehensive Kustomize README
  
- **Helm chart**: Full-featured Helm chart in `deploy/helm/acm-switchover-rbac/`
  - Templated RBAC resources
  - Configurable values for all settings
  - Production-ready defaults
  - Detailed Helm chart README

### Breaking Changes

#### Python 3.9+ Required

- **Minimum Python version**: Python 3.9 is now the minimum supported version
- **Package enforcement**: Added `python_requires=">=3.9"` to `setup.cfg` so pip will refuse installation on older Python versions
- **Migration**: Users on Python 3.8 or earlier must upgrade. See [Migrating from Python 3.8 or Earlier](#migrating-from-python-38-or-earlier) in the Migration Guides section below.

### Removed

#### Rollback Feature

- **Removed `--rollback` CLI option**: The automated rollback feature has been removed as it was complex and error-prone
- **Removed `modules/rollback.py`**: Rollback module and associated tests removed
- **Removed `ROLLBACK` phase**: No longer tracked in state management

### Changed

#### Reverse Switchover (Replaces Rollback)

- **Recommended approach**: To return to the original hub, perform a reverse switchover by swapping `--primary-context` and `--secondary-context` values
- **`--old-hub-action secondary` emphasized**: This option is now marked as **recommended** as it enables seamless reverse switchover by setting up passive sync on the old hub
- **Documentation updated**: All rollback references replaced with reverse switchover guidance

#### Passive Sync Restore Discovery

- **Dynamic restore discovery**: The passive sync restore is now discovered dynamically by looking for a Restore with `spec.syncRestoreWithNewBackups=true` instead of requiring a hardcoded name
- **Backward compatibility**: Falls back to well-known name `restore-acm-passive-sync` if no restore with `syncRestoreWithNewBackups=true` is found
- **Finalization cleanup**: During finalization, all Restore resources in the backup namespace are now listed and cleaned up dynamically

### Fixed

#### Hub Discovery Script
- **Fixed duplicate output in get_total_mc_count**: Changed from `grep -c -v` with `|| echo "0"` fallback to `grep -v | wc -l` to prevent duplicate "0" output when no managed clusters exist
  - Previously, `grep -c` would output "0" and exit with status 1, triggering the fallback which added another "0"
  - This caused a stray "0" line to appear in the hub discovery output for hubs with zero managed clusters

### Added

#### Hub Discovery Improvements
- **Klusterlet verification**: When both hubs report clusters as available (during transition period), the script now verifies actual klusterlet connections by checking `hub-kubeconfig-secret` on each managed cluster
- **`--verbose` option**: Show detailed cluster status for each hub
- **`--auto` option documentation**: Clarified that `--auto` is required for auto-discovery

#### Post-Activation Verification
- **Klusterlet connection verification**: Python tool now verifies that klusterlet agents on managed clusters are connected to the new hub (non-blocking, requires managed cluster contexts in kubeconfig)
- **Automatic klusterlet reconnection**: When a managed cluster's klusterlet is connected to the wrong hub (can happen when passive sync restores cluster resources to both hubs), the tool automatically fixes this by:
  1. Patching or creating the `bootstrap-hub-kubeconfig` secret on the managed cluster
  2. Restarting the klusterlet deployment to pick up the new hub connection

#### Finalization Improvements
- **Proactive BackupSchedule recreation**: Changed from reactive collision detection to proactive recreation during switchover. The BackupSchedule is now always recreated to prevent the race condition where `BackupCollision` appears after Velero schedules run.

### Fixed

#### Dry-Run Mode
- Fixed dry-run mode to properly skip all verification waits:
  - `_wait_for_restore_completion()` in activation module
  - `_verify_managed_clusters_connected()` in post_activation module  
  - `_verify_disable_auto_import_cleared()` in post_activation module
  - `_verify_multiclusterhub_health()` in finalization module
- All skipped operations now log `[DRY-RUN]` messages for visibility
- Fixed unit tests to properly mock `dry_run=False` to prevent Mock objects from being truthy

## [1.2.0] - 2025-11-27

### Added

#### Pre-flight Validation
- **ManagedClusterBackupValidator**: New validation to ensure all joined ManagedClusters are included in the latest backup before switchover. Prevents data loss when clusters were imported after the last backup.

#### Old Hub Handling
- **`--old-hub-action` parameter** (REQUIRED): Explicit choice for handling old primary hub after switchover:
  - `secondary`: Set up old hub with passive sync restore for failback capability
  - `decommission`: Remove ACM components from old hub automatically
  - `none`: Leave old hub unchanged for manual handling

#### Finalization Improvements
- **BackupSchedule collision fix**: Automatically detect and fix `BackupCollision` state by recreating the BackupSchedule
- **Passive sync setup**: Automatically create passive sync restore on old hub for failback capability
- **Restore cleanup**: Delete active restore resources before enabling BackupSchedule (required by ACM backup operator)

#### Dry-Run Support
- Comprehensive dry-run support across all modules:
  - `PrimaryPreparation`: Skip Thanos pod verification wait
  - `BackupScheduleManager`: Log schedule modifications
  - `Decommission`: Log all delete operations without making changes
  - `Finalization`: Full dry-run support for old hub handling

#### Activation Improvements  
- **Patch verification**: Verify that passive sync restore patch was actually applied by re-reading the resource
- **Detailed logging**: Added debug logging to `KubeClient.patch_custom_resource` for troubleshooting
- **Passive sync state**: Accept both "Enabled" and "Finished" states as valid for activation

### Changed

- `--old-hub-action` is now a **required** parameter (no default) to force explicit user choice
- `--method` is now a **required** parameter (no default) to force explicit switchover method choice
- All modules now consistently support dry-run mode with clear `[DRY-RUN]` log messages
- Improved error messages with more context for troubleshooting

#### Code Quality & Refactoring
- **Centralized constants**: Extracted magic strings to `lib/constants.py` for better maintainability:
  - `RESTORE_PASSIVE_SYNC_NAME`, `RESTORE_FULL_NAME`, `BACKUP_SCHEDULE_DEFAULT_NAME`
  - `SPEC_VELERO_MANAGED_CLUSTERS_BACKUP_NAME`, `SPEC_SYNC_RESTORE_WITH_NEW_BACKUPS`
  - `VELERO_BACKUP_LATEST`, `VELERO_BACKUP_SKIP`
- **Dry-run decorator**: New `dry_run_skip` decorator in `lib/utils.py` for consistent dry-run handling
- Updated `modules/activation.py`, `modules/finalization.py`, `modules/backup_schedule.py` to use centralized constants

#### Shell Scripts
- `scripts/preflight-check.sh`: `--method` is now a required parameter (no default)
- `scripts/preflight-check.sh`: Added ManagedClusterBackup validation using timestamp comparison
- `scripts/postflight-check.sh`: Added BackupSchedule collision detection (`BackupCollision` state)
- `scripts/postflight-check.sh`: Added passive sync restore check on old hub for failback capability
- `scripts/postflight-check.sh`: Added old hub ACM decommission status check

### Fixed

- Fixed passive sync validation to accept "Finished" state (not just "Enabled")
- Fixed dry-run mode not being passed to all sub-modules
- Fixed ManagedClusterBackup validation in shell script (was using wrong backup metadata)

## [1.1.0] - 2025-11-19

### Changed

#### Directory Structure

- Moved container build files (`Containerfile`, `get-pip.py`, `.containerignore`) to `container-bootstrap/` directory to declutter root.
- Moved container documentation to `docs/` folder.

#### Scripts

- Refactored `scripts/preflight-check.sh` and `scripts/postflight-check.sh` to use shared configuration from `scripts/constants.sh`.
- Improved maintainability by centralizing color codes and common variables.

#### Testing

- Updated `tests/test_scripts_integration.py` to support dynamic restore finding and better observability mocking.
- Enhanced test coverage for script integration.

#### Documentation

- Updated `scripts/README.md` with corrected Mermaid diagrams for preflight and postflight workflows.
- Updated `docs/getting-started/container.md` to reflect new build context location.
- Updated `.github/workflows/container-build.yml` to use `container-bootstrap/` context.

### Added

- `scripts/constants.sh` for shared script variables.
- `container-bootstrap/` directory for container build artifacts.

## [1.0.0] - 2025-11-18

### Added

#### Core Features
- Complete automation of ACM hub switchover from primary to secondary
- Idempotent execution with JSON state tracking
- Resume capability from last successful step after interruption
- Support for two switchover methods:
  - Method 1: Continuous passive restore (recommended)
  - Method 2: One-time full restore
- Comprehensive pre-flight validation with 15+ checks
- Reverse switchover capability (swap contexts to return to original hub)
- Interactive decommission mode for old hub cleanup

#### Safety & Validation
- Critical validation for ClusterDeployment `preserveOnDelete=true`
- Backup status and completion verification
- ACM version matching between hubs
- OADP operator and DataProtectionApplication checks
- Passive sync restore verification (Method 1)
- Data protection measures throughout workflow

#### Auto-Detection
- ACM version detection (2.11 vs 2.12+)
- Version-specific BackupSchedule handling (pause vs delete)
- Automatic Observability detection and graceful handling
- Optional component detection with skip capability

#### Operational Features
- Dry-run mode to preview actions without execution
- Validate-only mode for pre-flight checks without changes
- Verbose logging for debugging and audit trail
- Custom state file support for parallel switchovers
- State reset capability
- Non-interactive mode for automation

#### Modules
- `preflight.py` - Pre-flight validation (366 lines)
- `primary_prep.py` - Primary hub preparation (143 lines)
- `activation.py` - Secondary hub activation (169 lines)
- `post_activation.py` - Post-activation verification (218 lines)
- `finalization.py` - Finalization and old hub handling (237 lines)
- `decommission.py` - Old hub decommission (144 lines)

#### Libraries
- `utils.py` - State management, logging, helpers (203 lines)
- `kube_client.py` - Kubernetes API wrapper (358 lines)

#### Documentation
- README.md - Project overview
- docs/README.md - Documentation index
- docs/operations/quickref.md - Command reference card
- docs/operations/usage.md - Detailed usage examples and scenarios
- docs/development/architecture.md - Design and implementation details
- docs/getting-started/install.md - Installation and deployment guide
- docs/getting-started/container.md - Container usage guide
- CONTRIBUTING.md - Development guidelines
- docs/project/summary.md - Comprehensive project summary
- docs/project/prd.md - Product requirements document

#### Tools
- `quick-start.sh` - Interactive setup wizard
- Main script with comprehensive CLI (318 lines)

### Technical Details

#### Dependencies
- kubernetes>=28.0.0 - Kubernetes API client
- PyYAML>=6.0 - YAML parsing
- rich>=13.0.0 - Rich text formatting

#### Supported Environments
- Python 3.9+
- ACM 2.11 and 2.12+
- OpenShift 4.x
- Both kubectl and oc CLI

#### Workflow Phases
1. Pre-flight validation
2. Primary hub preparation
3. Secondary hub activation
4. Post-activation verification
5. Finalization

#### State Management
- JSON state file at `.state/switchover-<primary>__<secondary>.json`
- Tracks current phase, completed steps, configuration
- Records errors for debugging
- Enables resume operations

#### Validation Checks
- Namespace existence (both hubs)
- ACM version detection and matching
- OADP operator presence and health
- DataProtectionApplication configuration
- Backup completion status
- ClusterDeployment preserveOnDelete (CRITICAL)
- Passive sync status (Method 1)
- Observability component detection

#### Kubernetes Resources Managed
- BackupSchedule (pause/unpause/delete/create)
- ManagedCluster (annotations, deletion)
- Restore (create/patch/monitor)
- StatefulSet (Thanos compactor scaling)
- Deployment (observatorium-api restart)
- MultiClusterObservability (deletion)
- MultiClusterHub (deletion)
- ClusterDeployment (preserveOnDelete patching)

### Performance

#### Typical Execution Timeline
- Pre-flight validation: 2-3 minutes
- Primary preparation: 1-2 minutes
- Activation: 5-15 minutes
- Post-activation: 10-15 minutes
- Finalization: 5-10 minutes
- **Total: 30-45 minutes**

#### Polling Intervals
- Restore completion: 30 seconds
- ManagedCluster connection: 30 seconds
- Pod readiness: 5 seconds
- Backup creation: 30 seconds

[Unreleased]: https://github.com/tomazb/rh-acm-switchover/compare/v2.0.0...HEAD
[2.0.0]: https://github.com/tomazb/rh-acm-switchover/compare/v1.7.10...v2.0.0
[1.7.10]: https://github.com/tomazb/rh-acm-switchover/compare/v1.7.9...v1.7.10
[1.7.9]: https://github.com/tomazb/rh-acm-switchover/compare/v1.7.8...v1.7.9
[1.7.8]: https://github.com/tomazb/rh-acm-switchover/compare/v1.7.7...v1.7.8
[1.7.7]: https://github.com/tomazb/rh-acm-switchover/compare/v1.7.6...v1.7.7
[1.7.6]: https://github.com/tomazb/rh-acm-switchover/compare/v1.7.3...v1.7.6
[1.7.3]: https://github.com/tomazb/rh-acm-switchover/compare/v1.6.10...v1.7.3
[1.6.10]: https://github.com/tomazb/rh-acm-switchover/compare/v1.7.0...v1.6.10
[1.7.0]: https://github.com/tomazb/rh-acm-switchover/compare/v1.6.3...v1.7.0
[1.6.3]: https://github.com/tomazb/rh-acm-switchover/compare/v1.6.2...v1.6.3
[1.6.2]: https://github.com/tomazb/rh-acm-switchover/compare/v1.6.1...v1.6.2
[1.6.1]: https://github.com/tomazb/rh-acm-switchover/compare/v1.6.0...v1.6.1
[1.6.0]: https://github.com/tomazb/rh-acm-switchover/compare/v1.5.16...v1.6.0
[1.5.16]: https://github.com/tomazb/rh-acm-switchover/compare/v1.5.15...v1.5.16
[1.5.15]: https://github.com/tomazb/rh-acm-switchover/compare/v1.5.14...v1.5.15
[1.5.14]: https://github.com/tomazb/rh-acm-switchover/compare/v1.5.13...v1.5.14
[1.5.13]: https://github.com/tomazb/rh-acm-switchover/compare/v1.5.12...v1.5.13
[1.5.12]: https://github.com/tomazb/rh-acm-switchover/compare/v1.5.11...v1.5.12
[1.5.11]: https://github.com/tomazb/rh-acm-switchover/compare/v1.5.10...v1.5.11
[1.5.10]: https://github.com/tomazb/rh-acm-switchover/compare/v1.5.9...v1.5.10
[1.5.9]: https://github.com/tomazb/rh-acm-switchover/compare/v1.5.8...v1.5.9
[1.5.8]: https://github.com/tomazb/rh-acm-switchover/compare/v1.5.7...v1.5.8
[1.5.7]: https://github.com/tomazb/rh-acm-switchover/compare/v1.5.6...v1.5.7
[1.5.6]: https://github.com/tomazb/rh-acm-switchover/compare/v1.5.5...v1.5.6
[1.5.5]: https://github.com/tomazb/rh-acm-switchover/compare/v1.5.4...v1.5.5
[1.5.4]: https://github.com/tomazb/rh-acm-switchover/compare/v1.5.3...v1.5.4
[1.5.3]: https://github.com/tomazb/rh-acm-switchover/compare/v1.5.1...v1.5.3
[1.5.1]: https://github.com/tomazb/rh-acm-switchover/compare/v1.5.0...v1.5.1
[1.5.0]: https://github.com/tomazb/rh-acm-switchover/compare/v1.4.13...v1.5.0

#### Timeouts
- Restore completion: 30 minutes
- Cluster connection: 10 minutes
- Pod readiness: 5 minutes
- Backup verification: 10 minutes

### Security

#### Authentication
- Uses existing Kubernetes context credentials
- No credentials stored in script or state file
- Relies on RBAC permissions

#### Required RBAC Permissions
- Namespace read access
- Pod listing for health checks
- ACM custom resource read/write
- Deployment/StatefulSet scaling
- Backup/Restore resource management

#### Data Protection
- ClusterDeployment preserveOnDelete verification prevents cluster destruction
- Dry-run mode prevents accidental changes
- Validate-only mode for safety checks
- Interactive confirmations for destructive operations
- State file contains no sensitive data

### Known Limitations

#### Version Support
- Tested with ACM 2.11.x and 2.12.x
- May require updates for future ACM versions

#### Network Requirements
- Requires network access to both hub clusters
- Managed clusters must be able to reach secondary hub

#### Concurrent Operations
- Not designed for parallel switchovers to same secondary hub
- Use separate state files for parallel operations

#### Recovery
- Manual intervention required for catastrophic failures
- Reverse switchover (swap contexts) available for returning to original hub

### Troubleshooting

Common issues documented in docs/operations/usage.md:
- Clusters stuck in "Pending Import"
- No metrics in Grafana after switchover
- Restore stuck in "Running" phase
- ClusterDeployments missing preserveOnDelete

## Future Enhancements

### Planned for v1.1.0
- [ ] Parallel validation checks for faster pre-flight
- [ ] Progress bars using rich library
- [ ] Email/Slack notification support
- [ ] Metrics collection and reporting
- [ ] Enhanced structured logging (JSON output)

### Under Consideration
- [ ] Web UI for monitoring
- [ ] Multi-hub batch switchover
- [ ] Automated post-switchover testing
- [ ] Prometheus metrics export
- [ ] Helm chart for Kubernetes Job deployment
- [ ] Pre-switchover etcd snapshots

## Contributors

- Initial implementation based on ACM switchover runbook (November 2025)

## License

This project is licensed under the MIT License - see the LICENSE file for details.

---

---

## Migration Guides

### Migrating from Python 3.8 or Earlier

Starting with this release, ACM Switchover requires **Python 3.9 or later**. Python 3.8 reached end-of-life in October 2024 and is no longer supported.

#### Option 1: Upgrade System Python (Recommended)

**RHEL 8 / CentOS 8:**
```bash
# Install Python 3.9 from AppStream
sudo dnf install python39 python39-pip

# Use python3.9 explicitly
python3.9 -m venv venv
source venv/bin/activate
pip install -r requirements.txt
```

**RHEL 9 / Fedora:**
```bash
# Python 3.9+ is available by default
python3 --version  # Should show 3.9+
```

**Ubuntu 20.04+:**
```bash
sudo apt install python3.9 python3.9-venv
python3.9 -m venv venv
source venv/bin/activate
```

#### Option 2: Use Container Image

The container image includes Python 3.9 and all dependencies:

```bash
podman run --rm -it \
  -v ~/.kube:/root/.kube:ro \
  quay.io/tomazborstnar/acm-switchover:latest \
  --help
```

#### Option 3: Use pyenv for Multiple Python Versions

```bash
# Install pyenv
curl https://pyenv.run | bash

# Install Python 3.9+
pyenv install 3.11.0
pyenv local 3.11.0

# Create virtual environment
python -m venv venv
source venv/bin/activate
pip install -r requirements.txt
```

#### Official Python Upgrade Resources

- [Python Downloads](https://www.python.org/downloads/)
- [Red Hat Python Guide](https://access.redhat.com/documentation/en-us/red_hat_enterprise_linux/8/html/configuring_basic_system_settings/assembly_installing-and-using-python_configuring-basic_system_settings)
- [pyenv Installation](https://github.com/pyenv/pyenv#installation)

---

## Version History

### Version Numbering

- **Major version**: Breaking changes, significant architecture changes
- **Minor version**: New features, backward compatible
- **Patch version**: Bug fixes, documentation updates

### Release Process

1. Update CHANGELOG.md with new version
2. Tag release in git: `git tag -a v1.0.0 -m "Release v1.0.0"`
3. Push tag: `git push origin v1.0.0`
4. Create GitHub release with changelog excerpt

---

[1.4.11]: https://github.com/tomazb/rh-acm-switchover/compare/v1.4.10...v1.4.11
[1.4.10]: https://github.com/tomazb/rh-acm-switchover/compare/v1.4.9...v1.4.10
[1.4.9]: https://github.com/tomazb/rh-acm-switchover/compare/v1.4.8...v1.4.9
[1.4.8]: https://github.com/tomazb/rh-acm-switchover/compare/v1.4.7...v1.4.8
[1.4.7]: https://github.com/tomazb/rh-acm-switchover/compare/v1.4.6...v1.4.7
[1.4.6]: https://github.com/tomazb/rh-acm-switchover/compare/v1.4.5...v1.4.6
[1.4.5]: https://github.com/tomazb/rh-acm-switchover/compare/v1.4.4...v1.4.5
[1.4.4]: https://github.com/tomazb/rh-acm-switchover/compare/v1.4.3...v1.4.4
[1.4.3]: https://github.com/tomazb/rh-acm-switchover/compare/v1.4.2...v1.4.3
[1.4.2]: https://github.com/tomazb/rh-acm-switchover/compare/v1.4.1...v1.4.2
[1.4.1]: https://github.com/tomazb/rh-acm-switchover/compare/v1.4.0...v1.4.1
[1.4.0]: https://github.com/tomazb/rh-acm-switchover/compare/v1.3.3...v1.4.0
[1.3.3]: https://github.com/tomazb/rh-acm-switchover/compare/v1.3.2...v1.3.3
[1.3.2]: https://github.com/tomazb/rh-acm-switchover/compare/v1.3.1...v1.3.2
[1.3.1]: https://github.com/tomazb/rh-acm-switchover/compare/v1.3.0...v1.3.1
[1.3.0]: https://github.com/tomazb/rh-acm-switchover/compare/v1.2.0...v1.3.0
[1.2.0]: https://github.com/tomazb/rh-acm-switchover/compare/v1.1.0...v1.2.0
[1.1.0]: https://github.com/tomazb/rh-acm-switchover/compare/v1.0.0...v1.1.0
[1.0.0]: https://github.com/tomazb/rh-acm-switchover/releases/tag/v1.0.0
