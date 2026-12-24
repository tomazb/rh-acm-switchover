# ACM Switchover - Architecture & Design

**Last Updated**: 2026-08-12

## Overview

`rh-acm-switchover` is a Python-first operational CLI for orchestrating ACM hub switchover between a primary and secondary hub. The design favors explicit phases, resumable state, strong validation, and operator-visible safety checks over hidden automation.

The codebase also includes shell helpers for discovery, validation, RBAC bootstrap, and kubeconfig generation. Argo CD auto-sync *management* is not among them: the shell layer only detects ACM-touching Argo CD Applications and reports the drift risk, directing the operator to the Python `--argocd-manage` feature (`scripts/lib-common.sh:1069`). The Python CLI is the main control plane; the shell scripts are focused operational companions.

## Current Project Structure

```text
rh-acm-switchover/
├── acm_switchover.py              # Main CLI entrypoint; dispatches to operation runners
├── check_rbac.py                  # RBAC validation CLI
├── show_state.py                  # State file inspection helper
├── run_tests.sh                   # Test wrapper
├── lib/
│   ├── __init__.py
│   ├── argocd.py                  # Argo CD discovery, pause, and resume helpers
│   ├── argocd_register.py         # ArgocdPauseRegister: pause register (ADR-0001)
│   ├── argocd_register_store.py   # PauseRegisterStore: register durable-state codec
│   ├── argocd_resume.py           # --argocd-resume-only flow
│   ├── cli_outcomes.py            # CLI exit paths and phase report assembly
│   ├── constants.py               # Shared constants and timeouts
│   ├── exceptions.py              # Switchover exception hierarchy
│   ├── gitops_detector.py         # GitOps marker collection and reporting
│   ├── kube_client.py             # Kubernetes API wrapper with retries/dry-run support
│   ├── operation_runners.py       # Switchover/restore-only operation runners
│   ├── path_safety.py             # Filesystem path safety validation
│   ├── rbac_validator.py          # Permission validation helpers
│   ├── report_artifacts.py        # Machine-readable report artifacts
│   ├── run_record.py              # RunRecord facade: cross-phase run facts; RunSummary
│   ├── runtime_bootstrap.py       # Client/state-file/state-dir resolution (env posture)
│   ├── utils.py                   # StateManager, Phase enum, logging, helpers
│   ├── validation.py              # CLI and input validation
│   ├── waiter.py                  # Polling and wait utilities
│   └── workflow.py                # Phase-flow execution engine
├── modules/
│   ├── activation.py              # Secondary hub activation logic
│   ├── backup_schedule.py         # BackupSchedule helpers
│   ├── decommission.py            # Old-hub teardown workflow
│   ├── finalization.py            # New-primary finalization and old-hub handling
│   ├── post_activation.py         # ManagedCluster and Observability verification
│   ├── preflight/
│   │   ├── backup_validators.py
│   │   ├── base_validator.py
│   │   ├── cluster_validators.py
│   │   ├── import_secret_read.py  # Import Secret read preflight on the new hub (#628)
│   │   ├── managed_cluster_rbac.py  # Spoke RBAC preflight
│   │   ├── namespace_validators.py
│   │   ├── reporter.py
│   │   └── version_validators.py
│   ├── preflight_coordinator.py   # Modular preflight orchestration
│   └── primary_prep.py            # Old-primary preparation logic
├── scripts/
│   ├── discover-hub.sh            # Hub discovery and preflight launcher
│   ├── generate-merged-kubeconfig.sh
│   ├── generate-sa-kubeconfig.sh
│   ├── postflight-check.sh
│   ├── preflight-check.sh
│   ├── setup-rbac.sh
│   └── lib-common.sh
├── deploy/                        # RBAC, Helm, ACM policies
├── tests/                         # Unit, integration, and E2E-oriented pytest coverage
├── ansible_collections/tomazb/acm_switchover/  # Ansible Collection (second form factor)
│   ├── playbooks/                 # Operator entrypoints (switchover, preflight, decommission, …)
│   ├── roles/                     # Phase modules (preflight, primary_prep, activation, …)
│   ├── plugins/
│   │   ├── modules/               # Custom Ansible modules
│   │   ├── module_utils/          # Shared utilities (constants, argocd, gitops, …)
│   │   └── action/                # Action plugins (checkpoint_phase)
│   └── tests/unit/                # pytest-based unit tests for the collection
└── docs/
```

## Runtime Branches

The entrypoint exposes five distinct execution branches:

1. **Standard switchover path**
   - Uses state tracking, two `KubeClient` instances, phased execution, and optional Argo CD management.
2. **Setup path (`--setup`)**
   - Bypasses switchover state/phases and shells out to `scripts/setup-rbac.sh`.
3. **Decommission path (`--decommission`)**
   - Bypasses the phased switchover workflow and runs the old-hub teardown flow directly.
4. **Argo CD resume-only path (`--argocd-resume-only`)**
   - Loads recorded pause state and resumes Application auto-sync without running switchover phases.
   - Rejects `--reset-state` before state initialization to preserve the pause register.
5. **Restore-only path (`--restore-only`)**
   - Single-hub restore from S3 backups. No primary hub needed. Skips PRIMARY_PREP, runs secondary-only preflight, and can optionally pause Argo CD apps on the secondary hub before activation.

```mermaid
flowchart TD
    A[CLI args parsed] --> AV{Resume-only with reset?}
    AV -->|yes| AX[Refuse before state initialization]
    AV -->|no| B{Mode}
    B -->|--setup| C[Run setup-rbac.sh wrapper]
    B -->|--decommission| D[Run decommission flow]
    B -->|--argocd-resume-only| E[Load state and resume recorded Argo CD apps]
    B -->|--restore-only| R[Initialize state and secondary client]
    B -->|standard switchover| F[Initialize state and clients]
    C --> C1{Success?}
    C1 -->|yes| C2[Exit 0]
    C1 -->|no| C3[Exit 1]
    D --> D1{Success?}
    D1 -->|yes| D2[Exit 0]
    D1 -->|no| D3[Exit 1]
    E --> E1{Success?}
    E1 -->|yes| E2[Exit 0]
    E1 -->|no| E3[Exit 1]
    R --> RG[PREFLIGHT secondary-only]
    RG --> RP{--argocd-manage?}
    RP -->|yes| RQ[Pause ACM-touching<br/>Argo CD Applications<br/>on secondary]
    RP -->|no| RI[ACTIVATION full restore]
    RQ -->|Discovery and pause succeed or skip| RI
    RI --> RJ[POST_ACTIVATION]
    RJ --> RM[FINALIZATION backups-only]
    RM --> RK[COMPLETED]
    RG --> RL[FAILED]
    RQ -->|Discovery or pause fails| RL
    RI --> RL
    RJ --> RL
    RM --> RL
    F --> G[PREFLIGHT]
    G --> H[PRIMARY_PREP]
    H --> I[ACTIVATION]
    I --> J[POST_ACTIVATION]
    J --> M[FINALIZATION]
    M --> K[COMPLETED]
    G --> L[FAILED]
    H --> L
    I --> L
    J --> L
    M --> L
```

## Core Design Principles

### Idempotency

Every mutating workflow step is designed to be re-runnable.

- State tracks completed steps by name
- Each step checks state before running
- Re-runs skip work already completed
- Phase transitions are explicit and persisted immediately

### Fail fast with clear errors

The architecture distinguishes validation failures, recoverable API issues, and fatal workflow errors.

- Critical preflight failures stop before mutation
- Terminal restore states fail explicitly
- State captures phase and error context for reruns and debugging
- The orchestrator only reports `COMPLETED` after each successful phase handler leaves durable state in the expected resulting phase; mismatches are recorded against the expected phase and transition the run to `FAILED`

### Explicit over implicit

- CLI flags choose major workflow branches
- Old-hub disposition is always explicit via `--old-hub-action`
- GitOps handling is opt-in for mutation and explicit for detection
- Decommission is a separate mode rather than an automatic side effect

### Minimize hidden side effects

- `--dry-run` logs intended operations instead of mutating cluster resources
- `--dry-run` keeps rehearsal state in memory and leaves the checkpoint file untouched
- `--validate-only` runs checks without entering mutation phases
- Setup mode and resume-only mode are isolated from the main switchover control flow

## Main Components

### `acm_switchover.py`

The entrypoint owns:

- CLI argument parsing and cross-argument validation entry (`parse_args`, `validate_args`)
- logger setup
- runtime bootstrap (client, state-file, and state-directory resolution)
- construction of the runner hook dataclasses (`_build_switchover_runner_hooks`,
  `_build_restore_only_runner_hooks`, `_build_operation_dispatch_hooks`, `acm_switchover.py:390`)
- in-memory checkpoint handling for dry-run, including the `run_switchover` and `run_restore_only` wrappers
- the concrete phase adapters the hooks point at — `_run_phase_preflight`,
  `_run_phase_primary_prep`, `_run_phase_activation`, `_run_phase_post_activation`,
  `_run_phase_finalization` — all five defined in `acm_switchover.py`, at lines 616, 773, 801,
  831, and 886 respectively
- the setup-mode branch, which is taken before state and clients are created
  (`acm_switchover.py:1231`)
- dispatch into the operation runners

What was genuinely extracted is the *ordered phase flow* and the completed/failed-state entry
decisions, now in `lib/workflow.py`, and operation dispatch, now in `lib/operation_runners.py`.
The three hook dataclasses are a real seam: the runners can be exercised without a live client.
The entrypoint is not, however, reduced to parsing and dispatch — it still supplies every phase
adapter behind those hooks and owns dry-run state rollback. Resume-only branching is not in the
entrypoint either; `lib/cli_outcomes.py:196` chooses between the Argo CD resume-only path and
`execute_operation`. Phase modules own resource-specific behaviour.

### `lib/operation_runners.py`

Owns operation dispatch and the two runner implementations:

- `execute_operation` — the shared dispatch path
- `run_switchover_impl` — the standard switchover operation
- `run_restore_only_impl` — the single-hub restore-only operation

The seam between dispatch and each operation is a set of hook dataclasses —
`OperationDispatchHooks`, `SwitchoverRunnerHooks`, and `RestoreOnlyRunnerHooks` — so the runners
can be exercised without a live client.

### `lib/workflow.py`

Owns phase-flow execution and state-driven entry decisions:

- `run_phase_flow` — drives the ordered phase handlers
- `handle_completed_state` — requires current read-only Backup proof before a recent completed no-op
- `handle_failed_state` — prepares a failed state for retry, or exits when the retry phase is unknown
- `run_validate_only_preflight` — the validate-only path
- `refuse_predictable_journal_reset` — refuses, before any write, a `--force` run whose implicit
  reset would discard a migration journal

Before any phase work, `run_phase_flow` runs the `before_phases` hook, which re-pauses Argo CD when
a failure rescue left the re-pause marker. It then refuses a resume at finalization whose migration
journal lacks `restore.completed_at` or `post_activation.completed_at` (dry-run excepted); the refusal
names the `current_phase` the operator can set to re-record that evidence against the kept journal.
Like the collection, a retry therefore re-pauses first, and Argo CD stays paused while the operator
follows the refusal guidance.

`CompletedStateConfig`, `FailedStateConfig`, and `CompletionLogConfig` carry the parameters for
these decisions, keeping the banners and exit behaviour consistent across operations.

### `lib/utils.py`

Provides the operational scaffolding:

- `Phase` enum
- `StateManager`
- `dry_run_skip`
- logging setup
- version helpers and utility functions

`StateManager` is the backbone for resumability. It owns the durable file and persists:

- current phase
- completed steps
- cross-phase run facts, reached only through the `RunRecord` facade (see below)
- Argo CD pause metadata
- error history

Critical checkpoints call `flush_state()`. Non-critical changes call `save_state()`.
Dry-run suppresses checkpoint writes from state initialization through shutdown. Direct calls to the switchover
and restore-only wrappers also discard rehearsal changes from the caller's in-memory state. Validate-only
runs suppress checkpoint persistence (unless `--reset-state` is explicitly requested), skip recording hub facts
and ManagedCluster expectations, and restore durable phase, error, completed-step, and config state in memory
while keeping fresh preflight results available for report output. Completed Backup
assessment reads retained state without writing checkpoints, including on interruption or unexpected failure.

The main switchover and restore-only phase loops assert the expected durable phase
after each handler that returns success. This keeps resume and completion
criteria tied to `StateManager.current_phase`, not just a handler return value,
and prevents a stale or invalid phase from falling through to `COMPLETED`.

### `lib/run_record.py`

`RunRecord` is the facade for cross-phase run facts — what preflight discovered, and what each
phase recorded for later phases or reports. It exposes only named, typed operations
(`HubFacts`, `ManagedClusterExpectation`, `StepRecord`, `ErrorRecord`, `RunSummary`). R4-04 adds the
migration journal (`migration_backups()` / `record_migration_backups()`, which validate the whole
journal and every transition and persist it as one forced-durable value) and the Argo CD re-pause
marker (`record_argocd_repause_required()`, `argocd_repause_required()`,
`clear_argocd_repause_required()`), which lives outside the journal.

The split matters: the durable file behind the run belongs to `StateManager`, but the vocabulary
of the cross-phase fact keys belongs to `RunRecord` alone. Reaching those `RunRecord`-owned
persisted keys directly, outside the facade, is a contract violation — see the Run record entry
in [`CONTEXT.md`](../../CONTEXT.md).

The prohibition is scoped to those keys, not to the whole durable file. The pause-register
modules (`lib/argocd_register.py`, `lib/argocd_register_store.py`) hold a documented allowance
(issue #208) to reach their own persisted pause-register keys through `StateManager`'s private
storage accessors, which `lib/utils.py:570` records explicitly. Those keys are the pause
register's, not `RunRecord`'s, so no facade is bypassed.

### `lib/kube_client.py`

Wraps Kubernetes API operations with:

- per-context client loading
- dry-run-aware mutators
- retry behavior for transient failures
- explicit per-request timeouts for read, list, create, patch, scale, and log calls
- common helpers for Deployments, StatefulSets, Pods, and custom resources

This layer centralizes Kubernetes interaction so workflow modules can stay focused on ACM behavior. The default
request timeout is 30 seconds. Tenacity remains the retry layer for wrapped helpers, while urllib3 client retries stay
disabled to avoid multiplying retry attempts below the workflow code.

### `lib/strict_read.py` and the strict read surface on `lib/kube_client.py`

`lib/strict_read.py` owns one small outcome algebra shared, by mirrored implementation rather than
by import, with the Ansible Collection. A `StrictReadOutcome` carries exactly one
`StrictReadStatus` — `ITEMS`, `CRD_ABSENT`, `NAMESPACE_ABSENT`, `OBJECT_ABSENT`, or `ERROR` — and
the value type itself enforces the rules the decommission and migration-evidence slices depend on:

- an error is never an absence proof, and an absence proof is never an error;
- neither an error nor an absence proof may carry an inventory;
- neither may carry a `resourceVersion`, so no producer can synthesize provenance.

`lib/kube_client.py` keeps its existing readers unchanged and adds six strict producers beside
them: `list_custom_resources_strict`, `get_custom_resource_strict`, `get_namespace_strict`,
`list_pods_strict`, `get_deployment_strict`, and `get_replicaset_strict`. They are a closed
surface — no caller composes its own strict read — and each one either publishes a real revision
or does not succeed. A strict list drains every page under a fixed page size and a page budget,
requires every page of one read to be served at the revision its first page established, and
restarts the whole read exactly once when a continuation expires, discarding both the accumulated
prefix and the abandoned revision. A partial prefix never escapes; an incomplete read is an error.

**Kind absence needs its own proof.** The dynamic client's discovery cache substitutes an empty
resource list for some discovery-fetch failures, and the substituted set is not stable across the
supported client range, so a lookup miss cannot distinguish an unserved kind from an unreachable
API server. `KubeClient._discovery_serves` therefore issues its own bounded discovery request and
returns `CRD_ABSENT` only for a successful, decoded, structurally valid `APIResourceList` that
lacks the requested resource. Every other discovery outcome is an error.

**The canonical resource name flows from the caller.** Both form factors take the exact canonical
Kubernetes APIResource name (for example `multiclusterobservabilities`) as an explicit input and
never derive it from `kind`. There is no inflector, no suffix rule, and no fallback, because a
synthesized plural would miss a discovery entry and turn a served kind into a false absence.

**Both form factors, one contract.** The Collection's `acm_k8s_read_outcome` module implements the
same algebra independently: `kind_not_served` maps to `CRD_ABSENT`, a complete `resources` list to
`ITEMS`, and its `resource_version` result key to `StrictReadOutcome.resource_version` with
identical semantics on every outcome. The two runtimes share no code; `tests/test_strict_read_parity.py`
drives one declared vector set through both implementations and is what keeps them equal.

### `lib/waiter.py`

Provides explicit polling contracts through `WaitConditionResult`. Polling sleeps are capped to the remaining timeout
budget, including fast-poll intervals, so wait loops do not exceed their configured deadline because of a final
oversized sleep.

### `lib/validation.py`

Enforces CLI and input safety:

- context and filesystem path validation
- cross-argument validation
- guardrails for setup, decommission, activation, and Argo CD flags

This prevents invalid mode combinations from reaching workflow execution.

### `lib/argocd.py` and `lib/gitops_detector.py`

These modules separate two related but different concerns:

- `gitops_detector.py`: generic GitOps ownership marker collection and reporting
- `argocd.py`: Argo CD-specific discovery, ACM-impact analysis, pause, and resume operations

This split keeps generic “warn about drift risk” logic separate from “mutate Argo CD Applications” logic.

## Phase Modules

### Preflight

`modules/preflight_coordinator.py` orchestrates the modular validators in `modules/preflight/`.

Checks include:

- required namespaces and ACM resources
- ACM version detection and compatibility from one unique strict MultiClusterHub read, including
  the refusal of an ACM minor with no pinned controller contract (`unknown_acm_minor`,
  `lib/acm_minor_contract.py`; primary preparation decides it again at its entry)
- OADP and DataProtectionApplication health
- backup readiness and passive restore readiness
- ClusterDeployment protection
- Hub RBAC validation, then after the strict primary inventory read, the validated kubeconfig
  load, the spoke RBAC check for selected managed clusters and, for the same clusters, the review
  of the opt-in import Secret read on the secondary hub
- optional GitOps and Argo CD impact reporting

The deprecated `modules/preflight_validators.py` compatibility shim has been removed; import validators from `modules.preflight` directly.

### Primary preparation

`modules/primary_prep.py` prepares the old primary hub by:

- pausing `BackupSchedule`
- disabling cluster auto-import
- scaling down Thanos compactor when needed
- pausing ACM-touching Argo CD Applications when requested

### Activation

`modules/activation.py` promotes the secondary hub.

It supports:

- passive method activation
- full restore creation
- restore deletion propagation handling for `--activation-method restore`
- managed-cluster name and count enforcement
- temporary auto-import strategy handling for newer ACM versions

Activation is the R4-04 migration transaction's first owner. The pure decisions live in
`lib/migration_evidence.py` (Backup selection), `lib/migration_child_evidence.py` (Velero child
roles, cohort and completion) and `lib/migration_journal.py` (the journal schema and transitions);
the module performs the strict reads, the guarded mutations and the journal writes, in this order:

```mermaid
flowchart TD
    A[Activation step] --> B{Journal recorded?}
    B -->|no| C[Strict Backup inventory<br/>predict controller selection]
    C --> D[Journal frozen Backups<br/>forced-durable, before any mutation]
    B -->|yes| E[Require same mutation kind<br/>and ACM minor, never refreeze]
    D --> F{Mutation kind}
    E --> P{Accepted mutation recorded?}
    P -->|no| F
    P -->|yes| Q[Strictly reconcile journaled Restore<br/>and frozen Backups, no mutation]
    Q --> M
    F -->|passive_patch| G[Final pre-PATCH strict reads<br/>legacy hive/cluster prediction]
    G --> H[JSON Patch guarded by UID,<br/>resourceVersion and raw field]
    F -->|passive_restore / full_restore| I[Refuse an unowned Restore<br/>at the target name]
    I --> J[Guarded delete of the passive<br/>sync Restore, when one exists]
    J --> K[Re-prove frozen Backups,<br/>then one POST create, never adopted]
    H --> L[Strict post-read binds UID<br/>and generation into the journal]
    K --> L
    L --> M[Poll ACM phase and Velero children,<br/>names or waiver, count floor]
    M --> N[Fresh completion proof]
    N --> O[Journal completion bundle,<br/>then restore.completed_at last]
```

A non-accepted mutation records nothing and is never rolled back or retried automatically; the
next run re-proves the hub from the journal. Dry-run performs the reads and predictions and writes
nothing.

Important activation-related flags:

- `--activation-method`
- `--min-managed-clusters`
- `--manage-auto-import-strategy`

### Post-activation

`modules/post_activation.py` verifies the promoted hub by checking:

- `ManagedCluster` join and availability conditions
- observability component health and restarts
- follow-up guidance for operator verification

An executing run first requires the journal with `restore.completed_at`
(`lib/migration_post_activation.py`). On every attempt, step markers notwithstanding, it proves
readiness from strict inventory reads with a bounded wait and records
`post_activation.names_verified_at` (or journals a `post_activation`-scoped waiver), and it records
`post_activation.completed_at` last, after every other post-activation operation succeeded.

Python guards the klusterlet gate with `verify_klusterlet_connections_v2` at both existing
call sites. The unversioned entry is retained for audit but cannot satisfy this step on
normal post-activation entry. Existing `StepContext` persists the new marker only after
an exception-free return; subsequent attempts retain its idempotent skip behavior. This
keeps the outer state schema, `completed_steps` shape and journal schema unchanged. A
marker records the gate's defined behavior, including documented non-fatal skips, rather
than a fresh observation on every invocation.

The [approved #352 scope](https://github.com/tomazb/rh-acm-switchover/issues/352#issuecomment-6216683521)
does not rewind finalization or completed checkpoints. Unknown legacy-marker provenance
beyond post-activation requires the [operator hold](../operations/usage.md#legacy-python-klusterlet-checkpoint-hold);
that population stays under the hold. `lib/workflow.py` logs one warning when a run resumes at
finalization or reaches the completed no-op with only the unversioned marker. The warning
changes no return value, state or journal, and nothing re-verifies the marker automatically
(#352). Phase flow and runner eligibility are unchanged.

Klusterlet selection reads a fresh complete strict ManagedCluster inventory and
retains immutable name/UID/API URL associations alongside classification's credential
snapshots. Before any remediation worker starts, a second complete strict inventory
must match every selected non-local name, UID and normalized URL. A failed read or
changed association refuses the entire batch without a step marker. UID continuity
is required only for a mutating batch. The gate preserves the selected snapshots
and import-endpoint/client-binding checks; it does not close races after the read.

### Finalization

`modules/finalization.py` completes switchover by:

- running the durable Restore-cleanup transaction for the journaled Restore
- re-enabling or recreating `BackupSchedule`
- verifying new backups after promotion
- handling the old hub according to `--old-hub-action`

`modules/backup_continuity.py` owns read-only Backup proof. `Finalization` calls it
for continuity and integrity; the CLI wires the same proof into workflow-owned active
and completed entry guards. `RunRecord.backup_continuity_inputs()` exposes raw boundary
presence, name and step facts without changing the persisted format. Complete strict
inventory precedes recorded-name reuse, and bounded failed polls retain the good
baseline. Creation must fall between the trustworthy enable boundary and observation, and a
present `status.startTimestamp` must not precede the boundary, since Velero's storage sync gives
Backups taken elsewhere a new creation time (#682); terminal GETs must retain name/UID,
ownership and clean `Completed` status with a start time.

The Collection independently implements the rule in
`plugins/module_utils/backup_continuity.py`, behind `acm_backup_continuity`.
`assess_completed.yml` runs before ordinary checkpoint entry in both playbooks and
the direct finalization role. Completed identity and Backup assessment stay outside
mutation-capable rescue; active retry proof follows required re-pause and precedes
cleanup/enable. Raw finalization history with no boundary refuses unless a canonical
journal and raw absence of all supported Backup history permit the bounded active route.
Unfinished cleanup resumes its existing checks or audited repair. Valid terminal cleanup
permits the separately approved ordinary new enable-and-proof attempt; it does not prove
historical enablement. Owed old-hub observability cleanup retains its existing pre-enable
order and journal/locator gates. New proof precedes later old-hub handling and success.
Historical restore-only cannot use the no-schedule exception. COMPLETED remains read-only.
No proof cache, checkpoint version or generic lifecycle mechanism is added.

```mermaid
flowchart TD
    E[Invocation entry] --> C{Already completed?}
    C -->|yes| I[Read-only retained identity and current Backup proof]
    I -->|proved| N[Read-only no-op]
    I -->|unproved| R[Refuse without checkpoint writes or replay]
    C -->|no| P[Existing identity and required Argo CD re-pause]
    P --> H{Historical Backup evidence?}
    H -->|yes| V[Fresh Backup proof before cleanup or enable]
    V -->|unproved| A[Refuse; existing active failure audit only]
    V -->|proved| F[Ordinary finalization]
    H -->|fresh entry| F
    H -->|canonical journal; all Backup history absent| U[Reconcile cleanup or terminal journal]
    U --> O[Owed observability cleanup under existing gates]
    O --> B[Ordinary enable and new watch boundary]
    B --> Q[Strict post-boundary Backup proof]
    Q -->|proved| L[Later old-hub handling and success]
    Q -->|unproved or no schedule| A
```

The [operator contract](../operations/usage.md#backup-continuity-and-historical-checkpoints)
records the Python absent-only legacy fallback, independent Collection selection,
read-only recovery boundary, and the shipped-positive acceptance required on both
supported lanes after the separately reviewed #367 cadence correction.
The diagram describes the #342 behavior merged with PR #369, not live certification.

The Restore-cleanup decisions are pure functions in `lib/migration_cleanup.py`; `Finalization`
owns the strict reads, the guarded DELETE and the journal writes. The order is:

```mermaid
flowchart TD
    A[FINALIZATION] --> B[Load and validate the journal]
    B --> LC{Live destination minor<br/>equals restore.acm_minor?}
    LC -->|no, or the MultiClusterHub read failed| Z[Refuse before any cleanup:<br/>controller_lane_changed, or the read failure]
    LC -->|yes| C{cleanup step}
    C -->|not_started| D[Live teardown revalidation<br/>restore.teardown_revalidated_at]
    D --> E[Durable cleanup intent<br/>new operation ID]
    E --> F
    C -->|intent_persisted / delete_accepted| F[Strict GET, then DELETE guarded by<br/>UID + resourceVersion, bounded retries]
    F --> G[Bounded absence poll,<br/>final strict 404 → completed]
    C -->|recovery_required| R{repair requested?}
    R -->|no| X[Refuse: cleanup_recovery_required]
    R -->|yes| S[Audited repair after a fresh<br/>absent read → repaired]
    F -->|absent without completion<br/>or replacement UID| Y[recovery_required, block]
    G -->|replacement during poll| Y
    C -->|completed / repaired| H
    G --> H
    S --> H
    H{old hub action secondary<br/>with observability?} -->|yes| I[Old-hub evidence gate,<br/>then MCO teardown]
    H -->|no| J
    I --> J[Generic cleanup of other switchover<br/>Restores, fresh locator-absence gate]
    J --> K[Enable BackupSchedule,<br/>strict Backup baseline and bounded polls,<br/>verify clean completion and MCH]
    K --> L{old hub action}
    L -->|secondary| M[Old-hub evidence gate,<br/>then passive sync Restore]
    L -->|decommission| W[Read-only wait for the ManagedClusters<br/>to show Available Unknown, decides nothing]
    W --> V[Old-hub evidence gate]
    V --> T[Decommission: detached check,<br/>then teardown]
    L -->|none| N[Leave old hub unchanged]
```

The journaled controller lane is proven before the step decision, so for every step, a terminal
journal and an operator repair included (#422). A refused lane check comes before
`cleanup_recovery_required`.

The old-hub evidence gate requires `post_activation.completed_at`, a `completed` or `repaired`
cleanup, the activation name check or a waiver covering it, and a fresh strict read proving the
journaled locator empty. A dry-run previews each step and is not gated: it reads no
MultiClusterHub and makes no lane check. On the `decommission` branch the read-only wait for
ManagedCluster detachment runs first, so the evidence gate still comes immediately before the
decommission, whose own detached check decides.

The old-hub dispositions are not equivalent in blast radius. `secondary` sets up passive sync
for failback. `none` leaves the hub untouched. `decommission` is **destructive**: finalization
calls `_decommission_old_hub` (inside `_handle_old_hub`), which runs the full
`Decommission.decommission(interactive=False)` teardown and
removes ACM components — Observability resources, non-local `ManagedCluster` resources, and the
`MultiClusterHub` — from the old primary. It is a real teardown performed inside the switchover
run without a further prompt, not a preparation step.

Both integrated `Decommission` construction sites (`_disable_observability_on_old_hub` for
`old_hub_action=secondary`, `_decommission_old_hub` for `old_hub_action=decommission`) pass the
switchover's secondary client and `--acknowledge-observability-not-migrated` flag through, so the
destination-observability gate described under [Decommission](#decommission) runs on both paths before
their MultiClusterObservability delete. `_decommission_old_hub` is dry-run-skipped as a whole
(`@dry_run_skip`), so an integrated `--old-hub-action decommission --dry-run` never reaches the gate or the
phase machine; only the `secondary` path's preview evaluates the gate.

### Who owns the decommission phase lifecycle

Decommission has two callers, and only one of them is standalone.

The Collection's shared `decommission` role is included from **two** places: the
standalone entry point `playbooks/decommission.yml`, and integrated finalization via
`roles/finalization/tasks/handle_old_hub.yml` when `old_hub_action == 'decommission'`.
The integrated caller is already inside an established two-hub `finalization`
checkpoint.

The **standalone playbook owns the `decommission` checkpoint lifecycle**; the shared
role owns none of it. Putting the lifecycle in the role would either apply one-hub
standalone semantics during a two-hub switchover, or require the role to infer which
caller it has — and inferring the workflow is exactly what is forbidden. This follows
the general rule above that phase eligibility and durable transition verification
belong to the orchestration layer, not to a resource-specific handler.

The role keeps what it genuinely owns: the teardown implementation, execute/validate
mode gating, the checkpoint-availability refusal, and result publication. Its
availability gate is deliberately config-only — that the standalone `enter` ran before
the first delete is guaranteed by the playbook's task order and pinned by contract
tests, not re-derived by the role from checkpoint shape.

Standalone mode is carried by one explicit boolean argument on the `checkpoint_phase`
action, `standalone_decommission_identity`, mutually exclusive with the two-hub
`identity_barrier`. Because a standalone run has no secondary hub, it builds a
**primary-only** operation identity from a fresh live `kube-system` Namespace UID read
and passes it explicitly on every transition. The canonical established-identity reader
admits only two-hub and secondary-only shapes; supplying the identity explicitly means
that reader is never consulted and needs no relaxation, which is what keeps an
established two-hub checkpoint from being silently downgraded.

BackupSchedule collision repair (#341) deletes and re-creates the schedule only when a fresh strict read reports
`status.phase == "BackupCollision"`; a healthy schedule is left alone. The DELETE is preconditioned on the classified
UID (`delete_custom_resource_preconditioned`), so a replacement is never deleted. The decision is
`modules/backup_schedule.classify_backup_schedule_collision`, mirrored by the collection's
`module_utils/backup_schedule.py` and held equal by `tests/test_backup_schedule_collision_parity.py`. After delete, it
polls for schedule absence with a 30-second timeout and 2-second interval before recreating the schedule (with its
labels and annotations), preserving UID change safety checks without relying on a fixed sleep. The re-create and the
restoration are one create-only write (`_create_backup_schedule_proven`, one guarded POST through
`KubeClient.create_custom_resource_guarded` whose 409 is a conflict) that refuses any schedule at the name and
succeeds only on a fresh strict read-back with a new UID, no `deletionTimestamp`, no `BackupCollision` and the saved
spec. Every failure after the delete restores the saved body that way behind a fresh journaled-locator proof and
reports the spec unless the restoration is proven.
See [usage](../operations/usage.md#backupschedule-collision-repair).

Important finalization-related flags:

- `--old-hub-action`
- `--disable-observability-on-secondary` (deprecated compatibility flag)

### Decommission

`modules/decommission.py` performs the separate old-hub teardown flow with explicit confirmation and
verification. Its MultiClusterObservability substep (`Decommission.teardown_observability`, delegated to
by `Finalization._disable_observability_on_old_hub` and `Finalization._decommission_old_hub`) runs the one
shared phase machine, `_teardown_resource`, for any UID-preconditioned resource family. ManagedCluster
teardown (`Decommission.teardown_managed_clusters`) uses the same machine with **no drain scope**
(`drain_namespace=None`): durable phases are `delete_started` → `cr_absent` → `completed` only, with zero
namespace/Pod drain I/O. Collection parity lives in `roles/decommission/tasks/delete_managed_clusters.yml`
plus `teardown_one_managed_cluster.yml` via `acm_k8s_read_outcome` and `acm_uid_guarded_delete`.

Drain-scoped families (MCO and MultiClusterHub) use the full phase table:

- **Phase table** (durable, per resource, keyed `apiVersion/kind/namespace/name`):
  `delete_started` → `cr_absent` → `drain_pending` → `drained` → `completed`, with `recovery_required` on
  an ambiguous drain-namespace read and, for MultiClusterHub, on a recorded operator identity that no
  longer holds. A no-record clean-skip and a `completed`-record reproof are read-only
  and never enter the phase table.
- **UID-preconditioned delete.** The DELETE carries the expected UID read moments earlier (or the resumed
  record's `expected_uid`); the primitive is `KubeClient.delete_custom_resource_preconditioned`. A live UID
  mismatch or a post-delete replacement is fatal and leaves the object intact.
- **`changed` semantics.** `SubstepExecution.changed` is true only when *this invocation's own* DELETE was
  accepted; it is never derived from the phase record or the final outcome. Absence polling, drain, the final
  proof, and a resumed or `completed`-record reproof all report `changed=False`, even when they write a phase
  transition — a resumed record whose delete already landed in an earlier invocation therefore contributes
  `changed=False` even when this invocation writes `completed`. Once the DELETE is accepted, `changed` stays
  true for the rest of the invocation: a failure afterward (drain timeout, unreadable final proof) still
  returns `FAILED` with `changed=True`, because a real mutation happened even though the substep did not
  complete. The collection mirrors this from the guarded-delete module's own `changed` result
  (`_acm_mco_changed` in `delete_observability.yml`), not from the checkpoint phase written.
- **Fail-closed completion proof.** The final verification pass re-reads the resource and the drain
  namespace fresh — never reusing a pre-delete read — and records `resource_versions`/`absence_proofs`
  evidence only from that pass. An unreadable pre-delete inventory, an unreadable final proof, or pods still
  present in the drain namespace fails the substep; nothing is a passive warning on this path.
- **Completed-record resume re-proves live.** A `completed` record does not short-circuit a later run: it
  re-reads the resource and drain namespace and fails if the resource is present again or the state is
  unverifiable, without rewriting the immutable evidence already recorded.
- **Destination-observability gate.** For the MultiClusterObservability family only, on an integrated
  switchover (a destination client configured) and only when this invocation's own fresh read found the
  target present — i.e. only when a delete is pending — `Decommission.destination_observability_gate()` runs
  before the durable `delete_started` write and before the DELETE. It re-reads both hubs live, never persists
  its result, and blocks with one of `source_observability_unverifiable`, `source_observability_ambiguous`,
  `destination_observability_unverifiable`, `destination_observability_absent`, or
  `acknowledgement_not_applicable`. `--acknowledge-observability-not-migrated` converts only a destination
  proven to have no observability at all (`destination_observability_absent`); it never overrides an
  unverifiable or partially present destination, and is valid only with `--old-hub-action decommission`. A
  nonterminal record whose target has already disappeared, and a `completed`-record reproof, continue their
  remaining obligations without ever calling the gate.

The Ansible Collection mirrors this machine independently through `acm_uid_guarded_delete` (guarded delete)
and the `decommission` role's `delete_observability.yml` / `destination_observability_gate.yml` task files —
see the [behavior map](../ansible-collection/behavior-map.md) and [parity matrix](../ansible-collection/parity-matrix.md).

#### MultiClusterHub teardown

`Decommission.teardown_multiclusterhub` runs on that same `_teardown_resource` machine, which now
serves MultiClusterObservability, ManagedCluster and MultiClusterHub alike. What is specific to this
family is identity, not orchestration:

- **Target resolution.** With no durable record, the teardown lists `multiclusterhubs` strictly in
  `open-cluster-management`: zero is a clean skip, exactly one is read by name and torn down, more than
  one is refused — no name is ever hard-coded or guessed. With a record, the recorded name and
  `expected_uid` bind the target for good; another live MultiClusterHub is left intact, not adopted.
- **Read-side identity boundary.** `modules/decommission_identity.py` owns two read-only decisions.
  `capture_operator_identity` walks the strict CSV inventory in `open-cluster-management` to the single
  MultiClusterHub-CRD-owning `Succeeded` ClusterServiceVersion, re-reads it by name, resolves its one
  install Deployment and reads that Deployment — yielding either an `operator_deployment` identity or a
  sanitized `operator_identity_unavailable` reason. `classify_pods` decides, per Pod, whether the owner
  chain (sole controller `apps/v1` ReplicaSet, strict UID-matched GET, sole controller `apps/v1`
  Deployment) reaches the recorded Deployment; any missing or ambiguous link leaves the Pod
  drain-blocking, an unavailable identity excludes nothing, and a recorded Deployment that is absent or
  replaced is reported as an inconsistent identity. `modules/decommission_identity.py` performs no
  persistence, no DELETE and no waiting: the phase machine owns all three.
- **Immutable identity on every write.** The identity is captured once — after the live UID is proved
  and before the first durable write — and then carried verbatim on every phase transition of that
  record. A resume reuses what is recorded and never recaptures.
- **Delete after the durable write.** The record carrying target name, UID and identity is written
  first; only then does `delete_custom_resource_preconditioned` issue the UID-preconditioned DELETE.
- **Bounded owner-chain drain.** The CR-absence wait and the Pod drain each use
  `DECOMMISSION_POD_TIMEOUT` (1200s) at `DECOMMISSION_POD_INTERVAL` (30s). Each drain pass re-reads the
  recorded Deployment; an unreadable namespace or Pod read, an inconsistent identity, or Pods still
  blocking at the budget fails the substep, with `recovery_required` written for the ambiguous and
  inconsistent cases.
- **Final live proof and completed reproof.** Completion evidence — `observed_at`, `resource_versions`,
  `absence_proofs` — is written only from the final pass, in the proof mode `lib/teardown_record.py`
  permits for the observed drain namespace and identity outcome. A `completed` record is re-proved live
  on the next run and never rewritten. `ACM_OPERATOR_POD_PREFIX` survives only as a parity-pinned
  constant with no remaining production reference; it authorizes nothing.

The Collection mirrors the same identity and ownership decisions in the `acm_pod_owner_classify`
module (over `plugins/module_utils/pod_owner_classify.py`; both operations always report
`changed: false` and read only in check mode), which additionally owns its own Namespace read and
Pod list inside the `classify` operation, unlike the Python helper. It also mirrors the
orchestration in `roles/decommission/tasks/delete_multiclusterhub.yml`, which drives the same
phase vocabulary over checkpoint-backed durable state and `acm_uid_guarded_delete`.
The strict-read helpers behind both module sides now live in `plugins/module_utils/k8s_read.py`, with
`acm_k8s_read_outcome` reduced to a thin module wrapper over them. Neither form factor imports the
other; the shared identity vectors in `tests/test_mch_identity_parity.py` hold the behavior equal.

## Switchover Interaction Model

```mermaid
sequenceDiagram
    participant CLI as acm_switchover.py
    participant State as StateManager
    participant P as Primary KubeClient
    participant S as Secondary KubeClient
    participant Mods as Phase Modules
    participant Argo as lib.argocd / gitops_detector

    CLI->>State: load or initialize state
    opt --dry-run
        CLI->>State: capture full state snapshot
    end
    CLI->>P: create client for primary context
    CLI->>S: create client for secondary context
    CLI->>P: _collect_hub_identities: read kube-system Namespace UID
    CLI->>S: _collect_hub_identities: read kube-system Namespace UID
    CLI->>CLI: validate_distinct_hub_identities
    CLI->>State: ensure_hub_identities
    CLI->>Mods: run preflight coordinator
    Mods->>Argo: detect Argo CD CRDs for RBAC scoping
    Mods->>P: strict ManagedCluster inventory for backup coverage and spoke selection
    opt inventory succeeded and RBAC checks enabled
        Mods->>Mods: load validated kubeconfig and check operator permissions on selected spokes
    end
    opt GitOps checks enabled
        CLI->>Argo: verify Application API, then report ACM impact
    end
    CLI->>Mods: run primary preparation
    Mods->>Argo: optionally pause ACM-touching Applications
    CLI->>Mods: run activation
    Mods->>S: strict Backup inventory and Restore reads
    Mods->>State: journal frozen Backups (forced-durable)
    Mods->>S: UID/resourceVersion-guarded patch of the passive restore, or one POST create
    Mods->>State: journal mutation, then completion evidence
    CLI->>Mods: run post-activation verification
    Mods->>S: strict ManagedCluster target selection
    Mods->>Mods: classify selected contexts using credential snapshots
    opt wrong-hub remediation needed
        Mods->>S: strict full inventory; compare selected names, UIDs and normalized URLs
        Mods->>Mods: refuse on drift, otherwise dispatch remediation and recheck
    end
    Mods->>State: journal name check or waiver, then post_activation.completed_at
    CLI->>Mods: run finalization
    Mods->>S: fresh teardown revalidation
    Mods->>State: persist teardown evidence and cleanup intent
    Mods->>S: strict GET, then UID + resourceVersion guarded DELETE
    Mods->>State: persist delete_accepted
    Mods->>S: bounded absence poll and final strict absence read
    Mods->>State: persist completed, or recovery_required and stop
    opt old_hub_action secondary, primary present, observability detected and checks enabled
        Mods->>S: old-hub evidence gate (fresh journaled-locator read)
        Mods->>S: destination-observability gate (fresh source+destination reads)
        Mods->>P: UID-preconditioned MultiClusterObservability delete
        Mods->>P: absence poll, pod drain, final completion proof
    end
    Mods->>State: persist completion and config
    opt --dry-run
        CLI->>State: restore pre-run state snapshot
    end
```

For a normal two-hub flow, `_bind_runtime_hub_identities` keeps the identity
order explicit: `_collect_hub_identities`, then
`validate_distinct_hub_identities`, then `StateManager.ensure_hub_identities`.
The cross-role comparison uses fresh live `kube-system` Namespace UIDs and is
additive to stored-versus-current identity binding on resume. Restore-only
collects only the secondary identity. Decommission does not enter this binder.

## GitOps and Argo CD Architecture

GitOps support is intentionally layered:

- **Detection layer**: resource labels/annotations are scanned for GitOps markers so operators know where drift is likely.
- **Argo CD discovery layer**: the tool can inspect Argo CD installations and Applications that touch ACM resources.
- **Pause/resume layer**: when requested, the tool records exactly which Applications it paused and can later resume only those Applications.

Key design properties:

- Marker detection can be disabled with `--skip-gitops-check`
- Read-only Argo CD discovery runs automatically during preflight when GitOps checks are enabled.
  Cluster-wide discovery requires fresh proof that the Application API is unserved or a complete
  inventory with usable Application names and namespaces.
- `--argocd-manage` is mutating, so `--validate-only` downgrades it to read-only rather than
  rejecting it: the CLI accepts the combination and warns that management has no effect
  (`acm_switchover.py:379`), then preflight computes effective management as off
  (`acm_switchover.py:628`) and the run continues
- Resume is idempotent for already-resumed Applications when the same run owns the pause marker
- Git remains the source of truth; the tool only coordinates around temporary drift risk

## State Model

State is stored in JSON and keyed by switchover context pair unless an explicit `--state-file` is provided.

Important state categories:

- `current_phase`
- `completed_steps`
- the recorded ManagedCluster expectation (`names`, `count`, and `managed_cluster_expectation_mode`:
  `derived_from_preflight`, `restore_only`, `explicit_minimum`, or `explicit_empty_allowed`). The
  persisted value `explicit_empty_allowed` records an explicit `--min-managed-clusters 0`; despite
  its name it permits an empty destination only when no name is expected, because recorded names
  stay enforced. It is a persisted state value and is not renamed
- `hub_identities` — per-role `{context, cluster_uid}` recorded from each hub's `kube-system` namespace UID; resume re-reads live UIDs and fails closed before mutation if a recorded UID no longer matches the cluster behind the same context name, if hub identities are missing for an in-progress switchover, or if the live UID is unreadable. Operators must use `--reset-state` (different cluster on purpose) or `--force` (legacy state, after manual verification) to recover.
- durable MultiClusterObservability teardown records, read and written through the `RunRecord` facade — one
  per resource key, carrying `{expected_uid, phase}` plus `{observed_at, resource_versions, absence_proofs}`
  once `phase == completed`; forced-durable before the guarded DELETE and at every phase transition, and the
  only source of truth for "already deleted" versus "never attempted" on resume. **`--reset-state` destroys
  these records along with the rest of the state file** — see [Operator usage](../operations/usage.md) for
  the full warning.
- detected run facts such as ACM version and observability presence, read and written through
  the `RunRecord` facade (`lib/run_record.py`) rather than as raw persisted keys
- saved resources needed for version-specific restore/unpause behavior
- Argo CD pause metadata such as `argocd_run_id` and `argocd_paused_apps`
- error history
- the R4-04 migration journal (`config.migration_backups`) and the Argo CD re-pause marker, both
  through `RunRecord`. Only `--reset-state` removes the journal; the implicit `--force` resets refuse
- optional schema-versioned report artifacts written through `--report-dir`

Operational guarantees:

- atomic writes reduce corruption risk
- locking protects against concurrent modification
- signal and exit handlers flush dirty state
- completed-state reruns remain safe, including validate-only behavior
- report artifact writes validate controller-side paths before creating JSON files, reject destinations whose resolved parent escapes the configured workspace roots via symlinks, refuse a destination that resolves to the Python state file or the collection checkpoint (same realpath or same inode; #530, #683), and route optional collection summaries through the shared `path_type: artifact` writer in `lib/report_artifacts.py` / `acm_report_artifact`
- Thanos compactor scale-down uses bounded polling against the remaining timeout budget; post-activation re-raises programming errors instead of downgrading them to retryable failures; `KubeClient` does not fall back to the global kubeconfig when its explicit kubeconfig/context cannot be loaded

## Validation and Safety Model

The architecture treats validation as a first-class subsystem rather than a convenience layer.

- CLI validation rejects bad mode combinations up front
- preflight validation blocks unsafe execution
- module-level checks validate assumptions again before critical mutations
- decommission remains isolated from normal switchover
- old-hub outcomes stay explicit through `--old-hub-action`

## Shell Script Companion Architecture

The shell scripts are not alternate implementations of the full Python workflow. They are companion tools.

- `discover-hub.sh`: hub discovery and smart preflight launcher
- `preflight-check.sh` / `postflight-check.sh`: standalone operational checks
- `setup-rbac.sh`: RBAC deployment and kubeconfig generation wrapper
- `generate-sa-kubeconfig.sh` / `generate-merged-kubeconfig.sh`: credential packaging helpers
- `lib-common.sh`: shared helpers, including Argo CD risk **detection and advisory reporting** — it counts ACM-touching Applications and points the operator at `--argocd-manage`; it never pauses or resumes anything

This split keeps the Python CLI focused on orchestration while leaving smaller operator tasks available as composable shell utilities. Every mutation of Argo CD Applications lives in the Python control plane.

## Setup Architecture

Setup mode is intentionally separate from the switchover phase machine.

- `--setup` calls the shell-based RBAC bootstrap workflow
- `--admin-kubeconfig` is required for privileged deployment
- `--role` controls whether operator, validator, or both RBAC sets are installed
- `--include-decommission` extends setup for teardown-capable operator workflows
- kubeconfig generation remains optional and script-driven

## Testing Architecture

The repository uses layered coverage:

- unit tests for modules and library helpers
- integration-style tests for scripts and RBAC behavior
- E2E-oriented pytest coverage under `tests/e2e/`

Important test themes include:

- state persistence and resume behavior
- activation and finalization edge cases
- Argo CD pause/resume and GitOps reporting
- CLI validation rules
- script integration

## Release Validation and Lab-Controller Boundary

Release validation lives under `tests/release/`. The live lab controller is a separate
authority with its own safety invariants. This document does not restate either — it points at
the owners, because copied invariants and copied status both go stale silently.

- Policy and durable invariants:
  [Release-Validation and Lab-Controller Authority Boundary](../../AGENTS.md#release-validation-and-lab-controller-authority-boundary)
- Framework contract: [Release validation framework](release-validation-framework.md)
- Controller design: [Lab role controller spec](lab-role-controller-spec.md)
- Non-live orchestration guidance: [Lab role controller agent instructions](lab-role-controller-agent-instructions.md)

Current phase status is owned by the GitHub issue tracker, not by this document.

## Known Constraints

- Normal switchover assumes the old primary hub is reachable
- The runbook remains the authoritative manual/operational fallback
- GitOps support is advisory plus targeted Argo CD coordination, not full drift reconciliation
- Integrated `--dry-run` does not evaluate the destination-observability gate on the
  `--old-hub-action decommission` path: `_decommission_old_hub` is dry-run-skipped as a whole, so that
  preview never reaches the gate or the MultiClusterObservability phase machine. Only the
  `--old-hub-action secondary` preview evaluates the gate. Follow-up tracked for a future slice.
- No dry-run or check-mode path exercises `--acknowledge-observability-not-migrated` converting a proven-absent
  destination into a proceed: the integrated decommission preview is skipped entirely (previous bullet), and
  the `--old-hub-action secondary` / collection secondary-action dry run has no acknowledgement override to
  exercise.

## Ansible Collection

The Ansible Collection (`tomazb.acm_switchover`) lives at `ansible_collections/tomazb/acm_switchover/` and is a production-ready second form factor of the same switchover automation, targeting both `ansible-core` CLI and Ansible Automation Platform (AAP).

The collection uses a fundamentally different architecture from the Python CLI:

- **Roles** replace Python phase modules: `preflight`, `primary_prep`, `activation`, `post_activation`, `finalization`, `decommission`, `argocd_manage`, `discovery`, `rbac_bootstrap`
- **Thin custom plugins** (`modules/`, `action/`, `module_utils/`) handle operations that need retry semantics, structured polling, or checkpoint persistence beyond what stock `kubernetes.core` modules provide
- **Playbooks** (`switchover.yml`, `restore_only.yml`, `preflight.yml`, `decommission.yml`, `rbac_bootstrap.yml`, `discovery.yml`, `argocd_resume.yml`) are the operator entrypoints. `playbooks/` holds one further file, `argocd_manage_test.yml`, which is deliberately not listed here: it is an integration-test playbook that drives the `argocd_manage` role through a pause/resume cycle, against mock applications in a preview mode (execute refuses the mock list, #517), not an operator entrypoint. It is still syntax-checked, because verification surface 6 globs `playbooks/*.yml` — see [Testing guide](testing.md#the-nine-verification-surfaces)
- **Grouped variables** (`acm_switchover_hubs`, `acm_switchover_operation`, `acm_switchover_features`) replace CLI flags as the primary operator interface
- **Checkpoint backend** replaces `StateManager`. It is required in execute mode for the activation, post-activation and finalization migration-evidence transaction, whose journal lives only in checkpoint `operational_data` and is written through explicit `checkpoint_phase` `status: update` transitions; the `acm_migration_evidence` module mirrors the Python decisions without performing I/O
- **Report artifacts** carry schema version `1.0` on the preflight, switchover, and restore-only paths. The decommission result does not: its role publishes no `schema_version` field, and `acm_report_artifact` writes the report it is given unchanged. Python and collection reports preserve aligned status/report contracts without requiring identical top-level fields for every report type
- **Decommission observability** defaults to namespace autodetection in the collection, with explicit `true`/`false` overrides for known environments
- **Klusterlet helpers** use bounded direct Kubernetes requests and worker futures. Defaults are 10 workers, 30-second per-request timeouts, and 180-second worker future timeout windows for each probe/remediation batch; worker future timeouts are reported as failed cluster results.
- **Constants isolation**: `plugins/module_utils/constants.py` is the collection's constants file — it cannot import from `lib/constants.py`

The collection architecture is tracked through the [Ansible collection behavior map](../ansible-collection/behavior-map.md), [parity matrix](../ansible-collection/parity-matrix.md), and collection-owned architecture docs. Both the Python CLI and the Ansible Collection are production implementations in the current coexistence period.
