# Artifact Schema

Python CLI `--report-dir` artifacts and collection `acm_switchover_execution.report_dir`
artifacts share schema version `"1.0"` and aligned status/report contracts, but
they are not identical across all report types. Preflight reports share the
strongest shape alignment around `status`, `summary`, `hubs`, and `results[]`.
Switchover, restore-only, and decommission reports may use different top-level
context fields to match each runtime's execution model. The collection uses
`source: tomazb.acm_switchover`; the Python CLI uses `source: python-cli`.

## Controller-Side Safe Path Policy

Python and collection artifact, checkpoint, and kubeconfig path validation share
the same controller-side policy:

- relative paths are allowed when they do not contain traversal or shell metacharacters
- absolute paths are allowed only when the resolved path is under `/tmp/`, `/var/`, the current working directory, or the controller user's home directory
- new absolute child paths are allowed when their nearest existing ancestor resolves under an allowed root
- `~`, `$`, `{`, `}`, `|`, `&`, `;`, `<`, `>`, and backticks are rejected; tilde expansion is not performed
- `..` is rejected as a path component

Use shell-expanded absolute paths or relative paths such as `./kubeconfigs/primary`
instead of `~/.kube/config`.

### Report and summary paths never alias the checkpoint

Every collection report and summary writer (`acm_report_artifact` and
`acm_preflight_report`: the preflight, switchover and restore-only reports, and the
decommission, discovery, RBAC bootstrap and `argocd_manage_test.yml` summaries) refuses a
destination that resolves to the run's checkpoint file or to one of its lock-file names
(`<checkpoint>.lock`, `<realpath of checkpoint>.run.lock`, the Python CLI's state-file lock
names; the collection itself creates neither). "Resolves to" means the same realpath (a
symlink alias) or, when both exist, the same device and inode (a hard-link alias). The
writer checks before it reads, opens or changes the mode of the destination, in check mode
too, and compares the opened file with the checkpoint again before truncating it.

The checkpoint path is `acm_switchover_execution.checkpoint.path`, resolved on the
controller against the same working directory `checkpoint_phase` uses, whether or not
checkpointing is enabled. Any string `path`, a whitespace-only one included, is protected
exactly where `checkpoint_phase` resolves it (`os.path.abspath(path)`). Direct calls to a
writer require `checkpoint` to be a mapping (omitting `checkpoint` or passing `checkpoint: null`
fails with `checkpoint is required`, and a non-string `path` fails with a type error). When a
writer receives a `checkpoint` mapping whose `path` is missing, `null`, or empty, it protects
the default `.state/checkpoint.json` instead and still writes the report. That fallback is the
writers' low-level behavior, not a list of inputs the playbooks accept:

- When `acm_switchover_execution` is not supplied at all, the protected path depends on the
  writer task: the `preflight` report (including when `preflight` runs inside `switchover` or
  `restore_only`) uses `roles/preflight/defaults/main.yml` and protects
  `.state/switchover.json`, whereas the play-level `switchover` and `restore_only` `always`
  reports, the standalone `decommission` summary (when requested and reached), and the
  standalone `discovery`, `rbac_bootstrap`, and `argocd_manage_test.yml` summaries pass `{}`
  when execution is omitted and therefore protect `.state/checkpoint.json`.
- When a complete `acm_switchover_execution` dictionary sets `checkpoint.path` to `null` or
  `""`, the run passes settings admission: with checkpointing disabled, `checkpoint_phase`
  never reads the path and any report or summary writer reached falls back to protecting
  `.state/checkpoint.json`; with checkpointing enabled, `preflight` refuses it in its ordinary
  input check (`preflight-input-checkpoint-path`) and writes that report (protecting
  `.state/checkpoint.json`), whereas standalone `decommission` refuses a `null` or empty path
  before its summary task runs.
- `checkpoint: null` or a missing `path` key is refused earlier at settings admission, before
  any caller task normalizes `checkpoint` or invokes a writer (see
  [Refusals before a report](#refusals-before-a-report)).

When an alias conflict is detected, the refusal fails the task with a message naming both paths.
In the switchover and restore-only `always` report write and the decommission summary, an alias
refusal fails the run without hiding an earlier failure: the message also names the run's own
failure. A refused preflight report is followed by a failure that names the failed preflight
findings the unwritten report would have held; that message stays static and does not repeat the
raw write result. The Python CLI refuses the same alias case for `--report-dir` against
`--state-file` (#530).

### Refusals before a report

Every entry that reaches Kubernetes first refuses any `K8S_AUTH_*` environment variable
([Kubernetes connection environment](variable-reference.md#kubernetes-connection-environment-k8s_auth_)),
an `ignore_errors: true` or `ignore_unreachable: true` inherited from the caller
([Inherited `ignore_errors` and `ignore_unreachable`](variable-reference.md#inherited-ignore_errors-and-ignore_unreachable)),
and templated `acm_switchover_hubs` or `acm_switchover_execution.checkpoint.enabled` supplied via
`-e` / `extra_vars` (`ACM515_TEMPLATED_EXTRA_VARS`,
[Templated hub and checkpoint extra vars](variable-reference.md#templated-hub-and-checkpoint-extra-vars)),
then checks that the supplied settings dictionaries are mappings and carry every documented key
([Supplying a settings dictionary](variable-reference.md#supplying-a-settings-dictionary)).
A run refused by any of these checks writes no report, no summary and no checkpoint: the refusal
is in the Ansible output only. For the settings check that is because `report_dir` and
`checkpoint.path` come from the dictionaries that were refused. Any artifact already in
`report_dir` therefore predates a run refused at its entry check; for reports that carry
`generated_at` (such as `preflight-report.json`), check `generated_at`, and for other reports
(such as `switchover-report.json`, which has no `generated_at` field) check the file timestamp or
run context before relying on it.

A run started past the entry check with `--start-at-task` is unsupported in 2.0 (#515;
enforcement deferred to 2.1), and it can change both reports and the checkpoint:

- The `always` and `rescue` sections that write the switchover and restore-only reports, the
  decommission summary and the preflight failure report start with the same entry check
  (`K8S_AUTH_*`, inherited `ignore_errors` or `ignore_unreachable`, and templated hub or
  `checkpoint.enabled` extra vars).
  Where that check runs and refuses, the report stays as it was. A late start can pass over these
  checks, or reach a report written elsewhere, such as the preflight report on invalid input, and
  replace an earlier report. An undocumented user-written `tasks_from` entry into a report task
  file has the same limit (also unsupported in 2.0, enforcement deferred to 2.1). Do not assume
  that existing files predate such a run.
- Every `checkpoint_phase` call refuses `K8S_AUTH_*` set in the controller environment or the
  `environment` keyword. Names that only the module interpreter or a remote host adds are found by
  the entry checks and before each live identity read. After a late start the checkpoint can
  therefore record that a phase was entered, and, once a collection module has refused, that the
  phase failed.

These guarantees assume non-varying inventory/vars templates and an `environment` keyword that
resolves to the same variable names for every task of the run (templates whose value changes
during a run are unsupported in 2.0, enforcement deferred to 2.1; see the
[variable reference](variable-reference.md#templated-hub-and-checkpoint-extra-vars)).
The report guarantees below start once all these checks have passed. The `discovery` summary is outside
this rule: discovery sends no Kubernetes request and carries no `K8S_AUTH_*` check, so a configured
`summary_path` is written either way.

## Preflight Report Contract

- Path: `{{ acm_switchover_execution.report_dir }}/preflight-report.json`
- Written before the role fails on critical findings, once the entry and settings checks
  have passed (see [Refusals before a report](#refusals-before-a-report))
- Path is validated with the collection safe-path policy before any controller-side file write
- Never written over the checkpoint: see [Report and summary paths never alias the checkpoint](#report-and-summary-paths-never-alias-the-checkpoint)
- `status=pass` means no critical findings failed
- Warning-only failures remain visible in `results` but do not fail the role
- The `hubs` object records hub context and live cluster UID only. It does not
  persist kubeconfig paths.
- Each result entry uses the stable schema:
  - `id`
  - `severity`
  - `status`
  - `message`
  - `details`
  - `recommended_action`

### Preflight result IDs

A check that both form factors run has the same `id` in the Python CLI report and in the
collection report. Use `source` to tell the two reports apart. The full list of report IDs is
`tests/fixtures/preflight_result_ids.json` in the project repository; a test compares it with the
IDs in both sources.

These checks are split differently, so their IDs stay different. `<hub>` is `primary` or
`secondary`.

| Python CLI | Collection | Difference |
| --- | --- | --- |
| `preflight-acm-version-<hub>` | `preflight-version-secondary` | Python records detection for each hub on every run. The collection records it for restore-only, and otherwise inside `preflight-version-compatibility` |
| `preflight-acm-observability` | `preflight-observability-primary` | Python has one result for both hubs, the collection one for the primary |
| `preflight-rbac-permissions` | `preflight-rbac-<hub>` | Python has one result for both hubs, the collection one per hub |
| `preflight-backup-schedule-configuration` | `preflight-backup-schedule`, `preflight-backup-schedule-use-managed-service-account` | Python checks presence and `useManagedServiceAccount` in one result |
| `preflight-backup-status` | `preflight-backup-latest`, `preflight-backup-latest-completed`, `preflight-backup-in-progress-after-wait`, each also with the suffix `-restore-only` | Python has one result for presence, the wait and completion |
| `preflight-namespace-<namespace>-<hub>` | `preflight-namespaces-<hub>` | Python checks the ACM and the backup namespace separately, the collection checks the backup namespace |

Only the Python CLI writes `preflight-kubeconfig-user-names` and `preflight-kubeconfig-load`. Only
the collection writes the results of its input checks (`preflight-input-operation`,
`preflight-input-primary-context`, `preflight-input-secondary-context`,
`preflight-input-distinct-hub-contexts`, `preflight-input-primary-kubeconfig`,
`preflight-input-secondary-kubeconfig`, `preflight-input-report-dir` and
`preflight-input-checkpoint-path`), `preflight-gitops-warning`, `preflight-auto-import-orphan`,
`preflight-auto-import-orphan-check`, `preflight-clusterdeployments`,
`preflight-managed-cluster-backups` and `preflight-runtime-error`.

The settings check that runs before the report exists also names its results
(`preflight-input-settings-<setting>`), but they never appear in a report: see
[Refusals before a report](#refusals-before-a-report).

An equal ID means the same check, not the same entry:

- `severity` can differ. `preflight-tooling-cluster-cli` is `critical` in Python and `warning` in
  the collection.
- Python writes only `pass` and `fail` as `status`. The collection can also write `error`, `warn`
  and `skip`.
- A result can be missing on one side. For example, Python writes
  `preflight-managed-clusters-after-latest-backup` only when that check fails.
- An ID that starts with `preflight-unmapped-` is a Python check with no assigned ID. That is a
  defect to report; the result itself is valid.

## Core Switchover Report Contract

- Path: `{{ acm_switchover_execution.report_dir }}/switchover-report.json`
- Written in an `always` block — present even when the play fails on post-activation, but not
  when the entry check or the settings check refuses the run (see [Refusals before a report](#refusals-before-a-report))
- Path is validated with the collection safe-path policy before any controller-side file write
- Never written over the checkpoint: see [Report and summary paths never alias the checkpoint](#report-and-summary-paths-never-alias-the-checkpoint)
- `schema_version: "1.0"`, `source: tomazb.acm_switchover`

```json
{
  "schema_version": "1.0",
  "source": "tomazb.acm_switchover",
  "argocd": {
    "run_id": "9f2e4c13b8aa",
    "summary": {"paused": 3, "restored": 0}
  },
  "phases": {
    "primary_prep": {"phase": "primary_prep", "status": "pass|fail", "changed": true},
    "activation":   {"phase": "activation",   "status": "pass|fail", "changed": true},
    "post_activation": {
      "phase": "post_activation",
      "status": "pass|fail",
      "changed": false,
      "summary": {"passed": true, "total": 2, "pending": []}
    },
    "finalization": {
      "phase": "finalization",
      "status": "pass",
      "changed": true,
      "old_hub_action": "secondary|decommission|none"
    }
  }
}
```

Only phases that ran before any failure are included in `phases`.

In `dry_run` a phase result also carries `preview: true` and `reason` (the mode) where
the role publishes them (for `primary_prep` since #284), and `argocd.summary` counts only
applied pauses and restores, so it reads `0` in a preview. The planned counts are in the
`acm_switchover_argocd_summary` fact; see the
[variable reference](variable-reference.md#preview-results-validate-and-dry_run).

The optional `argocd` object records pause metadata needed for later explicit
resume when Argo CD management is enabled. `run_id` matches the
`acm-switchover.argoproj.io/paused-by` marker written to Applications.

## Report Artifact

Required fields:

- `schema_version`
- `generated_at`
- `phase`
- `status`
- `results`

Each result entry must support:

- `id`
- `severity`
- `status`
- `message`
- `details`
- `recommended_action`

## Release Parity Guardrails

Release 1.7.10 validates artifact contract fields through the release runtime
parity helpers. The guardrails cover switchover reports, restore-only reports,
decommission reports, RBAC/bootstrap result artifacts, checkpoint records, and
safe-path validated report artifacts. These guardrails do not require identical
top-level report shapes across Python and Ansible, but they do require the
shared schema/status/path fields documented here to remain comparable.

## Checkpoint Contract

Path: controlled by `acm_switchover_execution.checkpoint.path`.

Written by the `tomazb.acm_switchover.checkpoint_phase` action plugin after each phase during live execution.
When `acm_switchover_execution.mode` is `validate` or `dry_run`, or when the play runs under native Ansible check mode
(`ansible-playbook --check`), the plugin reports the transition as non-mutating without creating, migrating, resetting,
copying, or mutating the checkpoint file.

```json
{
  "schema_version": "2.0",
  "phase": "activation",
  "completed_phases": ["preflight", "primary_prep", "activation"],
  "phase_status": "pass",
  "operation_identity": {
    "primary_context": "primary-hub",
    "secondary_context": "secondary-hub",
    "primary_cluster_uid": "d1f2b8a0-0000-4000-9000-111111111111",
    "secondary_cluster_uid": "e3a4c9b1-0000-4000-9000-222222222222",
    "method": "passive",
    "activation_method": "patch",
    "restore_only": false,
    "old_hub_action": "secondary",
    "collection_version": "1.7.10"
  },
  "operational_data": {
    "argocd_run_id": "9f2e4c13b8aa",
    "resume_summary": {
      "resume_start_phase": "activation"
    }
  },
  "errors": [],
  "report_refs": [
    {"phase": "preflight", "path": "/artifacts/preflight-report.json", "kind": "json-report"}
  ],
  "created_at": "2026-01-01T00:00:00+00:00",
  "updated_at": "2026-01-01T00:00:00+00:00"
}
```

Fields:

- `schema_version` — `"2.0"` for current collection checkpoints
- `phase` — last phase processed by the action plugin
- `completed_phases` — ordered list of phase names that have passed; used to skip phases on resume
- `phase_status` — last recorded phase outcome (`"pass"`, `"fail"`, or `"reset"`)
- `operation_identity` — hub and operation identity used to prevent reusing a checkpoint for a different switchover. `collection_version` is the version of the running collection, from its `MANIFEST.json` when installed or its `galaxy.yml` in a source checkout; no variable sets it, and a run that can read neither file fails
- `operational_data` — runtime state carried across resumes (for example `argocd_run_id`, `resume_summary.resume_start_phase`, and backup verification baselines)
- `errors` — list of `{phase, error}` objects recorded on failure
- `report_refs` — list of `{phase, path, kind}` report artifact references (preflight only at present)
- `created_at` — ISO-8601 UTC timestamp of checkpoint creation
- `updated_at` — ISO-8601 UTC timestamp of last write

Enabling checkpoints requires `acm_switchover_execution.checkpoint.enabled: true` and
a writable `acm_switchover_execution.checkpoint.path`.

### Checkpoint Resume And Reset

Current schema `2.0` checkpoints are bound to the current operation identity:
primary and secondary contexts, live hub cluster UIDs, method, activation method,
restore-only mode, old-hub action, and collection version. If the stored identity
does not match the current invocation, the run fails before reusing the checkpoint.
Schema `2.0` checkpoints written by older collection builds may contain legacy
`primary_kubeconfig` and `secondary_kubeconfig` identity fields. These fields are
ignored for identity comparison and removed from the checkpoint on the next
execute-mode resume when the remaining context and cluster UID identity matches.

Builds before #646 recorded an empty `collection_version`. Such a checkpoint is still accepted,
at the preflight barrier and at a direct role entry, when the rest of its identity matches. The
next executing preflight barrier records the running version in it and changes nothing else: not
the hubs, the completed phases or the migration journal. A checkpoint that records another
non-empty version is refused in every mode, with or without `checkpoint.reset_from`. Install the
version the message names to continue it, or start a new execution with `checkpoint.reset: true`,
which discards a recorded migration journal. A standalone decommission applies the same rule; it
has no reset option, so its message names the checkpoint file instead. `playbooks/argocd_resume.yml`
does not compare the version: it still resumes the Applications after an upgrade.

Only the preflight identity barrier of an executing run writes `operation_identity` (a
standalone decommission binds its own checkpoint). Every later transition keeps the recorded
value, with or without a reset option, and an executing one is refused when none is recorded.

Use `acm_switchover_execution.checkpoint.reset: true` to start from a fresh checkpoint. It
applies at that barrier and resets nothing at a later phase. A completed `finalization` is refused
while `checkpoint.reset` or `checkpoint.reset_from` is set. The barrier refuses
`checkpoint.reset: true` in `dry_run` mode and in check mode, whether or not a checkpoint exists: a
preview discards nothing, so it would report the phases of the old run. Plain `validate` accepts it.
Use `acm_switchover_execution.checkpoint.reset_from` to remove the named phase and
all downstream phases from `completed_phases`. For example,
`checkpoint.reset_from: primary_prep` keeps `preflight` complete and reruns
`primary_prep`, `activation`, `post_activation`, and `finalization`.

A checkpoint file that is not valid JSON (including bytes that are not valid UTF-8), or whose top level is not a JSON object,
is corrupt. An execute-mode run copies it to `<path>.corrupt-<UTC timestamp>`, leaves
the original in place, and fails; every later run stays blocked until the operator
repairs or removes the file or sets `checkpoint.reset: true`. If the copy fails, the
run still fails and the original is untouched. An unreadable file fails without a copy.

`operational_data.migration_backups` holds the R4-04 migration journal, which the
`activation`, `post_activation`, and `finalization` roles write one validated
transition at a time. An executing `activation` therefore requires
`checkpoint.enabled: true`. Only `checkpoint_phase` `status: update` writes it: that
status needs checkpointing enabled and an existing checkpoint whose current phase is
the requested one, accepts only `migration_backups` in `operational_data` (no other
key, no `error` or `report_ref`), requires a recorded operation identity and keeps it whether
or not `checkpoint.reset` or `reset_from` is set,
validates the complete journal and its transition from the stored one, and changes
only `operational_data` and `updated_at`. Other statuses refuse the key, and the
standalone decommission path refuses `status: update` outright. While a journal is
present, `reset_from: preflight` or `reset_from: primary_prep` is refused on an
`enter`/`reset` that would move the checkpoint back before the freeze: when the
named phase is still complete (so it would be pruned), or when the requested phase is
itself `preflight` or `primary_prep`. Otherwise that option is a no-op and allowed, so
a `reset_from` left in the config for the rest of a run does not block later phases,
but a rerun that starts at `preflight` with it still set is refused. A `reset_from` of
`activation` or later keeps the journal, and an invalid journal refuses every
`reset_from`. An explicit `status: reset` is checked on its own, with or without
`reset_from`: an invalid journal refuses every reset, and a valid one refuses a reset
of `preflight` or `primary_prep`. A `status: fail` of `preflight` or `primary_prep` is
refused while the journal key is present, valid or not, because a fail also
un-completes the phase; a fail of `activation` or any later phase is always recorded
and keeps the journal. The preflight barrier and every
later phase role refuse a checkpoint whose `schema_version` is not `"2.0"`, because its
identity is not compared with the live hubs (a finalization that is not complete makes this
comparison in execute mode only). Check mode previews every one
of these refusals. Only
`checkpoint.reset: true` starts a checkpoint without the journal.

`operational_data.argocd_repause_required` (`{failed_phase, recorded_at}`) is the Argo CD
re-pause marker of PR C decisions amendment section 2.2. It sits beside the journal, never
inside it, and is recorded only by a `status: fail` of `activation`, `post_activation`, or
`finalization` carrying `argocd_repause: true` on a checkpoint that holds a journal key; the
result reports `argocd_repause_recorded`. The retry's `repause_recovery.yml` clears it with
`clear_argocd_repause: true` only after every hub the operation re-pauses attested, in this
retry and against this marker, its live discovery and post-pause re-read (#517); the proof is
controller memory and is never persisted. While the marker is pending, a phase write of
`argocd_run_id` must keep the recorded value. A malformed marker blocks rather than reading as
cleared.

During execute-mode resume, the action plugin records
`operational_data.resume_summary.resume_start_phase` the first time it enters a
phase that is not already complete. Release runtime parity uses that small
breadcrumb to compare where Python and collection executions resumed without
parsing controller logs.

Completed preflight records each hub's Observability detection twice in
`operational_data`: raw (`primary_observability_detected`,
`secondary_observability_detected`, added by #635) and effective after
`skip_observability_checks` (`primary_has_observability`,
`secondary_has_observability`). A resume that drops the flag from a run that
started with it while Observability was detected is refused before the first
phase; a checkpoint without the raw keys resumes with its effective values and
refuses nothing (see the
[variable reference](variable-reference.md#observability-on-a-resume)). The
schema version is unchanged: the raw keys are optional on read.

The accepted `checkpoint.reset_from` values are:

- `preflight`
- `primary_prep`
- `activation`
- `post_activation`
- `finalization`

At the preflight barrier `reset_from` rewinds only on the recorded cluster UIDs. There, a rewind that
removes a completed phase may change the contexts or the operation. With another cluster UID the run
is refused in every mode, whichever phase `reset_from` names. A rewind keeps `operational_data`, and
what it records is owed to the recorded hubs: the migration journal, an Argo CD re-pause, the reset
of a changed auto-import strategy. Only `checkpoint.reset: true`, which discards all of it, moves a
checkpoint to other cluster UIDs.

The preflight barrier refuses every checkpoint whose `schema_version` is not the string `"2.0"`
(`"1.0"`, a newer version, a number, `null` or a missing field), before the Argo CD re-pause recovery
and any hub write. `checkpoint.reset_from` does not help: legacy schema `1.0` checkpoints cannot
prove operation identity, so `checkpoint.reset: true` is the only way to continue at that path.

An executing `playbooks/decommission.yml` refuses such a checkpoint too, before any teardown and
whatever `status` the task has, and no teardown record is written to one. It refuses both reset
options, so remove, rename or repoint the checkpoint file. That discards the teardown records in it.
Reading checkpoint facts is not refused.

## Compatibility Rule

If exact compatibility with Python artifacts is not feasible, a documented schema mapping or translation note is required before rollout.
