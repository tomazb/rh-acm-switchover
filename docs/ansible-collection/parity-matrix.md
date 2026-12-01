# Parity Matrix

Date: 2026-05-13 (1.7.10 + live RBAC certification)
Allowed statuses: `Python only`, `dual-supported`, `collection only`, `deprecated`, `release-only`

Intentional parity changes require explicit operator approval before implementation. When a capability's support status changes, or approved work intentionally leaves a `dual-supported` capability divergent, record that decision here and update the related mapping/coexistence docs in the same change.

## Current Migration Baseline

| Capability | Status | Target Milestone | Notes |
| --- | --- | --- | --- |
| preflight validation | dual-supported | dual-supported | core parity requirement |
| primary prep | dual-supported | dual-supported | core parity requirement |
| activation | dual-supported | dual-supported | core parity requirement. Approved fail-closed divergence (#317): a named built-in read (the `import-controller-config` ConfigMap) whose 404 is not confirmed by live discovery is `error` (discovery unreadable or not for the requested group/version, or a kind/route mismatch) or `kind_not_served` (kind omitted) in the collection and absence in Python. A resolved route that is not the requested group/version, plural and scope is refused before any request (#320, collection-internal, fail-closed) — see [coexistence](../../ansible_collections/tomazb/acm_switchover/docs/coexistence.md). R4-04 migration evidence (PR C) is dual-supported with no new divergence: Backups are frozen and journaled before any Restore mutation. Restore PATCH and DELETE requests use UID/resourceVersion guards. CREATE sends one POST, never adopts or reconciles an existing object, and records identity only after validating the accepted response and a strict post-create read. Completion requires the lane-specific Velero child proof — see [coexistence](../../ansible_collections/tomazb/acm_switchover/docs/coexistence.md#r4-04-migration-evidence-transaction). |
| post-activation verification | dual-supported | dual-supported | core parity requirement. R4-04: readiness from strict inventory reads, the name check or a journaled `post_activation` waiver, and `post_activation.completed_at` written last; a resume past a completed post-activation phase without that evidence is refused on both sides — see [coexistence](../../ansible_collections/tomazb/acm_switchover/docs/coexistence.md#r4-04-migration-evidence-transaction). R4-06 PR 2: shared klusterlet endpoint identity. #362 refreshes Python selection and compares the complete selected batch before remediation; collection remediation already freshly proves mapped targets per invocation. Status remains dual-supported; the input models differ by design (Python `KUBECONFIG` discovery, collection per-cluster mapping) — see [coexistence](../../ansible_collections/tomazb/acm_switchover/docs/coexistence.md#r4-06-klusterlet-endpoint-identity). |
| finalization | dual-supported | dual-supported | core parity requirement. R4-04: the durable Restore-cleanup transaction (with recovery and audited repair), the BackupSchedule locator-absence gate, and the old-hub evidence gate are dual-supported — see [coexistence](../../ansible_collections/tomazb/acm_switchover/docs/coexistence.md#r4-04-migration-evidence-transaction). |
| RBAC self-validation | dual-supported | dual-supported | core parity requirement |
| machine-readable reports | dual-supported | dual-supported | Python and collection both write schema version `1.0` report artifacts |
| persistent checkpoints | dual-supported | dual-supported | Phase 4 collection implementation complete; Python state and collection checkpoints both bind resume validation to hub context plus live cluster UID. Corrupt stores are handled alike (R4-04 PR B): a Python state file or collection checkpoint that is not valid JSON or whose top level is not a JSON object gets a forensic copy, stays in place, and fails every later run until an explicit reset (`--reset-state` / `checkpoint.reset: true`) or removal; the collection previously moved it aside. Non-mutating collection runs report the corruption without the copy. Python state is always on. Collection execute mode needs `checkpoint.enabled: true` for activation (R4-04): the migration journal lives only in the checkpoint. Each form factor keeps its own journal; there is no cross-form-factor resume. |
| Argo CD management | dual-supported | dual-supported | Phase 5 collection implementation complete. With a migration journal, resume-on-failure in both form factors records a durable re-pause marker, never rewinds to primary prep, and re-pauses on retry (PR C decisions amendment section 2.2). |
| discovery | dual-supported | dual-supported | Collection provides classification/reporting and bridge guidance; `scripts/discover-hub.sh` remains the full context-enumeration bridge |
| decommission | dual-supported | dual-supported | Collection defaults observability detection to `auto`. MultiClusterObservability teardown is a fail-closed completion contract on both sides, not a warning: a UID-preconditioned guarded delete (Python `delete_custom_resource_preconditioned`, collection `acm_uid_guarded_delete`) through the shared per-resource phase vocabulary `delete_started` → `cr_absent` → `drain_pending` → `drained` → `completed`, with a fresh live completion proof required before `completed` and re-proved (never trusted) on every resume. On an integrated switchover, that delete is additionally gated on fresh destination-observability proof (`destination_observability_gate` / `destination_observability_gate.yml`) before the durable write, overridable only for a proven-absent destination via `--acknowledge-observability-not-migrated` / `acm_switchover_decommission.acknowledge_observability_not_migrated`, valid only with `old_hub_action: decommission`. `MultiClusterHub` teardown is likewise a fail-closed completion contract on both form factors (#290): strict zero/one/many target resolution, the durable target name/UID plus the captured operator identity (or an explicit unavailable identity) written before the UID-preconditioned delete, Pod drain decided by owner chain to that recorded operator Deployment instead of Pod-name prefixes, and a bounded drain that fails on timeout, on an unreadable pass, or on a recorded identity that no longer holds. A `completed` record carries the three completion-evidence fields (`observed_at`, `resource_versions`, `absence_proofs`) in one of the permitted proof modes, written only from the final live pass and re-proved live on every resume. Python and the Collection behave identically here (apart from the #317 fail-closed read divergences recorded below) while their durable formats stay independent — see [architecture.md](../development/architecture.md#multiclusterhub-teardown) and [usage.md](../operations/usage.md#decommission-old-hub). Both form factors now carry durable teardown state before the first delete and fail closed without it: Python through `RunRecord`, the Collection through a `decommission` checkpoint phase owned by `playbooks/decommission.yml`. The durable formats stay independent and non-interchangeable — what is held in parity is the operator-visible safety semantics (durable state before the first delete, identity bound to a physical hub, refusal behaviour), not the vocabulary. The substep outcomes are a separate shared contract: both form factors share `not_requested`, `precondition_noop`, `completed`, `refused`, and `failed`, and `precondition_noop` is not `completed`. The collection role does not emit `refused`. "Identity bound to a physical hub" in that clause means resume continuity of a recorded cluster where this capability records one, plus resource-UID binding; it is not initial wrong-target protection (SSA-02). Operator meanings are in [usage.md](../operations/usage.md#decommission-old-hub). `validate` is refused for the Collection decommission role; elsewhere it is a non-mutating preview, except RBAC bootstrap and standalone Argo CD resume, which refuse it as Python does (#284). Approved fail-closed divergence (#317), built-in reads: a named built-in read (observability or ACM Namespace, operator Deployment or ReplicaSet) whose 404 is not confirmed by live discovery is `error` (discovery unreadable or not for the requested group/version, or a kind/route mismatch) or `kind_not_served` (kind omitted) in the collection and absence in Python. Custom-resource reads (MultiClusterObservability, ManagedCluster, MultiClusterHub, ClusterDeployment, ClusterServiceVersion) whose live discovery is structurally readable but whose `APIResourceList.groupVersion` is missing, empty, not a string, or not the requested group/version are `error` / `ERROR` on both form factors since #321 aligned Python's prover with the collection's (the #317 approval and its PR #324 extension are retired). Second, separate approved fail-closed divergence (#317, approved after implementation), custom-resource named reads from a stale cached route: when a named GET on the route kubernetes.core resolved (possibly from its on-disk discovery cache) returns 404 and the resolved plural is not the canonical resource name or fresh live discovery shows a different Kubernetes kind or scope, the collection returns `error` while Python, which reads the caller's fixed route, can read the object or report `OBJECT_ABSENT` (or `CRD_ABSENT` when live discovery also omits the canonical name); the collection checks are not weakened and no fallback is added; the earlier built-in approval and the since-retired `groupVersion` approval do not cover this case, and this approval does not cover LIST routing (#320); Python is unchanged by #317; this approval is also recorded as an operator-granted exception to the approval-before-implementation rule. Custom-resource reads against conformant discovery and a cached route that still matches it stay parity-aligned. Custom-resource GET and LIST prove live discovery before the request on both sides (#322). The collection refuses, before any request, a resolved route that is not the requested group/version, canonical plural and scope, so a stale or foreign cached scope never publishes another scope's inventory; this collection-internal case fails closed where Python reads its fixed route (#320) — see [coexistence](../../ansible_collections/tomazb/acm_switchover/docs/coexistence.md) |
| RBAC bootstrap | dual-supported | dual-supported | Phase 6 collection implementation complete; scripts/setup-rbac.sh deprecated |
| RBAC live certification | release-only | release-only | Live permission validation via SubjectAccessReview; opt-in via `ACM_ENABLE_LIVE_RBAC_CERTIFICATION`; complements static RBAC parity checks |

Backup continuity remains `dual-supported`. The [#342 change](https://github.com/tomazb/rh-acm-switchover/pull/369)
adds independent creation-time and terminal Backup proof before historical finalization
or a completed no-op. Existing names, markers, boundaries and journal formats remain
unchanged. Python alone has its absent-only historical enable-step fallback and recorded
name; Collection keeps its current latest-fresh selection. These existing input models
do not authorize cross-runtime resume or an intentional parity change. The
approved active terminal-journal route requires ordinary new enablement and strict
post-boundary proof in both forms; it never certifies historical enablement or permits
COMPLETED replay. Existing pre-enable observability ordering is retained. The
[operator contract](../operations/usage.md#backup-continuity-and-historical-checkpoints)
owns details and read-only assessment guidance. The separate
[#367 cadence correction](https://github.com/tomazb/rh-acm-switchover/issues/367)
is integrated. Acceptance requires both supported lanes to pass the healthy shipped
role and playbook execute paths, alongside the compatibility validation and review gates. Task fragments,
module positives and completed no-ops do not substitute for that gate. The unrelated
[#352 klusterlet marker residual](https://github.com/tomazb/rh-acm-switchover/issues/352)
remains separately tracked.

## Milestone Gates

1. Collection preview
2. Dual-supported
3. Collection-primary
4. Python read-only
5. Python retirement

The matrix is the migration control document. Do not invent alternate status vocabularies in follow-on plans or leave approved status changes undocumented here.

## Parity Enforcement

Cross-implementation contracts are enforced by automated parity tests in `tests/`:

| Test File | Contract Enforced |
| --- | --- |
| `tests/test_constants_parity.py` | ~18 shared constants match between `lib/constants.py` and `plugins/module_utils/constants.py` |
| `tests/test_strict_read_parity.py` | Real strict-read producers agree on complete inventories and fail-closed outcomes, including malformed pagination tokens without partial items or revisions (#345) |
| `tests/test_rbac_collection_parity.py` | Python `RBACValidator` permission matrix matches collection `acm_rbac_validate` expansion |
| `tests/test_argocd_constants_parity.py` | `ACM_KINDS`, `ACM_NAMESPACES`, and `build_pause_patch` match between Python and collection |
| `tests/test_validation_parity.py` and collection `test_validation_parity_fixture.py` | Shared validation fixture keeps Argo CD option rules and safe-path policy aligned |
| `tests/test_migration_evidence_parity.py` | R4-04 pure model (Backup selection, child evidence, journal, post-activation and cleanup decisions) over `tests/fixtures/r4_04_migration_evidence_vectors.json` |
| `tests/test_activation_transaction_parity.py`, `tests/test_post_activation_transaction_parity.py`, `tests/test_restore_cleanup_transaction_parity.py` | The R4-04 activation, post-activation and Restore-cleanup transactions decide, mutate and journal identically over identical fake hubs |
| `tests/ansible_engine/test_restore_guarded_mutation_parity.py` | Guarded Restore patch, delete and create classify identically |
| `tests/ansible_engine/test_managed_cluster_expectation_parity.py` | Additive ManagedCluster count/name expectations resolve identically |
| `tests/release/scenarios/test_runtime_parity.py` | Release runtime parity required fields cover switchover, restore-only, decommission, RBAC/bootstrap, checkpoint, and report artifact contracts |
| `tests/release/adapters/test_ansible.py` and `tests/release/scenarios/test_catalog.py` | Release scenario wiring discovers decommission artifacts and keeps optional resilience scenarios selectable |

These tests run in CI and must remain green. Add a new test or assertion whenever a new shared constant or behavioral contract is added.

## Phase 2 Preflight Check Coverage

| Capability | Python Status | Collection Status | Phase | Notes |
| --- | --- | --- | --- | --- |
| Kubeconfig validation | implemented | dual-supported | 2 | Connectivity and safe-path coverage landed in Phase 2 |
| ACM version validation | implemented | dual-supported | 2 | Collection preflight enforces exact ACM version equality like Python, and both refuse an ACM minor with no pinned controller contract (`unknown_acm_minor`) or a hub without exactly one MultiClusterHub, at preflight and again at the primary-preparation entry (#418) |
| Namespace validation | implemented | dual-supported | 2 | Backup namespaces validated on both hubs |
| Observability detection | implemented | dual-supported | 2 | Collection preflight records observability presence or skip state |
| Backup validation | implemented | dual-supported | 2 | Backup, BackupSchedule, BSL, latest Completed backup, and in-progress wait checks are aligned |
| ManagedCluster backup validation | implemented | dual-supported | 2 | Collection preflight requires a completed managed-clusters backup when joined clusters exist |
| ClusterDeployment validation | implemented | dual-supported | 2 | Collection preflight requires Hive ClusterDeployment resources |
| Passive sync validation | implemented | dual-supported | 2 | Secondary passive restore required for passive method |
| RBAC self-validation (SelfSubjectAccessReview) | implemented | dual-supported | 2 | Collection module mirrors Python RBAC gate |
| Structured validation results | implemented | dual-supported | 2 | Report artifact written before role failure |

Normal two-hub distinct physical-hub identity is part of the existing dual-supported
preflight contract. Both form factors reject equal context names and equal live
`kube-system` Namespace UIDs before mutation. This records equivalent operator
behavior only; it does not change a capability status or permit runtime
cross-imports.
