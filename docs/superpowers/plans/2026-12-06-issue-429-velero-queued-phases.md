# Velero 1.18 Backup phases `Queued` and `ReadyToStart` implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking. This plan runs Native (executing-plans) in the thread that wrote it.

**Goal:** Every Velero Backup phase decision in the Python CLI, the collection and the Bash
validators treats `New`, `Queued`, `ReadyToStart`, `InProgress`, `WaitingForPluginOperations`
and `Finalizing` as "not finished, can still succeed", and refuses everything else that is not
`Completed`.

**Architecture:** One named in-flight set per form factor (`VELERO_BACKUP_IN_FLIGHT_PHASES` in
`lib/constants.py`, the collection's `plugins/module_utils/constants.py` and
`scripts/constants.sh`), held equal by a new parity test that reads a shared fixture recording
the reviewed Velero source. Continuity accepts the set plus `Completed`; preflight waits and
postflight warns on the set. The collection role receives the list once, through `vars` on its
`progress.yml` include.

**Tech Stack:** Python 3 (CLI and `module_utils`), Ansible role YAML/Jinja, Bash, pytest through
`uv`.

**Spec:** [Approved design](../specs/2026-12-06-issue-429-velero-queued-phases-design.md)
(decisions 1A, 2A, 3A, 4A, 5A).

## Global Constraints

- Base and merge base `5d47f42fbca2b61c1eb063fec9873777012d405b` (`origin/ansible`).
- The in-flight set, in this order: `New`, `Queued`, `ReadyToStart`, `InProgress`,
  `WaitingForPluginOperations`, `Finalizing`. Product code never lists refused phases.
- No new setting, timeout, poll interval, reason code, state or checkpoint field, RBAC rule or
  refusal text (decision 4A). Result IDs stay. Python `select` changes; collection `select` does
  not.
- An empty or missing phase stays refused (decision 5A). Unknown phases stay refused.
- No product code reads a test fixture. The form factors never import each other; root tests
  may import collection `module_utils`.
- Not edited: `docs/ACM_SWITCHOVER_RUNBOOK.md`, `.claude/skills/**`, `completions/`,
  `get-pip.py`, `*.lock`, `AGENTS.md`, `lib/migration_evidence.py` (`PINNED_CONTROLLER_SHAS`)
  and its mirror, `docs/ansible-collection/compatibility.md`, and #566's three test files.
- Host: no `pytest -n auto`, focused tests only, through `uv`, one command at a time. Commit
  with the noreply identity of `origin/ansible`'s last non-merge author, passed per command.
- Commands (run from the worktree root; `C=ansible_collections/tomazb/acm_switchover`):
  - `ROOT` = `uv run --quiet --no-project --with-requirements requirements.txt --with-requirements requirements-dev.txt python -m pytest -q -n 0 -p no:cacheprovider`
  - `COLL_MIN` = `PYTHONPATH=. ANSIBLE_COLLECTIONS_PATH="$PWD:$HOME/.ansible/collections" uv run --quiet --no-project --python 3.11 --with 'ansible-core==2.16.*' --with-requirements requirements.txt --with-requirements requirements-dev.txt --with-requirements $C/requirements.txt python -m pytest -q -n 0 -p no:cacheprovider`
  - `COLL_CUR` = the same with `--python 3.12 --with 'ansible-core==2.21.*'` (the CI `min` and
    `current` lanes). Collection runs use `COLL_MIN` during tasks; Task 6 runs both lanes.

## Review Focus

1. A Backup with no `status` in the collection `until` wait: today
   `selectattr('status.phase', 'equalto', …)` raises on both lanes (probed 2026-12-06), so the
   replacement must be `selectattr('status.phase', 'in', …)`, which raises identically; the
   static test in Task 4 pins that form.
2. A Backup whose phase is `""` or absent: refused in continuity, not waited for in preflight,
   a failure in postflight. Task 2's classification test pins it for both continuity owners,
   Task 5's for the Bash helper.
3. Kubernetes JSONPath output for a Backup with no `status.phase`: the Bash LIST prints
   `name<TAB>` and the name must not be reported as in flight. Task 5's helper test pins it.
4. A queued Backup that never starts: every wait ends at its existing bound with today's text.
   Tasks 2, 3, 4 and 5 each carry a stuck-`Queued` case.
5. `FailedValidation` after `Queued`/`ReadyToStart` (Velero 1.18 validates late): refused at
   first observation, without waiting. Task 2 pins it in both form factors.

---

### Task 1: Shared phase fixture, three constants and their parity test

**Files:**
- Create: `tests/fixtures/velero_backup_phases.json`, `tests/test_velero_backup_phase_parity.py`
- Modify: `lib/constants.py:388` (after `BACKUP_INTEGRITY_MAX_AGE_SECONDS`),
  `$C/plugins/module_utils/constants.py:12` (after the `ACM_BACKUP_*` block),
  `scripts/constants.sh:98` (after `BACKUP_IN_PROGRESS_POLL_SECONDS`),
  `tests/test_constants_parity.py` (`CONSTANT_PAIRS`)

**Interfaces:**
- Produces: `VELERO_BACKUP_IN_FLIGHT_PHASES: tuple[str, ...]` in both Python constants modules,
  each with a comment naming the fixture; `export VELERO_BACKUP_IN_FLIGHT_PHASES="New Queued
  ReadyToStart InProgress WaitingForPluginOperations Finalizing"` in `scripts/constants.sh`.
- Produces: the fixture shape `{"source": {repository, tag, commit, path, sha256, reviewed},
  "identical_at": [...], "absent_before": {...}, "phases": [{"phase": str, "class":
  "in_flight"|"completed"|"refused"}]}` and the test helper `in_flight_from_fixture() ->
  tuple[str, ...]` (fixture order, `class == "in_flight"`), used by Tasks 2 and 5.

- [ ] **Step 1: Write the fixture.** Source `https://github.com/vmware-tanzu/velero`, tag
  `v1.18.4`, commit `4ee1e79a7aed367fd9b767b8219ec65bd0c96892`, path
  `pkg/apis/velero/v1/backup_types.go`, sha256
  `8831d8eb3d74701a82e76b63b58c14a6426d44d0c9d11a3c70ec49846a4bac99`, reviewed `2026-12-06`.
  `identical_at`: velero `v1.18.0` `6adcf06b5b0e6fb93998d3e101e2cbdc134fa3c3`;
  `https://github.com/openshift/velero` branch `oadp-1.6`
  `6ec33ac9e956d7b0c40d31e8b0f488e3d8f195ed`. `absent_before`: `v1.17.2`
  `7013a4097f17a97a0201c0ad3c9dd3f810d32bf6`, phases `Queued`, `ReadyToStart`. `phases`, in
  upstream order: New, Queued, ReadyToStart (in_flight), FailedValidation (refused),
  InProgress, WaitingForPluginOperations (in_flight), WaitingForPluginOperationsPartiallyFailed
  (refused), Finalizing (in_flight), FinalizingPartiallyFailed (refused), Completed
  (completed), PartiallyFailed, Failed, Deleting (refused).
- [ ] **Step 2: Write the failing tests** in `tests/test_velero_backup_phase_parity.py`:
  - `test_fixture_records_thirteen_upstream_phases_once`: 13 unique phases, every class in
    the three allowed values, exactly one `completed` (`Completed`), `absent_before.phases`
    are `in_flight` entries.
  - `test_python_and_collection_in_flight_constants_match_fixture`: both constants
    `== in_flight_from_fixture()`.
  - `test_bash_in_flight_list_matches_fixture`: `bash -c "source scripts/constants.sh && printf
    '%s' \"$VELERO_BACKUP_IN_FLIGHT_PHASES\""` splits to the same tuple.
  - In `tests/test_constants_parity.py`, add the pair
    `"VELERO_BACKUP_IN_FLIGHT_PHASES": "VELERO_BACKUP_IN_FLIGHT_PHASES"`.
- [ ] **Step 3: Run and record RED.** `$ROOT tests/test_velero_backup_phase_parity.py
  tests/test_constants_parity.py`. Expected: the fixture test passes; the constant tests fail
  with `AttributeError` (Python, collection) and an empty Bash list.
- [ ] **Step 4: Add the three constants** with the exact values above.
- [ ] **Step 5: Run GREEN.** Same command. Expected: all pass.
- [ ] **Step 6: Commit** `feat(constants): name the Velero Backup in-flight phases (#429)`.

### Task 2: Finalization continuity follows queued Backups (both form factors)

**Files:**
- Modify: `modules/backup_continuity.py:115,156`, `$C/plugins/module_utils/backup_continuity.py:96`
- Modify (tests): `tests/test_velero_backup_phase_parity.py`, `tests/test_backup_continuity.py`,
  `tests/fixtures/backup_continuity_compatibility.json`, `$C/tests/unit/test_backup_continuity.py`,
  `$C/tests/integration/test_backup_continuity_runtime.py:511-566`

**Interfaces:**
- Consumes: `VELERO_BACKUP_IN_FLIGHT_PHASES` (Task 1), `in_flight_from_fixture()` and the fixture.
- Produces: module-private `_ACCEPTED_PHASES = (*VELERO_BACKUP_IN_FLIGHT_PHASES, "Completed")` in
  each continuity module. `validate_backup` raises `backup_not_completed` for any phase outside
  it; Python `select` skips candidates outside it. The collection `select` is unchanged.

- [ ] **Step 1: Write the failing tests.**
  - Parity file, `test_validate_backup_classifies_every_upstream_phase` parametrized over
    `(python_owner, collection_owner)` × the 13 fixture phases + `"Paused"` (invented) +
    `""` + phase key absent: start from the `plugin-operations-pending` vector's backup and
    inputs; `in_flight`/`completed` return `result["phase"] == phase`; everything else raises
    `BackupContinuityError` with `reason == "backup_not_completed"`.
  - Shared vectors (same shape as `plugin-operations-pending`, `reason` and
    `collection_reason` equal): `queued-pending` (`Queued`, null), `ready-to-start-pending`
    (`ReadyToStart`, null), `failed-validation` (`FailedValidation`, `backup_not_completed`),
    `deleting` (`Deleting`, `backup_not_completed`), `unknown-phase` (`Paused`,
    `backup_not_completed`).
  - `tests/test_backup_continuity.py`, using `_phase_sequence` and `make_finalization`:
    - `test_queued_backup_is_followed_to_clean_completion_with_same_uid`: phases `New, Queued,
      ReadyToStart, InProgress, Completed`, baseline LIST shows `observed[0]`; name recorded;
      named GETs `== [name] * 5`.
    - `test_earliest_candidate_first_seen_queued_is_selected`: baseline LIST shows the Backup
      `Queued`, then `Completed`; recorded name is that Backup.
    - `test_recorded_name_queued_on_entry_is_followed`: `record_new_backup(name)` first; LIST
      shows it `Queued`; GETs `Queued, Completed`; proof succeeds.
    - `test_failed_validation_after_queue_refuses_without_waiting`: `New, Queued,
      ReadyToStart, FailedValidation`; `backup_not_completed`; no name recorded; 4 GETs.
    - `test_unknown_phase_after_queued_refuses_without_waiting`: `Queued, Paused`;
      `backup_not_completed`; 2 GETs.
    - `test_backup_stuck_in_queued_ends_in_timeout_refusal`: every GET `Queued`, `timeout=5`;
      raises matching `verification timeout`; GETs > 1; `new_backup() is None`.
  - Collection unit: `test_queued_backup_is_followed_to_clean_completion_with_same_uid`
    (as the plugin-operations test, the five phases above, `get_params[1:]` names `* 5`),
    `test_failed_validation_after_queue_refuses_without_waiting` (`get_calls == 5`: LIST + 4)
    and `test_backup_stuck_in_queued_ends_in_timeout_refusal` (every GET `Queued`; matches
    `verification timeout`).
  - Collection runtime: rename to `test_real_module_waits_through_in_flight_phases_only`,
    parametrize `(phases, proved, named_gets)`, keep the two cases (5, 3) and add
    `queued-pending` (`New, Queued, ReadyToStart, InProgress, Completed`, True, 5) and
    `queued-failed-validation` (`New, Queued, ReadyToStart, FailedValidation`, False, 4).
- [ ] **Step 2: Run and record RED.** `$ROOT tests/test_velero_backup_phase_parity.py
  tests/test_backup_continuity.py tests/test_backup_continuity_parity.py`, then `$COLL_MIN
  $C/tests/unit/test_backup_continuity.py $C/tests/integration/test_backup_continuity_runtime.py
  -k "in_flight or queued or vectors"`. Expected: every new test fails. Acceptance cases and
  the `Queued`/`ReadyToStart` classification and vectors fail with `backup_not_completed`;
  the new refusal and stuck cases fail on their GET counts or reason, because the base
  refuses at the first `Queued` observation (collection, recorded name) or never selects
  the Backup (Python). The other classification entries and the `failed-validation`,
  `deleting` and `unknown-phase` vectors pass already; they pin behaviour that must not change.
- [ ] **Step 3: Implement** `_ACCEPTED_PHASES` and use it at the three sites, keeping the
  existing comment's meaning.
- [ ] **Step 4: Run GREEN.** Same two commands. Expected: all pass.
- [ ] **Step 5: Commit** `fix(continuity): follow queued Velero Backups to completion (#429)`.

### Task 3: Python preflight and the e2e stability wait

**Files:**
- Modify: `modules/preflight/backup_validators.py:136,223`, `tests/e2e/orchestrator.py:582`
- Modify (tests): `tests/test_preflight_validators_unit.py` (`TestBackupValidator`),
  `tests/e2e/test_e2e_harness_contracts.py`

**Interfaces:**
- Consumes: `VELERO_BACKUP_IN_FLIGHT_PHASES` from `lib.constants`.

- [ ] **Step 1: Write the failing tests.**
  - `test_backup_in_flight_phase_is_waited_for` parametrized `phase` over `Queued`,
    `ReadyToStart`, `Finalizing`: the `test_backup_in_progress` setup with that phase on the
    newest Backup; one critical failed result whose message contains `"backup(s) in
    progress"` and `"backup-in-progress"`.
  - `test_queued_backup_that_completes_during_wait_passes`: `list_custom_resources.side_effect`
    returns the Backup `Queued` (initial LIST), then `Completed` (wait poll and post-wait
    refresh); the single `Backup status` result passes with "completed successfully".
  - `test_stability_wait_treats_queued_backup_as_in_progress` in the e2e harness file:
    patch `tests.e2e.orchestrator.KubeClient`, `.time.sleep` and `.time.time` (a counter);
    LIST returns, in order, a completed set of all `ACM_BACKUP_SCHEDULE_TYPES` plus a newer
    `Queued` Backup twice, then the set with that Backup `Completed` twice; assert
    `list_custom_resources.call_count == 4` (base returns after 2).
- [ ] **Step 2: Run and record RED.** `$ROOT tests/test_preflight_validators_unit.py
  tests/e2e/test_e2e_harness_contracts.py -k "in_flight or queued or Queued"`. Expected: the
  phase cases fail on "in unexpected state" and the e2e test sees 2 calls.
- [ ] **Step 3: Implement** `in VELERO_BACKUP_IN_FLIGHT_PHASES` at the three sites.
- [ ] **Step 4: Run GREEN.** Same command, then `$ROOT tests/test_preflight_validators_unit.py
  tests/e2e/test_e2e_harness_contracts.py`. Expected: all pass.
- [ ] **Step 5: Commit** `fix(preflight): wait for queued Velero Backups in Python preflight (#429)`.

### Task 4: Collection preflight role

**Files:**
- Modify: `$C/roles/preflight/tasks/validate_backups.yml:2-3`,
  `$C/roles/preflight/tasks/validate_backups/progress.yml:7,26,62,81,99,118,154,173`
- Modify (tests): `$C/tests/unit/test_preflight_parity.py:613,671,674`,
  `$C/tests/integration/test_preflight_role.py:385-485`

**Interfaces:**
- Consumes: the collection `VELERO_BACKUP_IN_FLIGHT_PHASES`.
- Produces: include `vars: {_acm_velero_backup_in_flight_phases: [six phases]}`; detection uses
  `backup.get('status', {}).get('phase') in _acm_velero_backup_in_flight_phases`; `until` uses
  `selectattr('status.phase', 'in', _acm_velero_backup_in_flight_phases)`. Messages: "primary
  backup(s) still in progress after waiting", "restore-only target backup(s) still in progress
  after waiting".

- [ ] **Step 1: Write the failing tests.**
  - Parity unit: `test_progress_include_receives_the_collection_in_flight_phases` (the
    `vars` of the progress include, parsed with `yaml.safe_load`, equal
    `list(VELERO_BACKUP_IN_FLIGHT_PHASES)`); `test_progress_tasks_name_no_single_phase`
    (`progress.yml` contains no `'InProgress'`, four `in _acm_velero_backup_in_flight_phases`
    and two `selectattr('status.phase', 'in', _acm_velero_backup_in_flight_phases)`); line
    613 asserts `"_acm_velero_backup_in_flight_phases" in text` instead of `"InProgress"`;
    lines 671/674 assert the new messages.
  - Role integration, new params: `queued-refresh` (`[[discovered Queued], [waited
    Completed], [refreshed Completed]]`, 1, `refreshed`, `Completed`) and `queued-stuck`
    (`[[discovered Queued], [waited Queued], [waited Completed], [still-running
    ReadyToStart]]`, 1, `still-running`, `ReadyToStart`); the progress branch becomes
    `if expected_phase in ("InProgress", "ReadyToStart")`.
- [ ] **Step 2: Run and record RED.** `$COLL_MIN $C/tests/unit/test_preflight_parity.py
  $C/tests/integration/test_preflight_role.py -k "in_flight or single_phase or
  remaining_in_progress or velero_backup_inventory"`. Expected: the two parity tests and the
  message test fail; `queued-*` fail on `GET` count (no wait).
- [ ] **Step 3: Implement** the include `vars`, the six expressions and two messages.
- [ ] **Step 4: Run GREEN.** Same command. Expected: all pass, all four existing inventory
  cases unchanged.
- [ ] **Step 5: Commit** `fix(collection): wait for queued Velero Backups in preflight (#429)`.

### Task 5: Bash preflight and postflight

**Files:**
- Modify: `scripts/lib-common.sh` (after `acm_version_has_contract`, line 312),
  `scripts/preflight-check.sh:310,322`, `scripts/postflight-check.sh:409-410,428`
- Modify (tests): `tests/test_velero_backup_phase_parity.py`,
  `tests/test_scripts_integration.py:688,910,1026,1058-1100,1349`

**Interfaces:**
- Consumes: `VELERO_BACKUP_IN_FLIGHT_PHASES` from `scripts/constants.sh`.
- Produces: `velero_backup_phase_in_flight PHASE` (0 if a member, else 1) and
  `list_in_flight_velero_backups CONTEXT` (one LIST with
  `-o jsonpath='{range .items[*]}{.metadata.name}{"\t"}{.status.phase}{"\n"}{end}'`
  through `"$CLUSTER_CLI_BIN"`; prints space-separated in-flight names, prints nothing when
  none; returns non-zero when the CLI fails, its stderr untouched). Postflight warning text:
  `Latest backup: '$LATEST_BACKUP' is $LATEST_PHASE (Created: $LATEST_TIME)`.

- [ ] **Step 1: Write the failing tests.**
  - Parity file: `test_bash_phase_helper_classifies_every_phase` (sourcing `constants.sh`
    and `lib-common.sh`; exit 0 exactly for the fixture's `in_flight` phases; 1 for the
    rest, `Paused` and `""`); `test_bash_lister_reports_only_in_flight_names` (a stub CLI
    printing `a\tQueued\nb\tCompleted\nc\t\nd\tReadyToStart\n` gives `a d`; a stub exiting 1
    makes the helper return non-zero).
  - Integration: parametrize `mock_oc_backup_in_progress` indirectly over `InProgress`,
    `Queued`, `ReadyToStart`, answering `*"range .items"*` with `backup-ongoing\t$PHASE`;
    `test_preflight_backup_in_progress_fails` asserts "Backup(s) in progress after waiting
    2s: backup-ongoing" for each. Move the patterns at 688 and 1026 to the new query. Make
    the 910 latest phase `${MOCK_LATEST_BACKUP_PHASE:-Completed}` and add
    `test_postflight_warns_for_queued_latest_backup` (`Queued`: warning naming `Queued`,
    `"Failed:          0"`) and `test_postflight_fails_for_unknown_latest_phase` (`Paused`:
    "failed or in unexpected state: Paused").
- [ ] **Step 2: Run and record RED.** `$ROOT tests/test_velero_backup_phase_parity.py
  tests/test_scripts_integration.py -k "bash or backup or postflight"`. Expected: the helper
  tests fail (command not found), `Queued`/`ReadyToStart` preflight cases fail, the queued
  postflight case fails; the `Paused` case passes already.
- [ ] **Step 3: Implement** the two helpers and the four call sites; `bash -n` each script.
- [ ] **Step 4: Run GREEN.** Same command, then `$ROOT tests/test_scripts_integration.py`.
  Expected: all pass.
- [ ] **Step 5: Commit** `fix(scripts): wait for and warn on queued Velero Backups (#429)`.

### Task 6: Documents, verification and hand-off material

**Files:**
- Modify: `CHANGELOG.md` (`[Unreleased]` → `### Fixed`), `docs/operations/usage.md` (the
  "Pending objects may complete within the existing wait" paragraph), `$C/README.md:76-81`,
  `scripts/README.md` (check 9), `docs/ansible-collection/scenario-catalog.md` (backup
  continuity coverage), `docs/ansible-collection/test-migration-catalog.md` (a row for the new
  parity file, after line 32)
- Create (scratchpad, not committed): the draft PR body and the empty-phase issue text.

- [ ] **Step 1: Update the documents.** Name the six phases and "Velero 1.18.4 / OADP 1.6,
  reviewed 2026-12-06, recorded in `tests/fixtures/velero_backup_phases.json`"; preflight
  "waits while any Backup is in one of the in-flight phases"; postflight warns.
- [ ] **Step 2: Run the documentation guardrails.** `$ROOT tests/test_documentation_guardrails.py
  tests/test_ci_guardrails.py`. Expected: pass.
- [ ] **Step 3: Run the focused set on both lanes, one after the other.** `$ROOT` on the
  design's root files plus `tests/test_constants_parity.py`, `tests/test_scripts_integration.py`
  and `tests/e2e/test_e2e_harness_contracts.py`; `$COLL_MIN`, then `$COLL_CUR`, on the four
  collection files plus `$C/tests/unit/test_preflight_parity.py`. Expected: all pass; keep the
  tails.
- [ ] **Step 4: Gates.** `black --check` and `isort --check-only --profile black
  --line-length 120` on changed Python; `mypy` on changed product Python;
  `bash -n scripts/lib-common.sh scripts/constants.sh scripts/preflight-check.sh
  scripts/postflight-check.sh`; `git diff --name-only 5d47f42f -- docs/ACM_SWITCHOVER_RUNBOOK.md
  .claude/skills completions get-pip.py '*.lock' AGENTS.md` prints nothing.
- [ ] **Step 5: Commit** `docs: record the Velero in-flight Backup phases (#429)`; then
  `git fetch origin`, and if `origin/ansible` moved, rebase and re-run Step 3.
- [ ] **Step 6: Write the draft PR body** (summary, the three protected passages with the
  design's proposed text for #422's protected-file PR, the verification tails) and the
  empty-phase issue text with its upstream lines.
