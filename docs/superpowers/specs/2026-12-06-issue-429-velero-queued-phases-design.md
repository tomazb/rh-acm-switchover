# Velero 1.18 Backup phases `Queued` and `ReadyToStart`

Approved by the operator on 2026-12-06.
Governing issue [#429](https://github.com/tomazb/rh-acm-switchover/issues/429)
(2.0 milestone, tracker #419 Workstream C).

Decisions taken, as recommended: 1A (one in-flight set everywhere), 2A (the shared fixture
`tests/fixtures/velero_backup_phases.json` records the reviewed Velero version;
`PINNED_CONTROLLER_SHAS` is not touched), 3A (the three protected passages are not edited;
their locations and proposed text go into the pull request body for #422's protected-file
pull request), 4A (no change to the stuck-in-`Queued` refusal) and 5A (an empty phase stays
refused; the orchestrator files a separate issue).

## Scope

Every place that decides something from a Velero **Backup** phase, in the Python CLI,
the Ansible collection and the Bash validators, with their tests and operator documents.
Velero Restore phases and the activation path are outside it.

The branch `fix/429-velero-queued-phases` starts at head, base and merge base
`5d47f42fbca2b61c1eb063fec9873777012d405b` (`origin/ansible`, fetched 2026-12-06). The
tree was clean and the protected-file diff empty.

The issue was verified at `6750b137`. Rechecked at `5d47f42f`, it needs these corrections:

- **Moved lines.** Bash preflight is `scripts/preflight-check.sh:310,322` (issue: 291,
  303); Bash postflight `scripts/postflight-check.sh:409,428` (369, 388); Python
  preflight `modules/preflight/backup_validators.py:136,223` (135, 222). The continuity
  lines (Python 115 and 156, collection 96) have not moved.
- **Collection preflight is missing.**
  `roles/preflight/tasks/validate_backups/progress.yml` compares against `InProgress` in
  six expressions (lines 7, 26, 62 for the primary hub; 99, 118, 154 for the restore-only
  target) and names it in two messages.
- **Candidate selection differs.** Only Python filters candidates by phase. The collection
  takes the newest post-enable ACM-owned Backup whatever its phase (the difference
  recorded in `docs/ansible-collection/behavior-map.md`), so it refuses whenever that
  Backup is seen queued. Python refuses only when it selected the Backup as `New`, or
  already holds its name, and then sees it queued.
- **Preflight and postflight are understated.** When the latest Backup is queued, Python
  and collection preflight fail critically with "in unexpected state" and Bash postflight
  fails. That is fail-closed, but a false refusal.
- **Also missing:** `tests/e2e/orchestrator.py:582` (the soak stability wait that the #424
  live runs use), and three protected passages (decision 3).

Upstream facts, read on 2026-12-06 from public source. Nothing was run against a hub.

- `vmware-tanzu/velero` `pkg/apis/velero/v1/backup_types.go` at tag `v1.18.4` (commit
  `4ee1e79a7aed367fd9b767b8219ec65bd0c96892`, file sha256
  `8831d8eb3d74701a82e76b63b58c14a6426d44d0c9d11a3c70ec49846a4bac99`) has thirteen Backup
  phases. The file is byte-identical at `v1.18.0` (`6adcf06b`) and at the head of
  `openshift/velero` branch `oadp-1.6` (`6ec33ac9`). At `v1.17.2` (`7013a409`) `Queued`
  and `ReadyToStart` do not exist. Restore phases at `v1.18.4` have neither.
- At `v1.18.4` the queue controller moves an empty or `New` phase to `Queued`, then to
  `ReadyToStart`. The backup controller handles only `ReadyToStart` and sets `InProgress`
  or `FailedValidation`. `--concurrent-backups` defaults to 1.
- A Backup created by a Velero schedule has an **empty** phase until a controller acts.
  The controllers read here treat `""` and `New` alike and never write `New`. See
  decision 5.
- Not confirmed here: that the shipped OADP 1.6.2 image is built from that branch. That
  rests on the source review named in the issue; its evidence is not in this repository.

## Intent and why

On OADP 1.6 (per the issue: every ACM 5.0 hub, and ACM 2.17 on OpenShift 4.22) each Backup
waits in `Queued` and `ReadyToStart` before it runs. ACM's schedules fire together and
Velero runs one Backup at a time by default, so queued Backups are the normal state just
after a schedule tick (inferred from source, not observed). Today a healthy switchover can
stop at finalization, and preflight and postflight can report a failure that is not one.

The fix teaches all three form factors that these phases mean "not finished yet, can still
succeed", and nothing more.

## Goals, non-goals, anti-goals

Goals:

- Finalization in both form factors follows a Backup through `New`, `Queued`,
  `ReadyToStart`, `InProgress` to `Completed`.
- Preflight (Python, collection, Bash) waits for queued Backups as it waits for running
  ones. Bash postflight warns about them and does not fail.
- Any phase outside the allowlist still refuses at once.
- One definition of the in-flight phases per form factor, a test that fails when they
  drift, and a record of the reviewed Velero version.

Non-goals:

- Restore phases and activation evidence (`lib/migration_evidence.py` mirrors the
  controller's own choice).
- Which Backup each form factor selects, timeouts, poll intervals, age limits (#375) and
  reason codes.
- Detecting the Velero version at run time, and live proof (#424).

Anti-goals:

- A queued, failed or unknown-phase Backup counting as proof.
- A wait without a bound.
- A fix in one form factor only, or product code that reads a test fixture.

## Constraints

- The form factors mirror each other and never import each other. Shared constants live
  in `lib/constants.py` and the collection's `plugins/module_utils/constants.py`, held
  equal by parity tests (`AGENTS.md`, constants ownership).
- The phase list is an allowlist. Product code never lists the refused phases.
- No new setting, timeout, reason code, state field or checkpoint field. No RBAC change:
  the same resources and verbs are read.
- A kubectl JSONPath filter takes one comparison and has no "or" (`client-go`
  `util/jsonpath/parser.go`, `parseFilter`). The Bash check must list name and phase and
  choose in the shell. Both scripts already require `jq`.
- Root tests run without `ansible`. A root parity test may import the collection's
  `module_utils`, as `tests/test_backup_continuity_parity.py` does.
- Protected files are not edited. The Bash validators ship in 2.0 and are fixed here,
  though 3.0 removes them (#557, #565).

## Approaches

1. **Add the two literals at each site.** Sixteen comparisons in seven files. It is the
   smallest diff in Python. In Bash it is not "one more literal" (no "or" in the filter),
   and six Jinja expressions would each grow a hand-written list. Nothing would hold the
   sites together. That is how this defect arose: the last phase fix (`a2cc8f03`,
   `WaitingForPluginOperations`) changed the two continuity modules only, and the issue
   itself missed the collection preflight role.
2. **One named in-flight set per form factor, mirrored, with a parity test.**
   `VELERO_BACKUP_IN_FLIGHT_PHASES` in `lib/constants.py`, in the collection's
   `constants.py` and, as a space-separated list, in `scripts/constants.sh`. Continuity
   accepts that set plus `Completed`; preflight and postflight wait or warn on the set.
   The collection role receives the list once, and a static test compares it, parsed from
   the YAML, with the collection constant. A new upstream phase then costs one line per
   form factor, and the parity test refuses a partial edit.
3. **A classifier function per form factor**, with a collection filter plugin so role
   YAML can call it. It shares logic as well as data, but adds a plugin with its own
   documentation and tests, and ties preflight to the continuity module for what is a
   membership test.

**Recommendation: approach 2.** The repository already works this way.
`ACM_BACKUP_SCHEDULE_TYPES` and `ACM_BACKUP_NAME_RE` are mirrored constants held by
`tests/test_backup_continuity_parity.py`. `ACM_CONTRACT_MINORS` in `scripts/constants.sh`,
with `acm_version_has_contract` in `scripts/lib-common.sh`, is held against both Python
tables by `tests/test_preflight_acm_minor_parity.py`. Restore phases already have a named
tuple, `_VELERO_PENDING_PHASES`. Approach 3 is more machinery than the problem has.

Size: a small behaviour change spread over many sites. About a dozen product files and
roughly a hundred changed lines, with about three times that in tests.

## Decisions for the operator

Approving this document as written means 1A, 2A, 3A, 4A and 5A.

**1. How far the in-flight set reaches.** Today the sites disagree: continuity waits
through five phases, Python selection accepts three, preflight and postflight know
`InProgress` only.

- **A (recommended): one set everywhere.** `New`, `Queued`, `ReadyToStart`, `InProgress`,
  `WaitingForPluginOperations`, `Finalizing`. Beyond the issue's wording, preflight then
  also waits, and postflight warns, for `New`, `WaitingForPluginOperations` and
  `Finalizing`, where today they fail at once with "unexpected state". Python may also
  select a candidate first seen in `WaitingForPluginOperations` or `Finalizing`. No path
  can pass without `Completed`. The cost: a Backup stuck in one of those phases fails
  preflight after the ten-minute wait, not at once.
- **B: the issue to the letter.** Two named sets (continuity: the six; preflight and
  postflight: `Queued`, `ReadyToStart`, `InProgress`); Python selection gains only the
  two phases. A smaller change, with two lists kept apart for no stated reason.

**2. Where the reviewed Velero version is recorded.**

- **A (recommended):** a new shared fixture, `tests/fixtures/velero_backup_phases.json`,
  with the upstream repository, tag, commit, path and file hash and the class
  (`in_flight`, `completed` or `refused`) of each of the thirteen phases. Both form
  factors' tests and the parity test read it. A comment at each constant points to it, and
  `docs/operations/usage.md` names the phases and the version. It touches none of #422's
  files, so either change can land first.
- **B:** an entry beside `PINNED_CONTROLLER_SHAS` in `lib/migration_evidence.py` and its
  mirror. Closest to the issue's words, but that table is keyed by ACM minor while the
  Velero version follows OADP, and it is the hunk #422 rewrites: #429 would have to land
  after #422.
- **C:** a row in the ACM section #422 adds to the collection's `compatibility.md`, after
  #422 merges. It can follow A as a one-line pointer to the fixture.

**3. Protected documents.** Three passages name `InProgress` alone:
`docs/ACM_SWITCHOVER_RUNBOOK.md:187`,
`.claude/skills/operations/preflight-validation.skill.md:58` and
`.claude/skills/operations/pause-backups.skill.md:138-140`.

- **A (recommended):** leave them to the dedicated protected-file PR that #422's decision
  7 already plans, so runbook and skills change once. Until then the manual checklist
  under-reports on OADP 1.6.
- **B:** approve the edits now, as a separate commit in the #429 PR.

Proposed text either way, with the phase list of decision 1. Runbook line 187, and the
same list in place of `InProgress` on line 58 of the preflight skill:

```text
- [ ] Confirm no backups are still running (phase "New", "Queued", "ReadyToStart",
      "InProgress", "WaitingForPluginOperations" or "Finalizing")
```

Pause-backups skill, lines 138-140. A field selector takes one phase, so the command
changes. Whether the present field selector works on this resource was not checked.

```bash
oc get backup.velero.io -n open-cluster-management-backup --context <primary> \
  -o custom-columns=NAME:.metadata.name,PHASE:.status.phase
# Should show no Backup in one of the running phases
```

**4. What the operator sees when a Backup never leaves `Queued`.**

- **A (recommended): no change.** The existing bounds apply (second table below).
  Finalization ends with today's refusal, which names neither the Backup nor its phase,
  as it does today for a Backup stuck in `InProgress`.
- **B:** add the name and last phase to that refusal. That is a new operator-facing
  string in both form factors, and callers and tests match on the present text.

**5. A Backup that has no phase yet.** Both form factors refuse an empty phase
(`backup_not_completed`), and Python does not select such a Backup. The collection selects
the newest Backup whatever its phase, so it refuses one read before Velero writes a phase.
On Velero 1.18 that window is short. On 1.17 and earlier a Backup that waits its turn
appears to stay empty while earlier ones run. This is inferred from upstream source, not
observed, and nothing here tests or documents it.

- **A (recommended):** keep it out of #429, which must leave unknown phases refused. The
  operator files a separate issue; one `oc get` just after a schedule tick on a 1.17 hub,
  or the #424 runs, settles whether it is real.
- **B:** treat an empty phase as in flight here. That widens the allowlist the issue says
  to keep, and needs its own handling in Jinja and Bash.

## Behaviour in detail

"In-flight set" means decision 1A. Under 1B, rows 3, 6, 8 and 9 use the three-phase set,
and rows 2 and 10 gain the two phases only.

| # | Site | Lists today | Used for | `Queued` / `ReadyToStart` today | Intended |
| --- | --- | --- | --- | --- | --- |
| 1 | `modules/backup_continuity.py:115` `validate_backup` | `New`, `InProgress`, `WaitingForPluginOperations`, `Finalizing`, `Completed` | Finalization proof: health of the selected or recorded Backup | `backup_not_completed` | Pending: poll until `Completed` or the timeout |
| 2 | `modules/backup_continuity.py:156` `select` | `New`, `InProgress`, `Completed` | Earliest post-enable ACM-owned candidate | Skipped; a later sibling or nothing is chosen | Selectable: in-flight set plus `Completed` |
| 3 | `modules/preflight/backup_validators.py:136,223` | `InProgress` | Wait for running Backups, then require the latest `Completed` (primary; destination in restore-only) | Not waited for; if latest, critical "in unexpected state" | Waited for |
| 4 | Collection `plugins/module_utils/backup_continuity.py:96` | As row 1 | As row 1, through `acm_backup_continuity` | `backup_not_completed` | Pending |
| 5 | Same file, `select` (136-150) | No phase filter | Newest post-enable ACM-owned candidate | Selected, then refused by row 4 | Code unchanged; now followed |
| 6 | `roles/preflight/tasks/validate_backups/progress.yml:7,26,62,99,118,154` | `InProgress` | Detect, `until` wait, detect again; primary and restore-only target | Not waited for; `preflight-backup-latest-completed` fails | Waited for; one list for all six expressions |
| 7 | `validate_backups/artifacts.yml`, `managed_cluster_backups.yml`; `backup_validators.py:263,696` | `Completed` | Latest Backup must be complete | Fail, phase named | Unchanged |
| 8 | `scripts/preflight-check.sh:310,322` | `InProgress` (JSONPath filter) | Wait for running Backups | Not waited for; line 455 fails | Waited for |
| 9 | `scripts/postflight-check.sh:409,428` | `InProgress` | Warn, not fail, when the latest Backup is running or slow | Fails: "failed or in unexpected state" | Warning that names the phase |
| 10 | `tests/e2e/orchestrator.py:582` | `New`, `InProgress`, `Finalizing` | Soak stability wait | Ignored: neither running nor complete | Python constant |
| 11 | `lib/migration_evidence.py:72,119,153`, `lib/migration_journal.py:214,224`, mirrors | `Completed`, `PartiallyFailed` | Activation evidence, mirroring the controller's `latest` choice | Never candidates, as in the controller | Unchanged |
| 12 | `modules/activation.py:112`, `migration_activation.py:87` | Restore phases | Restore completion wait | Not applicable | Unchanged |

Fixtures and fakes: `tests/fixtures/backup_continuity_compatibility.json` has thirty
shared vectors, three with a phase other than `Completed`. The fake API servers hold no
phase lists. The Bash test mocks match the string `InProgress` in the `oc` arguments
(`tests/test_scripts_integration.py:688,1026,1086`) and must change with the query.

**Fail-closed.** `FailedValidation`, both `PartiallyFailed` intermediates,
`PartiallyFailed`, `Failed`, `Deleting`, a missing or empty phase and any phase Velero
adds later still refuse with `backup_not_completed` on first observation. Velero 1.18
validates at `ReadyToStart`, so `Queued`, `ReadyToStart`, `FailedValidation` is a new
path; it refuses.

**Stuck in `Queued`.** No bound changes.

| Surface | Bound | Operator sees |
| --- | --- | --- |
| Python finalization | `max(600, schedule interval)` s, poll 30 s | "Backup continuity refused: No qualifying new backup completed within the verification timeout." No name is recorded; a rerun selects again |
| Collection finalization | 600 s or the cron-derived value in `verify_backups.yml`, poll 30 s | The same text, as the module failure and its `reason` |
| Python preflight | `BACKUP_VERIFY_TIMEOUT` 600 s, poll 30 s | Critical "backup(s) in progress after waiting 600s: <names>" |
| Collection preflight | `acm_switchover_backup_wait_retries` 60 x `_delay` 10 s | Critical `preflight-backup-in-progress-after-wait` (`-restore-only`), with names and attempts |
| Bash preflight | `BACKUP_IN_PROGRESS_WAIT_SECONDS` 600, poll 30 | Fail "Backup(s) in progress after waiting 600s: <names>" |
| Bash postflight | None | Warning that names the phase; past the age threshold, "running longer than expected" |

## Testing and verification

Write the failing tests first: at `5d47f42f` the acceptance sequence must fail with
`backup_not_completed`.

- **Parity** (new `tests/test_velero_backup_phase_parity.py`, decision 2A). The in-flight
  set in the fixture equals the Python constant, the collection constant and the Bash
  list. Both `validate_backup` owners give every upstream phase, an invented phase and a
  missing phase the fixture's class.
- **Python** (`tests/test_backup_continuity.py`, `tests/test_preflight_validators_unit.py`).
  The acceptance sequence with one named GET per phase; an earliest candidate first seen
  `Queued`; a recorded name that is `Queued` on entry; `Queued`, `ReadyToStart`,
  `FailedValidation` refused; an unknown phase after `Queued` refused without waiting;
  stuck `Queued` ends in the timeout refusal with no name recorded; preflight waits for a
  queued Backup and fails after the bound. The shared vectors in
  `backup_continuity_compatibility.json` gain queued and ready-to-start (pending) and
  failed-validation, deleting and unknown (refused).
- **Collection.** The same sequence in `tests/unit/test_backup_continuity.py` and through
  the real module in `tests/integration/test_backup_continuity_runtime.py`; queued and
  stuck cases for both playbooks in `tests/integration/test_preflight_role.py`
  (`test_preflight_uses_active_velero_backup_inventory`); the static list comparison in
  `tests/unit/test_preflight_parity.py`.
- **Bash** (`tests/test_scripts_integration.py`). Preflight waits for a queued Backup and
  fails after the bound; postflight warns for `Queued` and fails for an unknown phase.

Focused commands for this host. On the unchanged base they passed without the new parity
file, and with the two integration files narrowed to
`test_real_module_waits_through_plugin_operations_only` and
`test_preflight_uses_active_velero_backup_inventory`: 242 root tests, 16 Bash tests, and
137 collection tests in 104 s on the `ansible-core` 2.19.15 that `uv` resolved.

```bash
uv run --quiet --no-project --with-requirements requirements.txt \
  --with-requirements requirements-dev.txt python -m pytest \
  tests/test_backup_continuity.py tests/test_backup_continuity_parity.py \
  tests/test_velero_backup_phase_parity.py tests/test_preflight_validators_unit.py \
  -q -n 0 -p no:cacheprovider
# Bash validators: the same prefix, then
#   python -m pytest tests/test_scripts_integration.py -q -n 0 -p no:cacheprovider -k backup

export ANSIBLE_COLLECTIONS_PATH="$(pwd):${HOME}/.ansible/collections"
C=ansible_collections/tomazb/acm_switchover
PYTHONPATH=. uv run --quiet --no-project --with-requirements requirements.txt \
  --with-requirements requirements-dev.txt --with ansible-core \
  --with-requirements "$C/requirements.txt" python -m pytest \
  "$C/tests/unit/test_backup_continuity.py" "$C/tests/unit/test_preflight_parity.py" \
  "$C/tests/integration/test_backup_continuity_runtime.py" \
  "$C/tests/integration/test_preflight_role.py" -q -n 0 -p no:cacheprovider
```

Then the dual-supported gate set of `AGENTS.md`, with commands from
`docs/development/testing.md`: the root lane; collection unit, integration and scenario
tests; playbook syntax check; collection build; and the formatting, import-order, type and
security gates on the changed Python. On this host use at most `-n 4`, never `-n auto`,
and cite exact-head CI for whole lanes. Check the base-relative protected-file diff.

Mutation testing: no recorded baseline covers `modules/backup_continuity.py`,
`modules/preflight/backup_validators.py` or `lib/constants.py`
(`docs/development/mutation-testing-plan.md`); `modules/finalization.py` has one and is
not edited. No mutation run is required.

Documents: `CHANGELOG.md` `[Unreleased]` Fixed; `docs/operations/usage.md` (the "Pending
objects" paragraph names the phases and the reviewed version); the collection `README.md`
preflight paragraph; `scripts/README.md` check 9; and, for the new fixture and parity
test, `docs/ansible-collection/scenario-catalog.md` and `test-migration-catalog.md`.
Parity status does not change. This is a parity-preserving fix and needs no parity
approval.

Overlap with #422: none in its tables, vectors or `compatibility.md`. Both add
`[Unreleased]` entries, and both edit `scripts/constants.sh`, `scripts/README.md` and
`docs/operations/usage.md` in different places. Neither waits for the other; the second
to land rebases.

## Left to the builder

- The exact names. Proposed: `VELERO_BACKUP_IN_FLIGHT_PHASES` in all three form factors;
  a membership helper beside `acm_version_has_contract` in `scripts/lib-common.sh`; and a
  list helper that reads name and phase in one LIST and keeps today's error reporting.
- How the role receives its list. Proposed: `vars` on the `progress.yml` include in
  `validate_backups.yml`, not a role default, so it is not an operator setting. Keep
  today's behaviour for a Backup with no `status`.
- Test names and the order of work within each form factor.

Calls made here that the operator may reverse:

- The two collection messages change from "still InProgress after waiting" to "still in
  progress after waiting"; the result identifiers stay.
  `tests/unit/test_preflight_parity.py:671,674` pins the text.
- `tests/e2e/orchestrator.py` is fixed here, not left to #424.
- The parity test is a new file, not an addition to an existing one.
