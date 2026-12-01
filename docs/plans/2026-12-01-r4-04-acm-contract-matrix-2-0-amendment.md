# R4-04 controller-contract matrix: ACM support set for 2.0

- **Governing issue:** [#422](https://github.com/tomazb/rh-acm-switchover/issues/422). Release
  tracker: [#419](https://github.com/tomazb/rh-acm-switchover/issues/419).
- **Amends:**
  [`2026-08-27-r4-04-current-base-design-amendment.md`](2026-08-27-r4-04-current-base-design-amendment.md)
  ("August amendment") §4 (journal `acm_minor` enum) and §5 (immutable upstream contract matrix),
  and acceptance criteria 20 and 30;
  [`2026-09-30-r4-04-controller-child-evidence-amendment.md`](2026-09-30-r4-04-controller-child-evidence-amendment.md)
  ("child-evidence amendment") header pin list and §5.3; and
  [`2026-09-30-r4-04-pr-c-decisions-amendment.md`](2026-09-30-r4-04-pr-c-decisions-amendment.md)
  ("PR C decisions amendment") header pin list, §1.1 producer citations and criterion 42.
- **Base:** `origin/ansible` `6750b1373d8fb52e699c660953210d975d027263`. Line references in this
  repository cite that commit.
- **Change type:** design only. This amendment changes no runtime code, tests, RBAC, protected file,
  parity status or shipped documentation. It decides the matrix, journal, 2.11 and documentation
  rules that the follow-up implementation PR enacts in both form factors.
- **Status:** draft for owner review. It does not authorize implementation until approved.

Where this amendment and the three amended documents differ, this amendment wins. Every statement it
does not supersede stands as written. The amended documents are not rewritten; §9 lists what is
superseded.

Evidence labels: **[V]** verified against a cited commit, file and line, or a cited URL with its
retrieval date; **[I]** inferred. `U<lane>/<file>:<lines>` keeps the meaning of the amended documents:
a static source reference into `stolostron/cluster-backup-operator`, never an execution.

## 1. Operator decisions (2026-12-01)

Recorded on #419 and #422:

1. ACM switchover 2.0 accepts **ACM 2.14, 2.15, 2.16, 2.17 and 5.0**.
2. **ACM 2.11, 2.12 and 2.13 are dropped.**
3. **Both hubs run the same ACM version.** This is the existing preflight rule; it is unchanged.

## 2. Evidence

### 2.1 Method

For every accepted minor, the cluster-backup-operator commit that ships was traced through Red Hat's
public container catalog (Pyxis), without credentials, in three links: the ACM operator bundle's
`related_images` entry for `registry.redhat.io/rhacm2/cluster-backup-rhel9-operator@sha256:<manifest list>`;
the per-architecture image records of that manifest list; and the image's source-commit label
(`vcs-ref` on Konflux builds, `io.openshift.build.commit.id` on ART builds). Every resolved commit was
then confirmed to exist upstream on the minor's `release-x.y` branch. Queries, all retrieved
2026-12-01:

- `https://catalog.redhat.com/api/containers/v1/operators/bundles?filter=package==advanced-cluster-management;version=in=(…)`
  with the exact versions 2.14.0–2.14.15, 2.15.0–2.15.15, 2.16.0–2.16.15, 2.17.0–2.17.5, 5.0.0–5.0.3
  and 5.1.0;
- `https://catalog.redhat.com/api/containers/v1/repositories/registry/registry.access.redhat.com/repository/rhacm2/cluster-backup-rhel9-operator/images`
  (304 images).

The contract comparison is static: the full non-test Go diff from each lane's previous pin to the
shipped commit, every hunk read, cross-checked by hashing every top-level Go declaration of the
controller and API files at the pin and at every shipped z-stream commit of the lane.

### 2.2 Results

| ACM | Latest shipped z-stream (Pyxis, 2026-12-01) | cluster-backup manifest list | Shipped controller commit | Contract verdict |
|---|---|---|---|---|
| 2.14 | 2.14.7 (2.14.6 ships the same commit) | `sha256:c3c6ce623e99b35869440d302fb6c3d5ec457bfeea5f1e76b63f7be3bc72a9a0` | `f424f4229a1ad8d53de07ca699d09cc6c1f339cc` | `legacy_2_12_2_16`, unchanged [V] |
| 2.15 | 2.15.9 | `sha256:a5a377bb0544ceb256844faf8bfbdb60dcd3681745732ccba41ee521896b025a` | `7359da0b03282cd16da6a0ffb5a9d583a08e9e65` | `legacy_2_12_2_16`, unchanged [V] |
| 2.16 | 2.16.7 | `sha256:d7b80f816adb93209749b6abb63e3eb7059ff57aaae0b6dcf5882a8650b22fa1` | `7605595e002b86d0fa50afe3390b302269205254` | `legacy_2_12_2_16`, unchanged [V] |
| 2.17 | 2.17.4 | `sha256:5fc612a0bd20c3c22b68e83ddad28af112dc645680005d1ff5bb29dd6d4de528` | `0538731187d36fd7d033515600a9674039a0c559` | `active_2_17`, unchanged [V] |
| 5.0 | 5.0.1 (5.0.0 ships the same commit) | `sha256:0a746c0d5f7bb2b02664214e3bf0a899bb60ec9cc2d0901cd995cf7d8a4e5d1e` | `a92dcaa6803cf9a05f97390b371145c7dc19b1ab` | `active_2_17`, unchanged [V] |

- **2.17 and 5.0.** Every contract-relevant function, constant and type of the previous 2.17 pin
  `c8578f94df09deab561e1aa5a7e9fc9b57f7d113` is byte-identical at `0538731` and at `a92dcaa6`: Backup
  selection, the restored resource-type sets, child Velero Restore naming and ownerReferences, status
  publication and the current-name filter, phase aggregation and sync-option normalization [V]. The
  previous pin never shipped in a 2.17.z image; every shipped 2.17.z commit (`4a75e58d`, `b8d39039`,
  `464fc2a4`, `0538731`) is identical to it on those declarations [V]. Recorded on #422 in the
  source-review comment of 2026-12-01 11:32 UTC.
- **2.14, 2.15, 2.16.** Each previous pin is an ancestor of the shipped commit on `release-2.1x`.
  The pin-to-shipped history is the upstream hardening set also seen on 2.17: protected
  `namespaceMapping` targets refused, CRD/RBAC/admission objects excluded from every Velero Restore,
  `spec.hooks` no longer propagated, `CleanupAll` confirmation annotation, a Go dependency bump, a
  builder change; plus, on 2.15.9, the Hive immediate-import annotation and, on 2.16.7, the
  controller-runtime v0.23 event API [V]. Every contract-relevant declaration is byte-identical between
  pin and shipped commit, except three whose hunks do not touch the model [V]:
  - `processRetrieveRestoreDetails` on 2.14 and 2.15: the single line that calls
    `setOptionalProperties` now returns early when that call errors, which happens only for a
    protected `spec.namespaceMapping` target. The tool never sets `namespaceMapping`.
  - `setOptionalProperties`: Velero Restore filter content, which the model does not bind.
  - `initVeleroRestores` on 2.16.7: only the creation-event call changes; status publication is
    unchanged. ownerReferences come from `controller-runtime` `SetControllerReference`, whose body is
    identical at v0.22.4 and v0.23.3 (`pkg/controller/controllerutil/controllerutil.go`, fetched
    2026-12-01).
- The three shipped legacy commits are byte-identical **to each other** on every contract declaration
  except those hunks, so one model still describes all three lanes [V].
- No 2.17-only behaviour (`getLatestVeleroRestores`, `CredentialsActive`, `ResourcesGenericActive`,
  `EnabledWithErrors`) appears at any shipped legacy commit [V].
- **Exception, 2.14.0 and 2.14.1.** These two images were created on 2025-07-31 and 2025-10-30, before
  upstream fix #1449 (`release-2.14` commit `61f359cd2119f0733f759fec610406b486491229`, 2025-11-05),
  and carry no commit label [V]. Before that fix, a one-shot `full_restore` gives its Credentials
  Velero Restore the activation-only label selector and an `-active` name; the tool's legacy model
  is the post-fix behaviour [V for the source; that those images run it is I]. The equivalent fix
  precedes every shipped 2.15.z and 2.16.z [V]. See owner question 2 (§11).
- **Not established** for any lane: that the shipped binaries carry no downstream patch beyond the
  labelled commit; and runtime behaviour, since nothing was executed.

The legacy-lane review is dated 2026-12-01 and was produced with the same method as the 5.0 review.
Its full report, raw catalog responses, diffs and declaration hashes must be attached to #422 before
this amendment is approved (owner question 1).

## 3. The amended contract matrix

This replaces the August amendment §5 table and its six-lane wording.

| ACM minor | Pinned cluster-backup-operator commit | Controller contract | Evidence |
|---|---|---|---|
| 2.14 | `f424f4229a1ad8d53de07ca699d09cc6c1f339cc` | `legacy_2_12_2_16` | §2.2, legacy-lane review |
| 2.15 | `7359da0b03282cd16da6a0ffb5a9d583a08e9e65` | `legacy_2_12_2_16` | §2.2, legacy-lane review |
| 2.16 | `7605595e002b86d0fa50afe3390b302269205254` | `legacy_2_12_2_16` | §2.2, legacy-lane review |
| 2.17 | `0538731187d36fd7d033515600a9674039a0c559` | `active_2_17` | §2.2, #422 comment 2026-12-01 |
| 5.0 | `a92dcaa6803cf9a05f97390b371145c7dc19b1ab` | `active_2_17` | §2.2, #422 comment 2026-12-01 |

Rules:

1. **Removed lanes.** 2.12 (`74b54988…`) and 2.13 (`7a7b240b…`) leave the matrix. A hub on 2.11, 2.12
   or 2.13 has no pinned contract and is refused with `unknown_acm_minor`, like any other minor outside
   the table.
2. **One pin per minor: the newest shipped z-stream reviewed.** A minor's pin is the controller commit
   of its newest shipped z-stream at review time. The other shipped z-stream commits of that minor were
   source-compared and are recorded in the review evidence, not in the code. Option (b) of the 5.0
   review, a per-z-stream evidence list in code, is not adopted: the runtime keys on the minor only and
   a list would add a table nobody reads.
3. **Assigning a minor to an existing contract needs source evidence.** 5.0 maps to `active_2_17`
   because its shipped controller is identical to the 2.17 pin on every contract declaration. This is
   the August §5 rule ("not silently assigned") met with evidence, not an exception to it. A future
   minor (5.1, …) still has no contract until an amendment assigns one.
4. **Contract identifiers are model names, not support claims.** `legacy_2_12_2_16` and `active_2_17`
   keep their names (§3.1).
5. **Pins are not journal evidence.** `PINNED_CONTROLLER_SHAS` is read only by the parity and
   evidence tests and the shared-vector generator; no journal field records it (`lib/migration_evidence.py:34-41`,
   `tests/test_migration_evidence.py:193-194`, `tests/test_migration_evidence_parity.py:74-82`,
   `tests/fixtures/r4_04_migration_evidence_vectors_gen.py:5710`) [V]. Re-pinning a lane changes no
   journal.
6. **Existing source citations keep their meaning.** `U<lane>` citations in the amended documents and
   in code comments refer to the August pins, which are ancestors of, and on the cited declarations
   identical to, the new pins [V]. The implementation PR rebases the shared-vector per-lane source
   ranges to the new pins (§7.2) but need not rewrite prose citations. The legacy review's line map
   translates each one. One citation is affected by the removal: PR C decisions amendment §1.2 rule 4
   cites only `U2.12–2.13/restore_controller.go:451-461`. Its 2.14–2.16 equivalent is
   `restore_controller.go:554-566` at the August pins and `571-583` (2.14.7, 2.15.9) or `573-585`
   (2.16.7) at the new pins, identical text [V].

### 3.1 Contract names: keep them

**Recommendation: do not rename `legacy_2_12_2_16`.**

- The name is journaled. `restore.controller_contract` must equal `_LEGACY` or `_ACTIVE`, and
  `_LEGACY = "legacy_2_12_2_16"` in both form factors (`lib/migration_journal.py:78-79,200,550`; the
  collection mirror at the same lines). The child-evidence tables are keyed by those names, and an
  import-time guard requires `set(ACM_MINOR_CONTRACTS.values()) == {_LEGACY, _ACTIVE}`
  (`lib/migration_child_evidence.py:51-55`; mirror `:52-56`) [V].
- Mapping 5.0 to `active_2_17` already treats the names as identifiers of a model first pinned at
  those snapshots. A rename for 2.14–2.16 alone would be inconsistent unless `active_2_17` were also
  renamed.
- A rename changes no behaviour, but it makes every journal frozen on 2.14–2.16 by an earlier build
  invalid (`malformed_restore`), and it touches both mirrors, the guard, the shared vectors and their
  parity tests.

If the owner prefers a rename anyway (for example `legacy_2_14_2_16`), the consequences are:
`_LEGACY` changes in both journal mirrors and both child-evidence mirrors; the generator and
`tests/fixtures/r4_04_migration_evidence_vectors.json` are regenerated; every journal written by an
earlier build with `controller_contract: legacy_2_12_2_16` is refused under the §4 rule, with the same
recovery; `schema_version` stays `2` for the reasons in §4.3.

## 4. Journal compatibility

### 4.1 Facts

- `restore.acm_minor` is validated against the keys of `ACM_MINOR_CONTRACTS`
  (`lib/migration_journal.py:199`), and `restore.controller_contract` must equal
  `ACM_MINOR_CONTRACTS[restore.acm_minor]` (`:550-553`); the collection mirror has the same lines [V].
  Removing a key from the table therefore removes it from the journal enum.
- Each phase that consumes the journal reads it strictly and refuses an invalid one before its own
  writes [V]:
  - Python activation reads it in `_load_or_freeze_migration_journal` and on reconciliation
    (`modules/activation.py:817-821`), after the live-minor read (`:343-344`; the live gate is
    `_live_acm_minor`, `:777-791`);
  - Python post-activation reads it first in `verify()` (`modules/post_activation.py:193-195`,
    refusal at `:374-377`);
  - Python finalization reads it first, in `_run_restore_cleanup_transaction`
    (`modules/finalization.py:167-170`, `:269`, refusal at `:301-306`);
  - the collection classifies it when it publishes checkpoint facts
    (`plugins/module_utils/checkpoint.py:337-338`, `:1009-1022`), and an explicit `fail` task refuses
    an outcome other than `absent` or `valid` in `roles/activation/tasks/discover_resources.yml`,
    `roles/post_activation/tasks/main.yml` (both on a skipped completed phase and on a run) and
    `roles/finalization/tasks/main.yml`, before the journaled Restore cleanup.
- One write can precede those refusals: the Argo CD re-pause that PR C decisions amendment §2.2 runs on
  a retry "with a journal present (valid or invalid)", for example the collection's "Re-pause Argo CD
  recorded by a failure rescue" task ahead of the finalization refusal
  (`roles/finalization/tasks/main.yml:46`) [V]. #418 leaves that recovery ungated by design. It
  re-applies a pause an earlier run made.
- The controller SHA is not journaled (§3 rule 5) [V].
- **No released build wrote a journal.** The newest release is 1.7.10, dated 2026-05-12
  (`lib/__init__.py`); the journal validator was first committed on 2026-09-30 (`b956601e`); the R4-04
  workflow is listed under `CHANGELOG.md` `[Unreleased]` [V]. Journals frozen on 2.12 or 2.13 can only
  come from development builds of `ansible` [I: no released artefact contains the validator; tags were
  not available in the review checkout].

### 4.2 Rule: fail closed, no migration code

1. **A journal that records `acm_minor` `"2.12"` or `"2.13"` is invalid under a 2.0 build.** It is
   refused before any ACM Restore, Velero Restore, Restore-cleanup, BackupSchedule or old-hub write,
   as August §2 already requires for any invalid journal. The only write that may precede the refusal
   is the PR C §2.2 Argo CD re-pause (§4.1). The refusal reaches the operator in one of two forms,
   depending on the entry point:
   - `unknown_acm_minor`, when the run first reads the live hub, which still runs the dropped minor
     (preflight, primary-preparation and activation entry gates of §6; activation's own live read);
   - `malformed_restore` ("restore.acm_minor is invalid") when the run first reads the journal: the
     invalid-journal refusal of each consumer, for example Python "The recorded migration journal is
     invalid and blocks post-activation", the collection's "The recorded migration journal is invalid
     and blocks finalization. Repair the checkpoint, or start a new migration with the full checkpoint
     reset (checkpoint.reset).", and `MigrationRewindRefused` for any collection rewind.

   Resume at post-activation or finalization meets no §6 gate, so there the journal refusal is the one
   that fires [V, §4.1].

   Either is acceptable. The implementation adds no code for this case: the enum derivation produces
   it. It adds tests that pin it (§7.2).
2. **A journal frozen on an accepted minor under a previous pin stays valid.** The pin is not
   journaled, and the re-pinned controllers are identical on every contract declaration (§2.2). A 2.17
   journal frozen while the table pinned `c8578f94` resumes under the `0538731` pin unchanged.
3. **The immutable-minor rule is unchanged.** A hub upgraded mid-transaction, including 2.17 → 5.0,
   which share `active_2_17`, is refused with `controller_lane_changed`
   (`modules/activation.py:801-805`; collection `migration_activation.py:303-306`) [V]. Sharing a
   contract does not relax the recorded minor.
4. **Downgrade is not supported.** A journal written by a 2.0 build with `acm_minor: "5.0"` is invalid
   to an earlier build, which refuses it the same way. No cross-version resume is promised in either
   direction.
5. **Operator recovery.**
   1. Preferred: complete or recover the in-flight migration with the build that froze the journal,
      whose table still holds 2.12 or 2.13, then upgrade both hubs to an accepted minor.
   2. Otherwise: review the destination hub's ACM Restore, its Velero Restores and the BackupSchedules
      on both hubs by hand, following the runbook's recovery steps, and discard the transaction with the
      explicit full reset: Python `--reset-state`, which replaces the state without reading it
      (`lib/utils.py:306-331`), or collection `acm_switchover_execution.checkpoint.reset: true`, which
      rebuilds the checkpoint without reading it (`plugins/module_utils/checkpoint.py`
      `check_migration_rewind` docstring) [V]. A `reset_from` rewind does not work: an invalid journal
      refuses every rewind (`checkpoint.py:901-916`) [V].
   3. Never edit `acm_minor` or `controller_contract` in a journal by hand. That would bind frozen
      evidence to a controller it was not frozen for.
6. `docs/operations/usage.md` (Migration Evidence) documents the refusal and this recovery.

### 4.3 Schema version: stays 2

`migration_backups.schema_version` stays `2` (`lib/migration_journal.py:530-531`):

- The change narrows the values of one existing field; it adds, removes or renames no field. The
  child-evidence amendment §5.3 kept `2` for a larger change on the same grounds.
- The narrowing alone refuses every affected record (rule 1). A version bump would also refuse every
  valid 2.14–2.17 journal of a development build, with no safety gain.
- No released build wrote a version-2 journal (§4.1).

## 5. ACM 2.11 code paths

### 5.1 Facts

- The 2.11 pause path deletes the primary hub's BackupSchedule instead of setting `spec.paused`:
  Python `modules/primary_prep.py:182-208`, decided by `acm_supports_backup_schedule_pause`
  (`modules/backup_schedule.py:40-50`); collection `plugins/modules/acm_backup_schedule.py:98-100`
  (`backup_schedule_pause_mode` returns `delete` for `(major, minor) <= (2, 11)`) and the delete block
  with its restore-on-failure rescue in `roles/primary_prep/tasks/pause_backups.yml` [V].
- The saved-schedule recreate path is separate and is **not** 2.11-only. Python
  `BackupScheduleManager._restore_saved_schedule` (`modules/backup_schedule.py:139-167`) and the
  collection's `saved_schedule` enable branch (`acm_backup_schedule.py:140-145`) also recreate a
  BackupSchedule on a new hub that has none, which is the common passive-sync case [V].
- The Bash scripts have no BackupSchedule mutation path. `scripts/` mentions 2.11 only in
  `scripts/README.md` example output and requirements (`:271-287`, `:1141`) [V].
- After #418 (§6), a hub on 2.11 is refused at preflight and before any primary-preparation write in
  both form factors, so the delete path cannot run in a switchover. The collection module
  `acm_backup_schedule` can still be invoked directly with any `acm_version` [V].

### 5.2 Rule: remove the delete path, keep a refusal

The implementation PR removes the 2.11 delete-to-pause path in both form factors together:

1. Python: `PrimaryPreparation` no longer deletes the BackupSchedule. A version without `spec.paused`
   support raises `SwitchoverError` before any BackupSchedule write. `BackupScheduleManager.ensure_enabled`
   drops its "handled via restore" branch the same way.
2. Collection: `backup_schedule_pause_mode` returns only `pause`; a version below 2.12 fails the module
   with a clear message and no plan. `pause_backups.yml` loses the delete block and its rescue. The
   module's documented `action: delete` and `mode: delete` values are removed.
3. The saved-schedule recreate path stays, in both form factors.
4. The refusal for a version below 2.12 is defense in depth, not a support gate. The contract table
   (§3) and the #418 gates remain the only acceptance decision.

**Parity consequence.** Both form factors change together and "primary prep" stays `dual-supported`,
so this is an ordinary parity-preserving change. It is not an intentional divergence and needs no
approval request under `AGENTS.md`. It still changes recorded parity text and a public module
interface:

- `docs/ansible-collection/behavior-map.md` "ACM Version Gates to Preserve" drops "ACM 2.11
  BackupSchedule delete semantics";
- the `acm_backup_schedule` module documentation and return values change, which is a breaking change
  for anyone calling the module directly, recorded in `CHANGELOG.md`;
- Bash needs documentation changes only.

The Python and Bash branches gated on ACM 2.14 (`is_acm_version_ge(…, "2.14.0")` in
`modules/activation.py` and `modules/finalization.py`, and `is_acm_214_or_higher` in
`scripts/lib-common.sh:262-289`) become always-true for accepted hubs. They stay; removing them is
not required by #422 and changes no behaviour.

## 6. Preflight: #418

[#418](https://github.com/tomazb/rh-acm-switchover/issues/418), PR #435 (under validation at
`eab6dce7` on 2026-12-01, not merged on this amendment's base), refuses a minor without a pinned
contract with `unknown_acm_minor`: at preflight on every hub it reads, at every primary-preparation
entry on both hubs, at every activation entry on the destination hub, and in collection
`restore_only.yml` on resume. It is driven by `ACM_MINOR_CONTRACTS`, so it needs **no logic change**
for this amendment [V, PR #435 description and diff at `eab6dce7`]. Two of its literals follow the
table and change with it:

- the Bash list `ACM_CONTRACT_MINORS="2.12 2.13 2.14 2.15 2.16 2.17"` in `scripts/constants.sh`, held
  equal to both tables by a parity test, becomes `"2.14 2.15 2.16 2.17 5.0"`;
- its tests use `5.0.1` as the example of an unpinned minor. After this amendment 5.0 is pinned, so
  those cases need another unpinned example (for example `2.13.x` or `5.1.0`), and `5.0.1` moves to the
  accepted cases.

If #435 merges after the implementation PR instead, the same two changes apply to #435.

## 7. Implementation-plan outline (follow-up PR)

One PR, both form factors, built from the approved amendment. It is parity-sensitive and
breaking-change work, so it runs the dual-supported gate set of `AGENTS.md`.

### 7.1 Source

| Change | Python | Collection | Bash |
|---|---|---|---|
| Matrix: drop 2.12/2.13, add 5.0 → `active_2_17`, re-pin all five lanes (§3) | `lib/migration_evidence.py` `PINNED_CONTROLLER_SHAS`, `ACM_MINOR_CONTRACTS`, comments | `plugins/module_utils/migration_evidence.py` | `scripts/constants.sh` `ACM_CONTRACT_MINORS` (after #435) |
| Journal enum (derived; docstrings only) | `lib/migration_journal.py` | `plugins/module_utils/migration_journal.py` | — |
| Child-evidence comments that list 2.12/2.13 citations | `lib/migration_child_evidence.py` | `plugins/module_utils/migration_child_evidence.py` | — |
| 2.11 delete path removal (§5.2) | `modules/primary_prep.py`, `modules/backup_schedule.py` | `plugins/modules/acm_backup_schedule.py`, `roles/primary_prep/tasks/pause_backups.yml` | — |

### 7.2 Tests

- **Shared vectors.** `tests/fixtures/r4_04_migration_evidence_vectors_gen.py`: `ALL`, `LEGACY`, `V17`
  and `LANES` lose 2.12/2.13 and gain 5.0 on the `active_2_17` side. The per-lane source-range tables
  (`TOKENS`, `LATEST`, `SORT`, `CORRELATED`, `TIMESTAMP`, `REF_TABLES` and any other table keyed by lane)
  are rebased to the new pins with the review's line map. 2.17.4 and 5.0 share line numbers for every
  cited declaration. Regenerate `tests/fixtures/r4_04_migration_evidence_vectors.json`.
- **Parity and evidence tests.** `tests/test_migration_evidence_parity.py` (lanes equal the table in
  both form factors), `tests/test_migration_evidence.py` (pin format, table shape), and #435's
  `tests/test_preflight_acm_minor_parity.py` (Bash list).
- **Journal fixtures and negative cases, both form factors.** A journal with `acm_minor` `"2.12"` or
  `"2.13"` is refused with `malformed_restore`; live 2.11.x, 2.12.x and 2.13.x hubs are refused with
  `unknown_acm_minor` before any write; a 5.0.x hub freezes `acm_minor: "5.0"` with
  `controller_contract: active_2_17`; a 2.17 → 5.0 mid-transaction change is refused with
  `controller_lane_changed`; `5.0.1` is accepted at preflight. Existing fixtures that freeze 2.12 or
  2.13 move to an accepted legacy minor.
- **2.11 removal.** `tests/properties/test_backup_schedule_properties.py`,
  `tests/test_primary_prep.py`, `tests/test_backup_schedule.py` and the collection's
  `tests/unit/plugins/modules/test_acm_backup_schedule.py` replace the `delete` expectations with the
  refusal; the saved-schedule recreate tests stay.
- Per-lane attribution (August criterion 30, child-evidence criterion 38, PR C criterion 42) covers the
  five accepted lanes.

### 7.3 Documentation

- `ansible_collections/tomazb/acm_switchover/docs/compatibility.md`: a new ACM / MCE / OCP section that
  uses the document's existing three tiers and adds no fourth one. Every accepted ACM minor is
  **Upstream-compatible, not repository-tested**, with an evidence column: "controller contract
  fixture-tested against pinned source (shared vectors, both form factors); not lab-validated (#424)".
  The section states the same-version rule and dates the pins. The implementation checks that
  `tests/unit/test_compatibility_contract.py` still holds.
- `README.md`: the supported set, and the primary-preparation bullet without "ACM 2.11 vs 2.12+"
  (`README.md:316`).
- `docs/operations/usage.md`: the supported set; "Scenario 4: Different ACM Versions (2.11 vs 2.12+)"
  (`:1009-1021`) removed or rewritten; "ACM 2.12–2.16" (`:654`) becomes "2.14–2.16"; the §4 journal
  refusal and recovery under Migration Evidence.
- `docs/reference/validation-rules.md` section 8 and `scripts/README.md`, whose accepted-minor example
  lists #435 wrote as literals; `scripts/README.md` 2.11 example output and requirements (`:271-287`,
  `:1141`).
- `ansible_collections/tomazb/acm_switchover/docs/coexistence.md:153` and
  `docs/ansible-collection/behavior-map.md:126`.
- Not in this PR: `docs/ACM_SWITCHOVER_RUNBOOK.md` and `.claude/skills/**`, which still describe the
  2.11 path, are protected and need their own explicit owner approval. `docs/ACM_SWITCHOVER_RUNBOOK_TLDR.md`
  mirrors the runbook's 2.11 step; the owner decides whether it goes with the runbook change
  (owner question 5). Historical plan and project documents are not rewritten.

### 7.4 Changelog

A `CHANGELOG.md` `[Unreleased]` entry marked breaking: ACM 2.11, 2.12 and 2.13 are no longer accepted
and are refused at preflight with `unknown_acm_minor`; ACM 5.0 is accepted on the `active_2_17`
contract; the five pins; migration journals frozen on 2.12 or 2.13 by a development build are refused,
with the §4 recovery; the `acm_backup_schedule` module no longer plans `delete`.

## 8. Supported-version statement for the 2.0 release notes

> ACM switchover 2.0 supports hub pairs that run the **same** Red Hat Advanced Cluster Management
> minor: **2.14, 2.15, 2.16, 2.17 or 5.0**. ACM 2.11, 2.12 and 2.13 are no longer supported; both the
> Python CLI and the Ansible collection refuse them at preflight, before any change.
>
> Evidence tier: for each supported minor, the tool's restore-controller contract is
> **fixture-tested against the pinned upstream source** of the cluster-backup controller shipped in
> that minor's latest z-stream as of 2026-12-01 (2.14.7, 2.15.9, 2.16.7, 2.17.4, 5.0.1). It is **not
> lab-validated**: live validation is tracked in #424. A z-stream released after 2026-12-01 has not been
> source-reviewed.

Two qualifiers depend on owner decisions: a 2.14.2 floor (owner question 2), and the Velero 1.18 Backup
phases of #429, which affect OADP 1.6 hubs (OCP 4.22 and later, including every 5.0 hub) until #429 is
fixed [I for the hub set, from the 5.0 review §4].

## 9. What this supersedes

Nothing in the amended documents is rewritten; these statements are superseded from this amendment on.

- **August amendment.**
  - §4: the `acm_minor` enum `"2.12" | … | "2.17"` becomes `"2.14" | "2.15" | "2.16" | "2.17" | "5.0"`.
  - §4 `passive_patch`: "Every pinned ACM 2.12-through-2.17 controller snapshot" reads "every pinned
    controller snapshot (§3)".
  - §5: the six-row matrix, "one controller-generation algorithm is not extrapolated across all six ACM
    minors" and "All six inspected Restore APIs…" read as the five lanes of §3. The legacy-model
    description stands and now applies to 2.14–2.16; the 2.17 description applies to 2.17 and 5.0.
  - §5 "`passive_patch`: legacy 2.12–2.16 contract" and the `EnabledWithErrors` sentence: "legacy
    2.12–2.16" reads "legacy lanes (2.14–2.16)"; "pinned 2.17 contract" reads "`active_2_17` lanes
    (2.17, 5.0)".
  - Criterion 20 reads "the 2.14–2.16 snapshots use the legacy … model; the pinned 2.17 and 5.0
    snapshots use the exact `getLatestVeleroRestores` cohort rule …".
  - Criterion 30 reads "… against all five immutable controller snapshots of the 2026-12-01 amendment".
  - §11 item 1 "all-six-lane controller-contract fixtures" reads "every-lane".
- **Child-evidence amendment.** The header's pin list (2.12 `74b54988…` to 2.17 `c8578f94…`) is
  historical and identifies what `U<lane>` meant when written; current pins are §3. §5.3 "one of the
  six pinned minors" reads "one of the accepted minors of the 2026-12-01 amendment". The `U2.12–2.13`
  references stay as history.
- **PR C decisions amendment.** The header pin list is historical as above. §1.1 "the 2.13–2.15
  producer sources are not pinned here, so their producer behavior is inferred": the producer
  declarations (`backup.go` `veleroScheduleNames`, `setCredsBackupInfo`) are now verified identical at
  the 2.14, 2.15 and 2.16 pins and shipped commits [V], and the 2.12 anchor is historical. Criterion
  42 "per legacy lane" means 2.14, 2.15 and 2.16.
- **5.0 review (#422 comment), §3.2 design decision.** Option (a), one pin per minor, is adopted (§3
  rule 2).

## 10. Acceptance criteria

Criteria 1–42 of the amended documents stand, as read in §9. New:

43. `ACM_MINOR_CONTRACTS` holds exactly 2.14, 2.15, 2.16 → `legacy_2_12_2_16` and 2.17, 5.0 →
    `active_2_17`, and `PINNED_CONTROLLER_SHAS` holds exactly the five commits of §3, in both form
    factors and in the shared vectors; the Bash accepted-minor list equals them.
44. A hub on any minor outside the table (including 2.11, 2.12, 2.13 and a future 5.1) is refused with
    `unknown_acm_minor` before any mutation, in both form factors, with tests.
45. A migration journal recording `acm_minor` `"2.12"` or `"2.13"` is refused before any ACM
    Restore, Velero Restore, Restore-cleanup, BackupSchedule or old-hub write, at activation,
    post-activation and finalization entry, in both form factors; only the PR C §2.2 Argo CD re-pause
    may precede the refusal; the full reset remains the only path that discards the journal;
    `schema_version` stays `2`.
46. 5.0 runs every `active_2_17` vector; 2.14–2.16 run every legacy vector; source ranges cite the
    §3 pins.
47. No form factor plans or performs a BackupSchedule delete to pause; a version below 2.12 refuses
    before any BackupSchedule write; the saved-schedule recreate path is unchanged.
48. Shipped operator documentation states exactly the accepted set and its evidence tier and advertises
    no 2.11–2.13 path, with the runbook and skills excepted until their separate approval.

## 11. Open questions for the owner

1. **Durable evidence reference.** The 2.17/5.0 review is on #422 as a comment; the legacy-lane review
   is not yet. It should be posted to #422 (report plus checksummed evidence) before approval, so this
   amendment cites a durable record.
2. **2.14.0 and 2.14.1.** They predate upstream fix #1449 (§2.2). Recommendation: state "2.14.2 or
   later" in the support statement and documentation only. A runtime z-stream floor would be a new
   refusal surface and needs its own decision.
3. **Future z-streams.** The runtime gates on the minor, so a later z-stream (2.17.5, 5.0.2, …) is
   accepted without review. Proposed release rule: before each release, rerun the catalog chain; a new
   shipped controller commit for an accepted minor needs a source pass, and a contract-relevant change
   blocks the release until amended.
4. **Contract names.** Keep `legacy_2_12_2_16` / `active_2_17` (recommended, §3.1) or rename.
5. **Protected and derived runbook text.** The runbook, the skills and the runbook TL;DR still describe
   the 2.11 delete path. They need a separate approved change; #422's acceptance line "nothing advertises
   2.11 to 2.13" is met for them only then.

## 12. Out of scope

- Velero 1.18 Backup phases `Queued` and `ReadyToStart`, tracked in #429.
- Upstream behaviour new in 2.17.z and 5.0 outside the contract (klusterlet ManifestWorks while
  `disable-auto-import` is set; Hive syncset pause on detach), covered by the live runs.
- Lab validation (#424).
- Python 3.14 support, also in 2.0 scope.
