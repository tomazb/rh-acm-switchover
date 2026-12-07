# ACM contract matrix for 2.0 (#422) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this
> plan task-by-task. The execution method is already chosen: Native, in the planning thread, with
> one independent review of the whole branch at the end, arranged by the orchestrator. No per-task
> subagents. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make the Python CLI, the Ansible collection and the Bash scripts accept exactly ACM 2.14,
2.15, 2.16, 2.17 and 5.0, refuse every other minor before any write, and drop the ACM 2.11
BackupSchedule delete-to-pause path.

**Architecture:** Three reviewable units, in this order. (A) An early journal-compatibility check at
activation, post-activation and finalization entry that reuses the existing journal validator, lane
check and refusal codes. (B) The contract table, the five pins, the Bash list and the shared
vectors, with the tests and documents that name them. (C) Removal of the delete-to-pause path. The
contract table stays the only acceptance decision; nothing new is journaled.

**Tech Stack:** Python 3.10+, Ansible collection `tomazb.acm_switchover` (ansible-core 2.21,
`kubernetes.core`), Bash, pytest, hypothesis, loopback fake Kubernetes APIs.

**Spec:** [R4-04 controller-contract matrix: ACM support set for 2.0](../../plans/2026-12-01-r4-04-acm-contract-matrix-2-0-amendment.md),
approved and merged 2026-12-03 as PR #436. "§" and "criterion" numbers below refer to it. Governing
issue: [#422](https://github.com/tomazb/rh-acm-switchover/issues/422).

**Location of this plan:** `docs/superpowers/plans/`. The Authoritative Document Index in `AGENTS.md`
has no row for implementation plans, so the Superpowers default applies. The R4-04 design
amendments stay in `docs/plans/`.

## Start gate record

- Base, head and merge base: `5d47f42fbca2b61c1eb063fec9873777012d405b` (`origin/ansible`, fetched
  2026-12-06). Working tree clean. Branch `feat/422-acm-contract-matrix`.
- `AGENTS.md` is identical to `origin/ansible`. No `AGENTS.md` edit is needed or proposed: it names
  no ACM version.
- Protected boundary: `docs/ACM_SWITCHOVER_RUNBOOK.md`, `.claude/skills/**`, `completions/`,
  `get-pip.py`, `*.lock`. This plan edits none of them (see "Deferred protected edits").
- The spec cites base `6750b137`. 155 commits have landed since, including #435 (the #418 gates),
  #436 (the spec) and #443. Every line number in this plan was read at `5d47f42f`.

## Global Constraints

Values copied from the spec. Every task implies them.

- Accepted minors, in table order: `2.14`, `2.15`, `2.16`, `2.17`, `5.0`. Dropped: `2.11`, `2.12`,
  `2.13`. Key order matters: the refusal message prints the keys and a parity test compares the
  ordered list with Bash.
- `ACM_MINOR_CONTRACTS = {"2.14": "legacy_2_12_2_16", "2.15": "legacy_2_12_2_16", "2.16": "legacy_2_12_2_16", "2.17": "active_2_17", "5.0": "active_2_17"}`.
- `PINNED_CONTROLLER_SHAS` (`stolostron/cluster-backup-operator`):

  | Minor | Commit | Shipped in |
  |---|---|---|
  | 2.14 | `f424f4229a1ad8d53de07ca699d09cc6c1f339cc` | 2.14.7 |
  | 2.15 | `7359da0b03282cd16da6a0ffb5a9d583a08e9e65` | 2.15.9 |
  | 2.16 | `7605595e002b86d0fa50afe3390b302269205254` | 2.16.7 |
  | 2.17 | `0538731187d36fd7d033515600a9674039a0c559` | 2.17.4 |
  | 5.0 | `a92dcaa6803cf9a05f97390b371145c7dc19b1ab` | 5.0.1 |

- Bash: `ACM_CONTRACT_MINORS="2.14 2.15 2.16 2.17 5.0"`.
- Contract names `legacy_2_12_2_16` and `active_2_17` are not renamed (§3.1).
- `migration_backups.schema_version` stays `2` (§4.3). No journal field is added. Pins are not
  journaled (§3 rule 5).
- No new refusal code (§4.2). The codes in play are `unknown_acm_minor`, `malformed_restore`,
  `controller_contract_mismatch` and `controller_lane_changed`.
- A journal frozen on a removed minor is invalid. There is no migration. Recovery is §4.2 rule 6:
  finish with the build that froze it while the hub still runs that minor, otherwise review by hand
  and use the full reset (`--reset-state`, or `acm_switchover_execution.checkpoint.reset: true`).
  A `reset_from` rewind stays refused. The journal is never edited by hand.
- A hub upgraded mid-transaction is refused with `controller_lane_changed`, 2.17 to 5.0 included
  (§4.2 rule 4).
- The only write that may precede the early check is the PR C §2.2 Argo CD re-pause.
- ACM 2.14 means 2.14.2 or later, in documentation only (§1 decision 4, upstream fix #1449
  `61f359c`). Z-streams are reviewed only when a minor is added (§1 decision 5).
- Both form factors change in the same pull request for each unit. No cross-import between
  `lib/`/`modules/` and the collection. No version bump. `CHANGELOG.md` entries go under
  `[Unreleased]`.
- Host limits: no `pytest -n auto` (use `-n 4`), focused runs during tasks, Python through `uv`.
  Never bare `git stash`. `git commit` needs the repository's noreply identity passed per command.

Commands used below (verified on this host):

```bash
ROOT="uv run --quiet --no-project --with-requirements requirements.txt --with pytest --with hypothesis --with pytest-xdist>=3.2.1,<4 --with pytest-mock --with cryptography python -m pytest -o addopts=--strict-markers -q"
COL="uv run --quiet --no-project --python 3.12 --with-requirements requirements.txt --with ansible-core>=2.21,<2.22 --with pytest --with hypothesis --with pytest-xdist>=3.2.1,<4 --with pytest-mock --with jsonschema --with cryptography python -m pytest -q"
export ANSIBLE_COLLECTIONS_PATH="$(pwd):${HOME}/.ansible/collections"   # collection runs, with PYTHONPATH=.
```

`-o addopts=--strict-markers` drops only the coverage reporting of the repository default.

## Review Focus

Each line is pinned by a test in the task named.

1. **Finalization retried after the hub was upgraded, on a journal whose cleanup is already
   terminal or awaits a repair.** Today that pass reads no MultiClusterHub and proceeds. It must now
   refuse with `controller_lane_changed` and write nothing. Task 2 and Task 3.
2. **A valid journal frozen on another accepted minor that shares the contract (2.17 journal, 5.0
   hub).** It must refuse before the auto-import ConfigMap write, not after. Task 1 (2.14 to 2.15)
   and Task 7 (2.17 to 5.0).
3. **A failure-rescue retry with a pending Argo CD re-pause and an incompatible journal.** The
   re-pause still runs first, then the refusal; Argo CD must not be left resumed. Task 2 and Task 3.
4. **A preview (dry-run, validate, check mode) over an incompatible journal.** Activation refuses in
   every mode; no preview may report a doomed run as ready, and no preview gains a write. Task 1 and
   Task 3.
5. **Direct `acm_backup_schedule` module call with `acm_version` below 2.12, and version spellings
   `"5.0"`, `" 5.0.1 "`, `"5.0.0-rc1"`.** The module fails with a clear message and returns no plan;
   the three surfaces agree on which spellings are accepted. Task 10 and Task 7.

## Scope check and pull request slices

The spec is one document but holds three units a reviewer could accept or reject separately. §7
says "One PR"; it was written before the size was known (see "Rough size"). Recommendation: three
pull requests, each leaving the tree passing. This is open point 2.

| Slice | Tasks | Branch | Depends on |
|---|---|---|---|
| A. Early journal-compatibility check | 1–4 | `fix/422-early-journal-check`, cut from this branch so the plan commit ships with it | nothing; it fixes a defect present at `5d47f42f` with today's table |
| B. Matrix, pins, vectors, documents | 5–8 | `feat/422-acm-contract-matrix`, rebased on `origin/ansible` after A merges | A must be merged first |
| C. Delete-to-pause removal | 9–11 | `refactor/422-remove-backupschedule-delete-pause` | independent in code; after B to avoid README, usage and CHANGELOG conflicts |

B must not merge before A: without A, the Python CLI refuses a journal frozen on 2.12 only after the
`import-controller-config` write (proven at `5d47f42f`, Task 1 step 2). Fallback if the operator
keeps one pull request: same task order, one commit group per slice, on
`feat/422-acm-contract-matrix`.

## File map

### Slice A

| File | Change |
|---|---|
| `modules/activation.py` | `activate()` runs the journal check right after the #418 gate; `_require_pinned_controller_contract` returns the minor; new `_require_compatible_journal` |
| `modules/post_activation.py` | `verify()` requires the journaled lane after loading the journal |
| `modules/finalization.py` | `_run_restore_cleanup_transaction` requires the journaled lane before `cleanup_step`, for every step |
| `ansible_collections/tomazb/acm_switchover/roles/activation/tasks/discover_resources.yml` | `journal_matches` after the invalid-journal refusal |
| `…/roles/common/tasks/require_journaled_controller_lane.yml` (new) | strict MultiClusterHub read, `acm_minor`, `journal_matches`; used by the two roles below |
| `…/roles/post_activation/tasks/resolve_migration_evidence.yml` | include the shared file when a journal exists |
| `…/roles/finalization/tasks/cleanup_journaled_restore.yml` | lane check moves ahead of the step decision, all steps |
| Tests | `tests/test_preflight_acm_minor_contract.py`, `tests/test_activation.py`, `tests/test_post_activation.py`, `tests/test_post_activation_transaction_parity.py`, `tests/test_post_activation_kubeconfig_integrity.py`, `tests/test_finalization.py`, `tests/test_finalization_backup_strict.py`, `tests/test_restore_cleanup_transaction_parity.py`, `tests/test_argocd_rescue_journal.py`; collection `tests/integration/test_activation_transaction_runtime.py`, `test_post_activation_evidence_runtime.py`, `test_finalization_cleanup_runtime.py`, `test_journal_rescue_runtime.py` |
| Documents | `docs/operations/usage.md` (Migration Evidence), `docs/ansible-collection/parity-matrix.md` rows activation, post-activation verification, finalization, `CHANGELOG.md` |

### Slice B

| File | Change |
|---|---|
| `lib/migration_evidence.py:34-54`, collection `plugins/module_utils/migration_evidence.py:35-55` | the two tables and their comments |
| `lib/migration_journal.py`, `lib/migration_child_evidence.py` and both mirrors | comments and docstrings only; the enum is derived |
| `scripts/constants.sh:74` | the list |
| `tests/fixtures/r4_04_migration_evidence_vectors_gen.py`, `…_vectors.json` | lanes, 95 source ranges, contract cases; regenerated JSON |
| `docs/plans/<date>-r4-04-acm-contract-matrix-2-0-source-line-map.md` (new) | the per-lane line map (see "Evidence to record") |
| Tests | `tests/test_migration_evidence.py`, `tests/test_migration_evidence_parity.py`, `tests/test_preflight_acm_minor_parity.py`, `tests/test_preflight_acm_minor_contract.py`, `tests/test_activation_transaction_parity.py`; collection `tests/unit/plugins/module_utils/test_migration_evidence.py`, `tests/unit/test_preflight_acm_minor_contract.py`, `tests/integration/test_acm_minor_contract_gate_runtime.py`, `test_preflight_role.py`, `test_restore_only_extra_vars_runtime.py`, `test_activation_transaction_runtime.py`, `fixtures/preflight/version_mismatch.yml`, `test_switchover_roles.py` |
| Documents | collection `docs/compatibility.md`, `README.md`, `docs/operations/usage.md`, `docs/reference/validation-rules.md`, `scripts/README.md`, collection `docs/coexistence.md`, `CHANGELOG.md`; open point 6: `deploy/acm-policies/README.md`, `deploy/helm/acm-switchover-rbac/README.md`, `docs/deployment/rbac-deployment.md` |

### Slice C

| File | Change |
|---|---|
| `modules/backup_schedule.py`, `modules/primary_prep.py` | refusal replaces the delete and "handled via restore" branches |
| collection `plugins/modules/acm_backup_schedule.py`, `roles/primary_prep/tasks/pause_backups.yml` | `backup_schedule_pause_mode` refuses below 2.12; delete block and rescue removed |
| Tests | `tests/test_primary_prep.py`, `tests/test_backup_schedule.py`, `tests/properties/test_backup_schedule_properties.py`; collection `tests/unit/plugins/modules/test_acm_backup_schedule.py`, `tests/unit/test_backup_schedule_persistence.py`, `tests/unit/test_validate_mode_preview_contract.py` |
| Documents | `docs/ansible-collection/behavior-map.md`, `docs/ansible-collection/parity-matrix.md` (property-test row), `docs/testing/property-based-testing-spec.md`, `docs/testing/property-based-testing.md`, `README.md`, `docs/operations/usage.md` Scenario 4, `CHANGELOG.md` |

Not changed: `lib/acm_minor_contract.py` and the #435 gates (table-driven); the `2.14.0` branches in
`modules/activation.py`, `modules/finalization.py` and `is_acm_214_or_higher` (§5.2, they stay);
historical documents under `docs/plans/`, `docs/project/`, `docs/superpowers/`; the many tests that
pass `acm_version="2.12.0"` or `"2.13.x"` as an arbitrary pause-capable version and never reach the
table (a scratch run with the new table shows they still pass).

---

## Slice A: early journal-compatibility check

### Task 1: Python activation checks the journal before its first write

**Files:**
- Modify: `modules/activation.py:217-292`
- Test: `tests/test_preflight_acm_minor_contract.py` (append after `test_a_pinned_destination_still_reaches_the_auto_import_write`), `tests/test_activation.py` (`TestActivateResumeAndEdgeCases`)

**Interfaces:**
- Produces: `SecondaryActivation._require_pinned_controller_contract(self) -> str`, returning the
  live minor of the #418 decision (`decision["acm_minor"]`, for example `"2.14"`).
- Produces: `SecondaryActivation._require_compatible_journal(self, minor: str) -> None`. It calls
  the existing `_load_journal()` and, when a journal exists, the existing
  `_require_journal_matches_run(journal, self._mutation_kind(), minor)`. It raises `FatalError`
  with the existing messages. It has no dry-run branch and performs no cluster read.

- [ ] **Step 1: Write the failing test**

```python
def _vector_journal(case_id):
    path = Path(__file__).parent / "fixtures" / "r4_04_migration_evidence_vectors.json"
    cases = json.loads(path.read_text(encoding="utf-8"))["cases"]
    return copy.deepcopy(next(case for case in cases if case["id"] == case_id)["input"]["candidate"])


def _restore_with(case_id, **fields):
    journal = _vector_journal(case_id)
    journal["restore"].update(fields)
    return journal


_PATCH_ON_214 = "journal-passive-patch-pre-patch-null-generation-legacy"
_FULL_ON_214 = "journal-pre-mutation-full-restore-legacy"


@pytest.mark.parametrize(
    "method, journal, live, refusal",
    [
        pytest.param("passive", _restore_with(_PATCH_ON_214, acm_minor="2.11"), "2.14.2",
                     "restore.acm_minor is invalid", id="minor-outside-the-table"),
        pytest.param("passive", _restore_with(_PATCH_ON_214, controller_contract="active_2_17"), "2.14.2",
                     "controller_contract_mismatch", id="contract-not-the-tables"),
        pytest.param("passive", _vector_journal(_PATCH_ON_214), "2.15.1",
                     "(controller_lane_changed)", id="lane-changed"),
        pytest.param("full", _vector_journal(_FULL_ON_214), "2.15.1",
                     "(controller_lane_changed)", id="lane-changed-full"),
        pytest.param("full", _vector_journal(_PATCH_ON_214), "2.14.2",
                     "resume with the original activation method", id="kind-changed"),
    ],
)
def test_a_resumed_activation_refuses_an_incompatible_journal_before_any_write(
    tmp_path, method, journal, live, refusal
):
    args = _activation_resume_args(tmp_path, method)      # manage_auto_import_strategy=True
    state = StateManager(args.state_file)
    record = RunRecord(state)
    record.record_hub_facts(HubFacts(primary_version=live, secondary_version=live))
    record.record_managed_cluster_expectation(["cluster-a"], 1, MANAGED_CLUSTER_EXPECTATION_DERIVED_FROM_PREFLIGHT)
    state.mark_step_completed("verify_passive_sync")
    state.state["config"]["migration_backups"] = journal
    state.set_phase(Phase.ACTIVATION)
    state.flush_state()
    primary, secondary = _prep_hub(live), _destination(live)

    with patch("acm_switchover._run_phase_post_activation") as post_activation:
        result = run_switchover(args, state, primary, secondary, logging.getLogger("acm_switchover"))

    assert result is False
    post_activation.assert_not_called()
    assert [name for name in _ACTIVATION_WRITES if getattr(secondary, name).called] == []
    assert _writes(primary) == []
    assert refusal in state.get_errors()[-1]["error"]
    stored = json.loads((tmp_path / "state.json").read_text(encoding="utf-8"))
    assert stored["config"]["migration_backups"] == journal
```

Imports: `copy`, `json` and `pathlib.Path` at the top of the module; `HubFacts`, `RunRecord` and
`MANAGED_CLUSTER_EXPECTATION_DERIVED_FROM_PREFLIGHT` inside the test, as its neighbours do. This
test was run in a scratch copy: red at `5d47f42f`, green with step 3.

Add a sixth parameter set for Review Focus 4: the `lane-changed` journal with `args.dry_run = True`
and both clients' `dry_run = True`, same assertions.

- [ ] **Step 2: Run it and confirm it fails**

Run: `$ROOT tests/test_preflight_acm_minor_contract.py -k incompatible_journal`
Expected: all five execute ids FAIL with `assert ['create_or_patch_configmap'] == []` (measured at
`5d47f42f` in a scratch copy: the refusal is logged, but after the ConfigMap write).

- [ ] **Step 3: Implement the two methods and the call**

In `activate()`, replace `self._require_pinned_controller_contract()` with
`minor = self._require_pinned_controller_contract()` followed by
`self._require_compatible_journal(minor)`, ahead of the `if self.method == "passive":` branch.
Extend the comment above it: the journal check reuses the gate's MultiClusterHub read (§4.2
"Placement"). The late checks in `_load_or_freeze_migration_journal` and
`_reconcile_migration_mutation` stay unchanged.

- [ ] **Step 4: Run the new test and the neighbours**

Run: `$ROOT tests/test_preflight_acm_minor_contract.py tests/test_activation.py tests/test_activation_evidence.py tests/test_activation_transaction_parity.py -n 4`
Expected: the new test passes. `tests/test_activation.py::TestActivateResumeAndEdgeCases::test_activate_catches_runtime_error`
and `::test_activate_reraises_programming_error` fail with "state config must be a mapping, got
Mock": their `Mock` state manager now reaches `_load_journal`. Fix the fake (give it a real
`StateManager(tmp_path / "state.json")`, or a `state` mapping without a journal); do not weaken the
check. Re-run: all pass.

- [ ] **Step 5: Commit** `fix(activation): check the recorded journal before the first activation write (#422)`

### Task 2: Python post-activation and finalization require the journaled lane first

**Files:**
- Modify: `modules/post_activation.py:183-195` (and its imports), `modules/finalization.py:380-411`
- Test: `tests/test_post_activation.py`, `tests/test_post_activation_transaction_parity.py`, `tests/test_finalization.py`, `tests/test_restore_cleanup_transaction_parity.py`, `tests/test_argocd_rescue_journal.py`

**Interfaces:**
- Consumes: `SecondaryActivation(client, state).require_journaled_controller_contract(journal: Dict) -> None`
  (`modules/activation.py:1265`, unchanged). It reads the destination MultiClusterHub strictly and
  raises `FatalError` ending in `(controller_lane_changed)`.

- [ ] **Step 1: Write the failing tests**

`tests/test_finalization.py`, next to `test_a_changed_controller_lane_refuses_before_the_barrier_or_a_resumed_delete`:

```python
@pytest.mark.unit
@pytest.mark.parametrize(
    "journal, repair",
    [(CLEANUP_RECOVERY, REPAIR_REQUEST), (CLEANUP_DONE, None), (CLEANUP_REPAIRED, None)],
    ids=["repair", "terminal", "terminal-after-repair"],
)
def test_a_changed_controller_lane_refuses_every_cleanup_step(tmp_path, cleanup_secondary, journal, repair):
    cleanup_secondary.list_custom_resources_strict.return_value = _mch("2.17.1")
    fin = _cleanup_fin(_cleanup_state(tmp_path, journal), cleanup_secondary, migration_cleanup_repair=repair)

    with pytest.raises(FatalError, match=r"frozen on ACM 2\.14.*\(controller_lane_changed\)"):
        fin._run_restore_cleanup_transaction()

    cleanup_secondary.get_custom_resource_strict.assert_not_called()   # the repair's locator read
    cleanup_secondary.delete_restore_guarded.assert_not_called()
    assert _stored(tmp_path) == journal
```

`tests/test_restore_cleanup_transaction_parity.py`: add to `SCENARIOS`
`"changed-lane-before-a-repair": (RECOVERY, [ABSENT], [], REPAIR, "2.17.1")` and
`"changed-lane-on-a-terminal-journal": (DONE, [], [], None, "2.17.1")`, both
`"controller_lane_changed"` in `EXPECTED`. In `_collection`, move the `acm_minor` and
`require_journal_matches_run` pair ahead of `cleanup_step` and drop its `step in (...)` condition,
mirroring Task 3's task order.

`tests/test_post_activation.py`, in `TestPostActivationMigrationEvidence`:

```python
def test_a_changed_controller_lane_refuses_before_any_evidence(self, tmp_path):
    secondary = _strict_secondary(*EVIDENCE_NAMES)            # every expected cluster available and joined
    secondary.list_custom_resources_strict.return_value = StrictReadOutcome.from_items(
        [{"metadata": {"name": "multiclusterhub"}, "status": {"currentVersion": "2.15.1"}}]
    )
    state = _evidence_state(tmp_path)                         # COMPLETED_JOURNAL, frozen on 2.14
    verifier = _evidence_verifier(state, secondary)

    assert verifier.verify() is False
    assert "(controller_lane_changed)" in state.get_errors()[-1]["error"]
    secondary.list_managed_clusters_strict.assert_not_called()
    assert _stored_journal(tmp_path) == COMPLETED_JOURNAL
```

`tests/test_post_activation_transaction_parity.py`: `Scenario` gains `live_version="2.14.3"`; its
`python()` fake serves that MultiClusterHub and its `collection()` runs
`col_activation.acm_minor` then `require_journal_matches_run` first. Add
`test_a_changed_lane_refuses_before_any_evidence_identically` with `live_version="2.15.1"`,
expecting `controller_lane_changed` and no write on both sides.

`tests/test_argocd_rescue_journal.py` (Review Focus 3): a retry with a pending re-pause marker in
`Phase.FINALIZATION`, a completed journal frozen on 2.14 and a destination now on 2.15.1. Assert
`order == [("pause", ["primary", "secondary"])]`, the marker cleared, the error containing
`(controller_lane_changed)`, the journal unchanged, and the only non-identity cluster call being the
MultiClusterHub strict list.

- [ ] **Step 2: Run them and confirm they fail**

Run: `$ROOT tests/test_finalization.py tests/test_restore_cleanup_transaction_parity.py tests/test_post_activation.py tests/test_post_activation_transaction_parity.py tests/test_argocd_rescue_journal.py -n 4 -k "lane"`
Expected: FAIL. Finalization repairs or returns the terminal journal; post-activation completes.

- [ ] **Step 3: Implement**

`modules/finalization.py`: in `_run_restore_cleanup_transaction`, after `_load_cleanup_journal()`
and before `cleanup_step`, call `require_journaled_controller_contract(journal)` when the journal is
not `None`; delete the `if step in ("revalidate", "delete"):` call it replaces (nothing but pure
decision code lay between). The dry-run branch (`_preview_restore_cleanup`) is not changed: it keeps
its documented "reads nothing" contract (open point 3).

`modules/post_activation.py`: in `verify()`, after `journal = self._load_post_activation_journal()`,
call the same method when the journal is not `None`; add `from .activation import SecondaryActivation`
(no import cycle: `modules/activation.py` imports neither module).

- [ ] **Step 4: Run the files and repair the fakes**

Run: `$ROOT tests/test_post_activation.py tests/test_post_activation_transaction_parity.py tests/test_post_activation_kubeconfig_integrity.py tests/test_post_activation_snapshot.py tests/test_post_activation_endpoint_identity.py tests/test_post_activation_inventory_freshness.py tests/test_finalization.py tests/test_finalization_backup_strict.py tests/test_finalization_collision_repair.py tests/test_restore_cleanup_transaction_parity.py tests/test_argocd_rescue_journal.py tests/test_main_phase_flow.py tests/test_state_handoff.py tests/test_run_record.py -n 4`
Expected ripple, measured in a scratch copy: 54 existing tests fail only because their `Mock`
destination does not serve a MultiClusterHub: `tests/test_post_activation.py` (29),
`tests/test_post_activation_transaction_parity.py` (19, fixed by step 1),
`tests/test_post_activation_kubeconfig_integrity.py` (5),
`tests/test_finalization_backup_strict.py::test_positive_empty_then_new_clean_completed_backup_completes_flow` (1).
Fix each at its fixture (`mock_secondary_client`, `_evidence_state`'s fake, the integrity module's
client): serve one MultiClusterHub on the journal's minor (`2.14.3`). `tests/test_finalization.py`
needs none: `cleanup_secondary` already serves it. Re-run: all pass.

- [ ] **Step 5: Commit** `fix(finalization,post-activation): require the journaled controller lane before any phase work (#422)`

### Task 3: Collection runs the same check before each phase's first write

**Files:**
- Create: `ansible_collections/tomazb/acm_switchover/roles/common/tasks/require_journaled_controller_lane.yml`
- Modify: `roles/activation/tasks/discover_resources.yml:43-50`, `roles/post_activation/tasks/resolve_migration_evidence.yml:10-26`, `roles/finalization/tasks/cleanup_journaled_restore.yml:34-75`
- Test: collection `tests/integration/test_activation_transaction_runtime.py`, `test_post_activation_evidence_runtime.py`, `test_finalization_cleanup_runtime.py`, `test_journal_rescue_runtime.py`

**Interfaces:**
- Consumes: `acm_migration_evidence` operations `acm_minor` (`inputs.mch_read`) and
  `journal_matches` (`inputs.journal`, `inputs.kind`, `inputs.acm_minor`), unchanged; facts
  `_acm_journal`, `_acm_has_journal`, `_acm_mutation_kind`, `_acm_activation_minor`.
- Produces: `require_journaled_controller_lane.yml`. Input: fact `_acm_journal`. It includes
  `{{ role_path }}/../activation/tasks/strict_read.yml` with key `multiclusterhubs` (the same key
  and shape as `roles/finalization/tasks/cleanup_journaled_restore.yml:50-60`), registers the
  `acm_minor` result, then runs `journal_matches` with `kind: "{{ _acm_journal.restore.mutation_kind }}"`.
  The caller owns the `when:`.

- [ ] **Step 1: Write the failing tests**

Activation (`test_activation_transaction_runtime.py`), using `_run_whole_role` and a three-line
`_vector_journal(case_id)` like the one in `test_journal_rescue_runtime.py:340`:

```python
@pytest.mark.parametrize(
    "kind, journal_id, version, refusal",
    [
        ("passive_patch", "journal-passive-patch-pre-patch-null-generation-legacy", "2.15.1", "(controller_lane_changed)"),
        ("full_restore", "journal-passive-patch-pre-patch-null-generation-legacy", "2.14.3", "resume with the original activation method"),
    ],
    ids=["lane-changed", "kind-changed"],
)
@pytest.mark.parametrize("mode", ["execute", "validate"])
def test_an_incompatible_journal_refuses_before_the_auto_import_write(tmp_path, kind, journal_id, version, refusal, mode):
    journal = _vector_journal(journal_id)
    completed, checkpoint, fake = _run_whole_role(
        tmp_path, kind,
        operational_data={
            "expected_managed_cluster_names": ["cluster-a"],
            "expected_managed_cluster_count": 1,
            "migration_backups": journal,
        },
        managed_clusters=["cluster-a"], version=version, mode=mode,
        features={"manage_auto_import_strategy": True},
    )
    assert completed.returncode != 0
    assert refusal in completed.stdout + completed.stderr
    assert fake.writes == []
    assert checkpoint["operational_data"]["migration_backups"] == journal
```

Keep `test_an_invalid_recorded_journal_blocks_before_any_read_of_restores` as the invalid-journal
proof; add a sibling that enters the whole role with `manage_auto_import_strategy` on and a journal
whose `restore.acm_minor` is `"2.11"`, asserting `fake.writes == []`.

Post-activation (`test_post_activation_evidence_runtime.py`): a completed 2.14 journal against
`FakeMigrationHub(version="2.15.1", managed_clusters=["cluster-a"])`: non-zero exit,
`(controller_lane_changed)`, `fake.writes == []`, journal unchanged.

Finalization (`test_finalization_cleanup_runtime.py`): parametrize
`test_a_changed_controller_lane_refuses` over the `revalidate`, `delete`, `repair` (recovery journal
plus repair request) and `terminal` (cleanup completed) journals; each refuses with no write and an
unchanged journal.

Rescue (`test_journal_rescue_runtime.py`, Review Focus 3): next to
`test_a_finalization_retry_repauses_then_refuses_an_incomplete_journal`, a retry with a re-pause
marker, a completed journal and a destination on another minor: the Argo CD re-pause patches are
the only writes, then `(controller_lane_changed)`.

- [ ] **Step 2: Run them and confirm they fail**

Run: `PYTHONPATH=. $COL ansible_collections/tomazb/acm_switchover/tests/integration/test_activation_transaction_runtime.py ansible_collections/tomazb/acm_switchover/tests/integration/test_post_activation_evidence_runtime.py ansible_collections/tomazb/acm_switchover/tests/integration/test_finalization_cleanup_runtime.py ansible_collections/tomazb/acm_switchover/tests/integration/test_journal_rescue_runtime.py -n 4 -k "lane or incompatible"`
Expected: FAIL. Activation `execute` shows the `import-controller-config` write in `fake.writes`;
the `repair` and `terminal` finalization cases succeed; post-activation succeeds.

- [ ] **Step 3: Implement**

- `discover_resources.yml`, after "Refuse an invalid recorded migration journal":

  ```yaml
  # Amendment 2026-12-01 section 4.2 rule 2: before manage_auto_import.yml and any Restore write.
  - name: Require a recorded migration journal to belong to this run before any activation write
    tomazb.acm_switchover.acm_migration_evidence:
      operation: journal_matches
      inputs:
        journal: "{{ _acm_journal }}"
        kind: "{{ _acm_mutation_kind }}"
        acm_minor: "{{ _acm_activation_minor.acm_minor }}"
    when: _acm_has_journal | bool
  ```

  The later `journal_matches` in `activate_restore.yml:109-115` stays.
- `resolve_migration_evidence.yml`: include the shared file `when: _acm_has_journal | bool`, after
  the journal facts and before "Require the completed migration journal of an executing run".
- `cleanup_journaled_restore.yml`: inside the executing block, replace the
  "Require the journaled controller lane" block with an include of the shared file, placed before
  "Decide the journaled Restore-cleanup step", `when: _acm_has_journal | bool`. The preview block is
  unchanged.

- [ ] **Step 4: Run the collection lanes this touches**

Run step 2's command without `-k`, then
`PYTHONPATH=. $COL ansible_collections/tomazb/acm_switchover/tests/unit -n 4`.
Expected: PASS. A static guard that enumerates strict-read sites, journal-key tasks or mutating
tasks must list the new tasks file; add the file to the guard's inventory, never an exemption.

- [ ] **Step 5: Commit** `fix(collection): check the recorded journal before each phase's first write (#422)`

### Task 4: Slice A documents and gates

**Files:** `docs/operations/usage.md` (Migration Evidence, from `:639`),
`docs/ansible-collection/parity-matrix.md:14-16`, `CHANGELOG.md` (`[Unreleased]`, Fixed)

- [ ] **Step 1:** In `usage.md`, state the rule in two sentences: a recorded journal that is
  invalid, records another activation method, or was frozen on another ACM minor is refused at the
  start of activation, post-activation and finalization, before any change other than a pending
  Argo CD re-pause; then the §4.2 rule 6 recovery (three items, verbatim in meaning).
- [ ] **Step 2:** In the parity matrix, add to each of the three rows: "the recorded journal is
  proven against the live destination minor before the phase's first write (#422)". Status stays
  `dual-supported`.
- [ ] **Step 3:** `CHANGELOG.md`: one Fixed entry naming the three phases, the ConfigMap, the two
  cleanup steps that were unchecked, and that codes are unchanged.
- [ ] **Step 4:** Run the slice gates (see "Verification gates"). Expected: all pass.
- [ ] **Step 5: Commit** `docs: record the early journal-compatibility check (#422)`

---

## Slice B: matrix, pins, vectors and documents

### Task 5: The contract table, pins and Bash list

**Files:**
- Modify: `lib/migration_evidence.py:34-54`, `ansible_collections/tomazb/acm_switchover/plugins/module_utils/migration_evidence.py:35-55`, `scripts/constants.sh:70-74`
- Modify (comments only): `lib/migration_journal.py`, `lib/migration_child_evidence.py:91,156-159` and both mirrors
- Test: `tests/test_migration_evidence.py:184-194`, `tests/test_migration_evidence_parity.py`, collection `tests/unit/plugins/module_utils/test_migration_evidence.py` (`test_contract_matrix`, the same assertion against the mirror)

- [ ] **Step 1: Write the failing test.** Replace `test_contract_matrix_is_the_pinned_six_minors`
  and give the collection's `test_contract_matrix` the same two assertions:

```python
def test_contract_matrix_is_the_five_accepted_minors():
    assert list(ACM_MINOR_CONTRACTS.items()) == [
        ("2.14", "legacy_2_12_2_16"),
        ("2.15", "legacy_2_12_2_16"),
        ("2.16", "legacy_2_12_2_16"),
        ("2.17", "active_2_17"),
        ("5.0", "active_2_17"),
    ]
    assert PINNED_CONTROLLER_SHAS == {
        "2.14": "f424f4229a1ad8d53de07ca699d09cc6c1f339cc",
        "2.15": "7359da0b03282cd16da6a0ffb5a9d583a08e9e65",
        "2.16": "7605595e002b86d0fa50afe3390b302269205254",
        "2.17": "0538731187d36fd7d033515600a9674039a0c559",
        "5.0": "a92dcaa6803cf9a05f97390b371145c7dc19b1ab",
    }
```

- [ ] **Step 2:** Run `$ROOT tests/test_migration_evidence.py -k five_accepted`. Expected: FAIL on
  the six-key table.
- [ ] **Step 3:** Edit both tables in place (same lines, same order of statements, so #429's
  neighbouring addition rebases cleanly) and `ACM_CONTRACT_MINORS`. Update the comments: the
  matrix is the 2026-12-01 amendment §3; contract names are historical identifiers (2.14–2.16, and
  2.17 with 5.0); "only on 2.17" becomes "only on the `active_2_17` lanes". In the two
  child-evidence files add one header sentence: `U<lane>` citations refer to the August pins;
  2.12 and 2.13 citations are historical (§3 rule 6). No behaviour changes in those files.
- [ ] **Step 4:** Run `$ROOT tests/test_migration_evidence.py tests/test_preflight_acm_minor_parity.py tests/test_scripts_integration.py`.
  Expected: the new test and both parity files pass. `tests/test_migration_evidence.py::test_vector[contract-2.12]`,
  `[contract-2.13]` and the parity file's lane-table tests fail until Task 6 regenerates the vectors;
  17 cases in `tests/test_preflight_acm_minor_contract.py` fail until Task 7. Tasks 5–7 are one
  commit group; do not push between them.
- [ ] **Step 5: Commit** `feat(evidence): accept ACM 2.14-2.17 and 5.0, re-pin the controller contracts (#422)`

### Task 6: Shared vectors on the five lanes and the new pins

**Files:**
- Modify: `tests/fixtures/r4_04_migration_evidence_vectors_gen.py`, regenerate `tests/fixtures/r4_04_migration_evidence_vectors.json`
- Create: `docs/plans/<date>-r4-04-acm-contract-matrix-2-0-source-line-map.md`
- Test: `tests/test_migration_evidence_parity.py`

- [ ] **Step 1: Write the failing test** (criterion 46), in `tests/test_migration_evidence_parity.py`:

```python
def test_every_lane_of_a_contract_runs_the_same_vectors():
    members = {}
    for minor, lane in FIXTURE["lanes"].items():
        members.setdefault(lane["controller_contract"], set()).add(minor)
    assert members == {"legacy_2_12_2_16": {"2.14", "2.15", "2.16"}, "active_2_17": {"2.17", "5.0"}}
    for case in FIXTURE["cases"]:
        if case["id"].startswith("contract-") and not case["id"].startswith("contract-unknown-"):
            continue                                   # one case per lane by construction
        lanes = set(case["lanes"])
        for contract_lanes in members.values():
            assert not (lanes & contract_lanes) or contract_lanes <= lanes, case["id"]
```

- [ ] **Step 2:** Run it. Expected: FAIL on the `members` assertion.
- [ ] **Step 3: Build the line map.** For each of the 79 surviving `(lane, file, range)` entries of
  `TOKENS`, `LATEST`, `SORT`, `CORRELATED`, `TIMESTAMP` and the 17 `REF_TABLES` kinds (`active`,
  `cohort`, `hive`, `ignore_missing`, `index`, `legacy_active`, `name`, `one_shot_types`, `only_mc`,
  `owner`, `phases`, `shortcut`, `status`, `substitute`, `sync_branch`, `variant_requests`,
  `variant_substring`): read the cited lines at the August pin, find the same text at the lane's new
  pin, record old range and new range. A range whose text is not found unchanged exactly once is not
  guessed: record the enclosing declaration and stop for the operator (the spec expects this only
  inside `processRetrieveRestoreDetails`, `setOptionalProperties` and `initVeleroRestores`). For
  5.0, check each 2.17 new range for identical text at `a92dcaa6` (16 entries; the spec says the
  line numbers are shared). Cross-check against the one translation the spec gives:
  `restore_controller.go:554-566` becomes `571-583` (2.14.7, 2.15.9) and `573-585` (2.16.7). This
  is a text-identity lookup, not a new source review (open point 1). Write the 95 rows to the
  line-map document with the retrieval date and the `gh api` command that reproduces one row.
- [ ] **Step 4: Edit the generator.**
  - `ALL = ["2.14", "2.15", "2.16", "2.17", "5.0"]`, `LEGACY = ALL[:3]`, `V17 = ["2.17", "5.0"]`
    defined beside `LEGACY` (it is used at `:521` before its current definition at `:948`); `C17`
    uses `V17`. The names stay; a comment says `V17` is the `active_2_17` lane set.
  - `LANES`: the five rows of Global Constraints.
  - Every per-lane table: drop the `"2.12"` and `"2.13"` keys (32 lines), set the new ranges, add
    `"5.0"` wherever `"2.17"` has an entry. The `for lane in (...)` loops at `:962-975` follow.
  - Contract cases: the per-lane loop is unchanged. Unknown cases become `("future", "2.18")`,
    `("next-major", "5.1")`, `("older", "2.11")`, `("dropped-2.12", "2.12")`,
    `("dropped-2.13", "2.13")`, `("patch-level", "2.14.3")`, `("empty", "")`, `("float", 2.14)`,
    `("null", None)`.
  - Comments that say "U2.12-2.16" in the generator stay (§3 rule 6).
- [ ] **Step 5: Regenerate and run.**

Run: `uv run --quiet --no-project python tests/fixtures/r4_04_migration_evidence_vectors_gen.py > tests/fixtures/r4_04_migration_evidence_vectors.json`
then `$ROOT tests/test_migration_evidence.py tests/test_migration_evidence_parity.py -n 4` and the
collection unit lane, which also reads the vectors
(`PYTHONPATH=. $COL ansible_collections/tomazb/acm_switchover/tests/unit -n 4`).
Expected: PASS, 1183 cases (1181 − 2 lane cases + 1 lane case + 3 unknown cases), header `lanes`
equal to both tables, no source reference with a `2.12` or `2.13` prefix
(`grep -c '"2\.1[23]:' tests/fixtures/r4_04_migration_evidence_vectors.json` prints `0`).

- [ ] **Step 6: Commit** `test(vectors): five lanes on the 2026-12-01 pins, with the source line map (#422)`

### Task 7: Tests and fixtures that name a minor

**Files:** `tests/test_preflight_acm_minor_contract.py`, `tests/test_preflight_acm_minor_parity.py`,
`tests/test_activation_transaction_parity.py:317`; collection
`tests/unit/test_preflight_acm_minor_contract.py`, `tests/integration/test_acm_minor_contract_gate_runtime.py`,
`tests/integration/test_preflight_role.py:680,722-726`, `tests/integration/test_restore_only_extra_vars_runtime.py:168,174`,
`tests/integration/test_activation_transaction_runtime.py:380,539,631`,
`tests/integration/fixtures/preflight/version_mismatch.yml:38`, `tests/integration/test_switchover_roles.py:108`

- [ ] **Step 1: Change the expectations first.** One rule for every file: `5.0.1` is an accepted
  version on `active_2_17`; the refused examples are `5.1.0` (future), `2.13.7` and `2.12.9`
  (dropped) and `2.11.3` (older).
  - Python `REFUSED` gains `pytest.param("5.1.0", id="acm-5.1")`, `"2.12.9"`, `"2.13.7"`; the
    accepted table of `test_a_pinned_minor_passes_with_its_contract` gains `("5.0.1", "active_2_17")`
    and `("5.0", "active_2_17")`. The 17 cases that used `5.0.1` as the refusal (measured: lines 62,
    113, 130, 141–143, 163, 237, 249, 273, 360, 380, 416, 452–453, 536–551) switch to `5.1.0`.
  - Collection unit and integration files: the same substitution at the lines listed above; add
    `2.12.x`/`2.13.x` refused cases beside the existing `2.11.3` ones at preflight and at the
    primary-preparation and activation gates (criterion 44).
  - `tests/test_preflight_acm_minor_parity.py`: `VERSIONS` gains `"5.1.0"`, `"2.13.7"`, `" 5.0.1 "`
    and `"5.0.0-rc1"` (Review Focus 5); the three surfaces must return the same verdict for each.
  - Fixtures frozen on a dropped minor move to an accepted legacy minor:
    `FakeMigrationHub(version="2.13.4")` and the `_run_whole_role` default become `"2.14.3"`;
    `version_mismatch.yml` `2.13.7` becomes `2.15.2` (still a mismatch with its peer).
  - Lane coverage: `LANES` in `tests/test_activation_transaction_parity.py` gains
    `pytest.param("5.0.1", id="5.0")`; the collection's
    `test_completion_evidence_is_recorded_with_completed_at` gains `"5.0.1"`.
  - Journal cases, both form factors: extend Task 1's and Task 3's parametrized tests with journals
    whose `restore.acm_minor` is `"2.12"` and `"2.13"` (refused, `restore.acm_minor is invalid`), and
    with a 2.17 journal (`journal-passive-patch-pre-patch-null-generation-2.17`) against a `5.0.1`
    destination (`(controller_lane_changed)`). Add a freeze test per form factor: a fresh activation
    on `5.0.1` journals `acm_minor: "5.0"` and `controller_contract: "active_2_17"`.
- [ ] **Step 2:** Run the files. Expected before Task 5's table: the new accepted cases fail. With
  Tasks 5 and 6 in the tree: all pass.

Run: `$ROOT tests/test_preflight_acm_minor_contract.py tests/test_preflight_acm_minor_parity.py tests/test_activation_transaction_parity.py tests/test_activation_evidence.py -n 4`
and `PYTHONPATH=. $COL ansible_collections/tomazb/acm_switchover/tests/unit/test_preflight_acm_minor_contract.py ansible_collections/tomazb/acm_switchover/tests/integration/test_acm_minor_contract_gate_runtime.py ansible_collections/tomazb/acm_switchover/tests/integration/test_preflight_role.py ansible_collections/tomazb/acm_switchover/tests/integration/test_restore_only_extra_vars_runtime.py ansible_collections/tomazb/acm_switchover/tests/integration/test_activation_transaction_runtime.py ansible_collections/tomazb/acm_switchover/tests/integration/test_switchover_roles.py -n 4`

A scratch run with the new table applied measured the table-caused failures this step repairs:
root, 17 cases in `tests/test_preflight_acm_minor_contract.py`; collection, 3 in
`tests/unit/test_preflight_acm_minor_contract.py`, 6 in `test_acm_minor_contract_gate_runtime.py`,
5 in `test_activation_transaction_runtime.py` (the `2.13.4` fixtures) and 1 in
`test_restore_only_extra_vars_runtime.py`. `test_preflight_role.py` and
`test_journal_rescue_runtime.py` could not be measured there (the scratch copy broke their fixture
paths); run them in the checkout and treat any failure that names a minor as part of this step.

- [ ] **Step 3:** If the parity vectors disagree on `" 5.0.1 "` or `"5.0.0-rc1"`, stop: that is a
  pre-existing divergence between the three parsers, to be reported, not papered over in this slice.
- [ ] **Step 4: Commit** `test: move the accepted and refused ACM examples to the 2.0 set (#422)`

### Task 8: Shipped documents and changelog

**Files and exact edits** (line numbers at `5d47f42f`):

- collection `docs/compatibility.md`: new section "ACM, MCE and OpenShift" before "Change process"
  (`:325`), using the three existing tiers. One table row per accepted minor, tier
  **Upstream-compatible, not repository-tested**, evidence column "controller contract fixture-tested
  against pinned source (shared vectors, both form factors); not lab-validated (#424)", with the pin
  and its z-stream. Below it: the identical-version rule, pins dated 2026-12-01, the 2.14.2 floor
  with its reason, the §3 rule 7 residual risk, and that contract names are historical identifiers.
  `tests/unit/test_compatibility_contract.py` must still pass.
- `README.md`: Prerequisites (`:134-141`) gains the supported set from §8; `:310` "for example 2.11
  or 5.0" becomes "for example 2.13 or 5.1".
- `docs/operations/usage.md`: `:27-28` the same example fix; `:666` "ACM 2.12–2.16" becomes
  "2.14–2.16"; `:802` "On ACM 2.12–2.14" becomes "On ACM 2.14"; Migration Evidence gains the
  dropped-minor sentence beside Task 4's recovery text.
- `docs/reference/validation-rules.md:260-261,269`: the key list and the refused examples.
- `scripts/README.md:214-226,315`: the accepted list and the example; `:129-150` sample output
  "ACM 2.12.7" becomes an accepted version; `:1154` "ACM 2.11+" becomes the supported set.
- collection `docs/coexistence.md:153`: the accepted set.
- Open point 6, recommended in this task: `deploy/acm-policies/README.md:65`,
  `deploy/helm/acm-switchover-rbac/README.md:24`, `docs/deployment/rbac-deployment.md:18` ("ACM
  2.11+" becomes "a supported ACM version" with a link to the compatibility section).
- `CHANGELOG.md` `[Unreleased]`: one entry marked **Breaking**, with the content of §7.4 minus the
  module sentence (slice C owns it). Open point 5 covers earlier `[Unreleased]` lines `:17`, `:92`,
  `:215`, `:560`.

- [ ] **Step 1:** Make the edits above.
- [ ] **Step 2:** Run `$ROOT tests/test_documentation_guardrails.py` and
  `PYTHONPATH=. $COL ansible_collections/tomazb/acm_switchover/tests/unit/test_compatibility_contract.py`.
  Expected: PASS.
- [ ] **Step 3:** Run
  `grep -rnE "2\.1[123](\.[0-9x]+)?\b" README.md docs/operations docs/reference scripts/README.md deploy ansible_collections/tomazb/acm_switchover/docs ansible_collections/tomazb/acm_switchover/README.md`.
  Expected: only refusal examples, the "no longer supported" statements, the two contract names and
  slice C's lines remain; list each remaining hit in the pull request body.
- [ ] **Step 4:** Run the slice gates. **Step 5: Commit** `docs: state the ACM 2.0 support set and its evidence tier (#422)`

---

## Slice C: remove the BackupSchedule delete-to-pause path

### Task 9: Python refuses instead of deleting

**Files:**
- Modify: `modules/backup_schedule.py:72-155`, `modules/primary_prep.py:170-237`
- Test: `tests/test_primary_prep.py:812,900-925`, `tests/test_backup_schedule.py:121-180`

**Interfaces:**
- Unchanged: `acm_supports_backup_schedule_pause(acm_version: str) -> bool` (name and behaviour;
  #423 adds fixtures for it).
- Produces: `require_backup_schedule_pause_support(acm_version: str) -> None` in
  `modules/backup_schedule.py`. It raises `SwitchoverError` for an unparseable version (the
  existing message) and for a version below 2.12:
  `"ACM {acm_version} has no BackupSchedule spec.paused support and is not a supported version; refusing to change BackupSchedules."`

- [ ] **Step 1: Write the failing tests**

```python
# tests/test_backup_schedule.py: replaces test_unpause_schedule_acm_211 and the two False rows
@pytest.mark.parametrize("acm_version", ["2.11.0", "2.11.5", "2.10.0"])
@pytest.mark.parametrize("schedules", [[], [{"metadata": {"name": "s"}, "spec": {"paused": True}}]], ids=["none", "paused"])
def test_a_version_without_spec_paused_refuses_before_any_backup_schedule_write(
    schedule_manager, mock_kube_client, mock_state_manager, acm_version, schedules
):
    mock_kube_client.list_custom_resources_strict.return_value = _strict(schedules)
    mock_state_manager._get_config.return_value = {"metadata": {"name": "saved"}, "spec": {}}

    with pytest.raises(SwitchoverError, match="no BackupSchedule spec.paused support"):
        schedule_manager.ensure_enabled(acm_version)

    mock_kube_client.patch_custom_resource.assert_not_called()
    mock_kube_client.create_custom_resource.assert_not_called()
```

`tests/test_primary_prep.py`: `test_pause_backup_schedule_acm_211_delete_targets_backup_schedule`
becomes `test_pause_backup_schedule_refuses_a_version_without_spec_paused`: `SwitchoverError`,
`delete_custom_resource` and `patch_custom_resource` not called, no saved schedule recorded. The
`2.11.5` and `2.10.0` rows of `test_pause_version_handling` move into it. The saved-schedule
recreate tests stay as they are.

- [ ] **Step 2:** Run both files with `-k "spec_paused or refuses"`. Expected: FAIL (the 2.11
  schedule is deleted; `ensure_enabled` returns or creates).
- [ ] **Step 3: Implement.** `PrimaryPreparation._pause_backup_schedule` and
  `BackupScheduleManager.ensure_enabled` call `require_backup_schedule_pause_support` as their first
  statement (open point 4), then lose their `else:` branches; the `delete_custom_resource` call and
  an unused `DELETE_REQUEST_TIMEOUT` import go with them.
- [ ] **Step 4:** Run `$ROOT tests/test_primary_prep.py tests/test_backup_schedule.py tests/test_finalization.py tests/test_finalization_backup_strict.py -n 4`. Expected: PASS.
- [ ] **Step 5: Commit** `refactor(backup-schedule): refuse a version without spec.paused instead of deleting (#422)`

### Task 10: Collection module and role lose the delete plan

**Files:**
- Modify: `ansible_collections/tomazb/acm_switchover/plugins/modules/acm_backup_schedule.py:35-38,71-77,110-112,159-160`, `roles/primary_prep/tasks/pause_backups.yml:41,72-122,130`
- Test: collection `tests/unit/plugins/modules/test_acm_backup_schedule.py:53-54,95,141-148`, `tests/unit/test_backup_schedule_persistence.py:42-90`, `tests/unit/test_validate_mode_preview_contract.py:304`

**Interfaces:**
- `backup_schedule_pause_mode(acm_version: str) -> str` keeps its name and returns only `"pause"`.
  It raises `ValueError("ACM {acm_version} has no BackupSchedule spec.paused support and is not a supported version; no BackupSchedule operation is planned.")`
  for `(major, minor) < (2, 12)`. `build_backup_schedule_operation` keeps the `mode` key (always
  `"pause"`) and never returns `action: delete`.

- [ ] **Step 1: Write the failing tests** (Review Focus 5):

```python
@pytest.mark.parametrize("intent", ["pause", "enable"])
@pytest.mark.parametrize("acm_version", ["2.11.0", "2.11.9", "2.10.4"])
def test_a_version_below_2_12_fails_with_no_plan(intent, acm_version):
    with pytest.raises(ValueError, match="no BackupSchedule spec.paused support"):
        build_backup_schedule_operation(acm_version, intent, [{"metadata": {"name": "s"}, "spec": {}}], {"spec": {}})


def test_no_operation_ever_plans_a_delete():
    for version in ("2.12.0", "2.14.2", "2.17.4", "5.0.1"):
        for intent in ("pause", "enable"):
            operation = build_backup_schedule_operation(version, intent, [{"metadata": {"name": "s"}, "spec": {}}])
            assert operation["action"] in {"none", "patch"} and operation["mode"] == "pause"
```

Add a module-level case in the same file's `main()` tests: `acm_version: "2.11.0"` fails the module
with that message and returns no `operation`. In `test_backup_schedule_persistence.py`, replace the
three delete-block tests with one that asserts `pause_backups.yml` holds no task with
`state: absent` and no `rescue`. Remove the "Delete BackupSchedule resource for ACM 2.11 pause"
entry from the mutating-task list in `test_validate_mode_preview_contract.py:304`.

- [ ] **Step 2:** Run the three files. Expected: FAIL (`delete` is planned; the block exists).
- [ ] **Step 3: Implement.** Module: the function above; remove the `mode == "delete"` branch;
  `DOCUMENTATION` and `RETURN` lose `C(delete)` and "(ACM <= 2.11 pause)", `mode` reads "Always
  C(pause)", `saved_schedule` reads "the body saved at primary preparation, recreated on a hub
  without a BackupSchedule". Role: delete lines 72–122, rename the task at `:41` to "Persist
  reusable BackupSchedule body before pause", drop the `_backup_delete_results` operand at `:130`.
- [ ] **Step 4:** Run `PYTHONPATH=. $COL ansible_collections/tomazb/acm_switchover/tests/unit -n 4`
  and `ansible_collections/tomazb/acm_switchover/tests/integration/test_acm_minor_contract_gate_runtime.py`,
  `test_switchover_roles.py`. Expected: PASS.
- [ ] **Step 5: Commit** `refactor(collection): acm_backup_schedule no longer plans a delete (#422)`

### Task 11: Parity properties, parity text and changelog

**Files:** `tests/properties/test_backup_schedule_properties.py:346-402`,
`docs/testing/property-based-testing-spec.md` (Suite 5, `:417-448`),
`docs/testing/property-based-testing.md:170`, `docs/ansible-collection/behavior-map.md:128-129`,
`docs/ansible-collection/parity-matrix.md:71`, `README.md:317`, `docs/operations/usage.md:1102-1124`,
`CHANGELOG.md`

- [ ] **Step 1: Change the properties first.**
  `test_collection_version_parser_and_threshold_use_independent_oracle`: the oracle says "pause"
  when `_expected_pause_support(components)` and `ValueError` otherwise.
  `test_parseable_version_decisions_agree_across_form_factors` becomes: Python
  `require_backup_schedule_pause_support` raises `SwitchoverError` exactly when the collection's
  `backup_schedule_pause_mode` raises `ValueError`; otherwise the collection returns `"pause"`. Keep
  the `2.11`, `2.11.999`, `2.12` and `2.12.0` examples; add `5.0.1`.
- [ ] **Step 2:** Run `$ROOT tests/properties/test_backup_schedule_properties.py`. Expected: PASS
  with Tasks 9 and 10 in the tree (FAIL without them).
- [ ] **Step 3: Documents.** PBT spec and guide: `False ↔ "delete"` becomes "both refuse".
  `behavior-map.md`: drop "ACM 2.11 BackupSchedule delete semantics" from "ACM Version Gates to
  Preserve". Parity-matrix row for the property test: "version-threshold refusals". `README.md:317`:
  the primary-preparation bullet without "ACM 2.11 vs 2.12+". `usage.md`: remove "Scenario 4:
  Different ACM Versions (2.11 vs 2.12+)"; it is the last scenario, so nothing is renumbered. `CHANGELOG.md`: a **Breaking**
  line: the `acm_backup_schedule` module no longer returns `action: delete` or `mode: delete`, and
  fails for a version below 2.12; the CLI no longer deletes a BackupSchedule to pause it.
- [ ] **Step 4:** Run the slice gates. **Step 5: Commit** `docs,test: parity text for the removed delete-to-pause path (#422)`

---

## Verification gates

Run before each slice's pull request, from the repository root, and paste the tail of each output
into the pull request body (`AGENTS.md` Verification Matrix; all three slices are dual-supported
parity work).

- [ ] Root: `$ROOT tests/ --ignore=tests/release --ignore=tests/ansible_engine --ignore=tests/e2e -m "not e2e" -n 4 --dist worksteal`.
  Known environment failures on this host at `5d47f42f`, unrelated to this work, to be confirmed
  again at base before blaming the change: `tests/test_ci_guardrails.py::test_serial_lane_guards_leave_serial_and_unguarded_runs_alone` (2)
  and `tests/test_runner_tempdirs.py::test_passing_e2e_manifest_survives_ordinary_runner`.
- [ ] Engine parity: `$COL tests/ansible_engine -rs`. Release helpers: `$ROOT tests/release`.
- [ ] Collection: `PYTHONPATH=. $COL ansible_collections/tomazb/acm_switchover/tests/unit -n 4`,
  then `tests/integration -n 4`, then `tests/scenario`.
- [ ] Playbook syntax loop and `ansible-galaxy collection build`, as in `docs/development/testing.md`.
- [ ] Formatting gates (`black`, `isort`, `flake8`, `shellcheck scripts/constants.sh`), then
  `graphify update .`.
- [ ] Slice B only: the vector byte-equality test, and the `grep` of Task 6 step 5 and Task 8 step 3.
- [ ] Simplification gate and pull request creation gate of `AGENTS.md`; base `ansible`.

## Deferred protected edits (listed, not made)

Operator decision 7 defers these to a dedicated pull request under the protected-file policy. Until
it merges, criterion 48 excepts them.

- `docs/ACM_SWITCHOVER_RUNBOOK.md`: `:1` title "ACM 2.11+ Switchover Runbook" becomes the supported
  set; `:329` "For ACM 2.12+:" heading dropped, its steps kept; `:343` "For ACM 2.11:" section
  removed; `:664-665` and `:883`, `:898`, `:918` 2.11 alternatives removed; `:766` the 2.12
  Observatorium note reworded without a dropped minor; `:1346-1358` documentation links to 2.11 and
  2.12 replaced by 2.14+ and 5.0 links. Add the 2.14.2 floor and the §4.2 rule 6 recovery.
- `.claude/skills/operations/pause-backups.skill.md` `:3`, `:22-23`, `:27`, `:64`, `:156`;
  `enable-backups.skill.md` `:20-21`, `:25`, `:64`, `:99`; `rollback.skill.md` `:121`, `:133`;
  `.claude/skills/troubleshooting/restore-stuck.skill.md` `:274`, `:276`;
  `grafana-no-data.skill.md` `:252`: every 2.11 branch and delete instruction removed, versions
  restated as the supported set.
- Travelling with that pull request, not protected: `docs/ACM_SWITCHOVER_RUNBOOK_TLDR.md:35,41` and
  `.github/prompts/plan-claudeSkillsFromRunbook.prompt.md:11`.

## Evidence to record in the repository

The spec and the issue comments are the review evidence. One part of it is not in the repository
and not on this host: the per-lane line map of the legacy and 5.0 reviews (the comments refer to
files kept "with the 2.0 release evidence"). Task 6 needs it, and criterion 46 makes the vectors
cite the new pins. Record it as `docs/plans/<date>-r4-04-acm-contract-matrix-2-0-source-line-map.md`:
95 rows (lane, file, August range, new range), the pins, the retrieval date, the method (identical
text at both commits) and one reproducing command. The generator's header comment links to it.
Nothing else needs recording: manifest-list digests and review links are already in the spec.

## Sibling work

- **#429 (Velero 1.18 Backup phases)** will record the reviewed Velero version beside
  `PINNED_CONTROLLER_SHAS`, so it touches `lib/migration_evidence.py:34-54` and its mirror, and
  probably `tests/test_migration_evidence.py`, `test_shared_constants_are_equal` and the new
  `compatibility.md` section. Task 5 edits the two literals in place and adds no new constant, so
  the second to land rebases a ten-line hunk. The §8 qualifier about OADP 1.6 hubs is #429's text;
  Task 8 does not write it.
- **#423 (2.0 fixtures)** adds `5.0.1` fixtures for `acm_supports_backup_schedule_pause`, the
  collection pause-mode choice and `is_acm_214_or_higher`. Tasks 9–11 keep those three names and
  edit the same three test files; slice C and #423 conflict textually, not semantically.
- **#427** edits the README "Python 3.10+" line beside Prerequisites. **#424** owns
  `docs/development/e2e-testing.md` (lab on 2.12.7); not touched here.

## Open points for the operator

1. **Source of the line map.** The spec says to rebase the ranges "with the review's line map" but
   gives one row. Recommendation: derive the 95 ranges by identical text at the pinned commits (all
   five exist upstream; checked 2026-12-06) and commit them as described above. If the review's own
   map exists, attach it to #422 and Task 6 cross-checks against it instead.
2. **One pull request or three.** Recommendation: three (A, B, C), for the reasons in "Scope check".
3. **Previews.** The spec does not say whether the early check runs in previews. Recommendation:
   follow each phase's existing preview contract. Activation: every mode. Post-activation: Python in
   every mode with a journal, collection in `validate`, check mode and `execute` (its `dry_run`
   already reads nothing). Finalization: executing runs only, in both form factors, because both
   previews are documented as reading nothing.
4. **Where the below-2.12 refusal sits in Python.** Criterion 47 says "before any BackupSchedule
   write"; the collection decides the mode before anything else. Recommendation: first statement of
   `_pause_backup_schedule` and `ensure_enabled`. Consequence to accept: an unparseable recorded
   version is then refused before the BackupSchedule read, where today it is refused only when a
   patch is needed. The alternative (refuse only where the old branch stood) lets a hub below 2.12
   receive the saved-schedule create.
5. **Earlier `[Unreleased]` changelog lines** that name old ranges or 5.0 as refused
   (`CHANGELOG.md:17,92,215,560`). Recommendation: correct them in place in Task 8; they are
   unreleased and would ship false in the 2.0 notes.
6. **Documents outside the spec's list** that advertise "ACM 2.11+" (`deploy/acm-policies/README.md:65`,
   `deploy/helm/acm-switchover-rbac/README.md:24`, `docs/deployment/rbac-deployment.md:18`).
   Recommendation: fix in Task 8; criterion 48 says "advertises no 2.11–2.13 path".

## What no longer matches the code

- The spec's line references are stale (base moved 155 commits). The plan's are current.
- The spec says the Python CLI refuses an invalid journal after the auto-import write; that is
  still true at `5d47f42f` for every incompatible journal, valid or not (Task 1 step 2).
- #435 shipped documents and tests that use 5.0 as the refused example (`README.md:310`,
  `usage.md:27`, `validation-rules.md:269`, `scripts/README.md:315`, `CHANGELOG.md:17`).
- `usage.md:802` ("On ACM 2.12–2.14", from #443) is not in the spec's list.
- `scripts/README.md`'s 2.11 sample output is already gone; a 2.12.7 sample remains.
- The issue body's "Current state" cites `6750b137` and the six-lane table.

## Rough size

Slice A: 7 source files (1 new), 13 test files, about 20 new tests and 56 fixture repairs.
Slice B: 7 source files, 2 generated or generator files, 12 test files, about 10 documents, 1 new
evidence document; the JSON diff is about 1,200 lines. Slice C: 4 source files, 6 test files, 8
documents.

## Self-review

- Spec coverage: §3 → Tasks 5, 6; §4.2 rules 1–2 → Tasks 1–3, 7; rules 3–5 → Task 7; rules 6–7 →
  Tasks 4, 8; §4.3 → Global Constraints (no task: nothing changes); §5.2 → Tasks 9–11; §6 → Tasks
  5, 7; §7.3 → Tasks 4, 8, 11 and "Deferred protected edits"; §7.4 → Tasks 4, 8, 11; criteria 43–48
  → Tasks 5/6, 7, 1–3, 6, 9–10, 8.
- Review Focus: each of the five lines names its tasks and has a test there.
- Names used across tasks: `_require_compatible_journal`, `require_journaled_controller_contract`,
  `require_journaled_controller_lane.yml`, `require_backup_schedule_pause_support`,
  `backup_schedule_pause_mode`, `_vector_journal`.
