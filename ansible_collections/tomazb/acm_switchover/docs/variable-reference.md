# Variable Reference

## Namespaces

- `acm_switchover_hubs`
- `acm_switchover_operation`
- `acm_switchover_features`
- `acm_switchover_execution`
- `acm_switchover_managed_clusters`
- `acm_switchover_decommission`
- `acm_switchover_rbac_bootstrap`
- `acm_switchover_discovery`

## Notes

- The collection public API is grouped variables, not a flat CLI flag layer.
- Result facts, discovery facts and internal `_acm_*` variables are outputs, not inputs. Ansible
  gives extra vars precedence over every play variable, so setting one of them can override a
  validation; doing so is unsupported. The collection reserves the `_acm_`, `_argocd_` and
  `_checkpoint_` prefixes and a listed set of internal result names in
  `plugins/plugin_utils/protected_inputs.py` (including `acm_switchover_preflight_summary` and
  `acm_switchover_validation_results`). Supplied as extra vars (`-e`), they are refused at the
  protected preflight verdict, primary-preparation, decommission and Argo CD recovery decisions
  and inside the `checkpoint_phase`, `acm_uid_guarded_delete` and `acm_decommission_confirm`
  actions, before any checkpoint or hub write (breaking refusal, #517). A partial entry into
  those roles, through tags, `--start-at-task` or `tasks_from`, that cannot establish its own
  earlier steps refuses instead of reporting success — including entering
  `roles/argocd_manage/tasks/pause.yml` or `resume.yml` alone in `execute` mode. Documented
  public inputs, the preview fixtures (`acm_primary_prep_mch_info` and
  `acm_primary_prep_backup_schedules_info`) and `acm_switchover_primary_has_observability` keep
  their documented precedence. The strict-read test seam
  (`acm_switchover_test_overrides.migration_reads`) is honoured only in `dry_run`/`validate`.
  The legacy `acm_primary_*_info` and `acm_secondary_*_info` preflight fixtures
  are also test-only and apply in explicit `dry_run` or `validate`. Preflight
  uses fresh resource reads in `execute`, including native check mode and
  invocations that do not supply `acm_switchover_execution`, whose default mode is
  `execute`.
- Checkpoint files are collection-owned JSON state and are not interchangeable with Python CLI state files.

## Supplying a settings dictionary

A supplied settings dictionary must carry every key. `acm_switchover_operation`,
`acm_switchover_features`, `acm_switchover_execution` and `acm_switchover_rbac_bootstrap` are
nested dictionaries whose defaults live in the roles. Ansible does not merge a supplied
dictionary into those defaults (`hash_behaviour=replace`): a value from the inventory,
`group_vars` or `-e` replaces the whole dictionary, so every key it leaves out loses its
default. A read without its own default would then fail mid-run, and a read with a different
fallback would split the run (a dictionary without `mode` used to run preflight as `execute`
and every later phase as a dry run).

Every entry point therefore refuses a supplied dictionary that lacks any key the tables
below list for it, nested keys included, before it reads one: every playbook, and every role
at its own entry. The check is untagged, like the work it protects, so no `--tags` or
`--skip-tags` selection runs that work without it. The refusal names the dictionary and
every missing key. A key whose default is null or empty is still a key: write it with that
value (`min_managed_clusters:` with no value is null). Extra keys, such as the optional
`acm_switchover_execution.run_id` and
`acm_switchover_operation.allow_zero_managed_clusters`, are not refused. A supplied value
that is not a dictionary (a string, a list or null) is refused too. `-e name='{...}'` passes
a string; pass a dictionary as `-e '{"name": {...}}'` or from a file. A refused run writes
no report (see [Refusals before a report](artifact-schema.md#refusals-before-a-report)). A
dictionary that is not supplied at all keeps the defaults. Copy the whole dictionary from
`examples/group_vars/all.yml` (for `acm_switchover_rbac_bootstrap`, from
`roles/rbac_bootstrap/defaults/main.yml`) and change only the values you need.

## Kubernetes connection environment (`K8S_AUTH_*`)

The collection reaches each hub only through the kubeconfig and context named in
`acm_switchover_hubs`, and each managed cluster through its own kubeconfig snapshot.
`kubernetes.core` also reads `K8S_AUTH_*` environment variables (`K8S_AUTH_HOST`,
`K8S_AUTH_API_KEY`, `K8S_AUTH_KUBECONFIG`, `K8S_AUTH_CONTEXT`, `K8S_AUTH_VERIFY_SSL`, the proxy
and impersonation variables, and others) for every connection option a task does not set, and
with `K8S_AUTH_HOST` and `K8S_AUTH_API_KEY` both set it does not load the kubeconfig at all.
The collection's own clients, such as its UID-guarded deletes, do not read these variables, so
they could make one run read one cluster and change another.

Each check looks at the controller's process environment and the Ansible `environment`
keyword, inherited from the play, block, role and task and templated, on the controller; when
those are clean it runs the check module, which looks at the environment the task's modules
actually run in (a module interpreter set through `ansible_python_interpreter`, or a remote
host, can add variables the controller does not have). Every entry point that reaches
Kubernetes therefore refuses a run that sets any variable whose name starts with `K8S_AUTH_`,
whatever its value, an empty value included, before its first Kubernetes request (#669):

- the `switchover`, `restore_only`, `decommission` and `argocd_resume` playbooks, as their first
  pre_task; every other playbook except `discovery` enters a role first and refuses there;
- every role except `discovery` as the first task of its entry, ahead of the settings check, and
  the documented `tasks_from` entries (`preflight` `identity_barrier.yml`, `finalization`
  `handle_old_hub.yml` and `disable_old_hub_observability.yml`) as their first task;
- each collection module that builds a Kubernetes client (`acm_backup_continuity`,
  `acm_k8s_read_outcome`, `acm_klusterlet_probe`, `acm_klusterlet_remediate`,
  `acm_managed_cluster_detachment`, `acm_observability_workloads`, `acm_pod_owner_classify`,
  `acm_restore_guarded_mutation`, `acm_uid_guarded_delete`), on its own, before it builds
  one;
- the `checkpoint_phase` action, on every call, for names in the controller environment and the
  `environment` keyword, before any identity read or checkpoint write, including the barrier,
  the failure-rescue identity proof and the standalone decommission identity; before each live
  identity read it also runs the check module with exactly the task variables, interpreter
  included, that the read uses, and accepts only its positive clean result. Names that only the
  module interpreter or a remote host adds are found by the entry checks and before each live
  identity read, not by every `checkpoint_phase` call.

The `environment` keyword must resolve to the same variable names for every task of the run.
The entry check sees it once, at entry: a template whose result differs between tasks, for
example one that depends on `item`, can be clean at the entry and still set `K8S_AUTH_*` for a
later task. Such keywords are not supported in 2.0 (#515; enforcement is deferred to 2.1).

Check mode refuses too. The refusal names the variables, sorted, and never their values. An
`environment` keyword error that reaches the collection's check is refused with a fixed message
that quotes nothing; Ansible's own handling of the keyword runs before any collection code and
can print literal values, even at normal verbosity, when the keyword is invalid. No setting
turns the check off. Like the settings check it is untagged, so no `--tags` or `--skip-tags`
selection that runs protected Kubernetes work, `--skip-tags always` included, runs that work
without it. Each
entry check sets `ignore_errors: false`, so a caller's inherited `ignore_errors: true` does not
carry a role past it; that keyword is refused on its own (see
[Inherited `ignore_errors` and `ignore_unreachable`](#inherited-ignore_errors-and-ignore_unreachable)).
A run refused at its entry check writes no checkpoint and no report; every `always` or `rescue`
section that writes a report (the switchover and restore-only reports, the decommission summary,
the preflight report on failure) starts with the same check (see
[Refusals before a report](artifact-schema.md#refusals-before-a-report)). The `discovery`
playbook and role are a local-only operation: they send no Kubernetes request and have no
check, and a configured `summary_path` is still written.

Unset every `K8S_AUTH_*` variable before a run, and set none through an `environment` keyword.
In Ansible Automation Platform, do not attach an **OpenShift or Kubernetes API Bearer Token**
credential to these job templates: it sets `K8S_AUTH_HOST`, `K8S_AUTH_API_KEY` and
`K8S_AUTH_VERIFY_SSL`. Make the hub kubeconfig files available to the job and name them in
`acm_switchover_hubs` instead.

**Verbose output.** At `-vvv` the local connection prints each dispatched module's command, and
that command carries the task's `environment` keyword values. Each entry check refuses a
keyword that sets `K8S_AUTH_*` on the controller, before any module of that entry is dispatched,
so with a keyword that resolves to the same names for every task (see above) a `K8S_AUTH_*`
value supplied through it is not printed by a collection entry. Once the keyword is clean the
check module is dispatched, and its command, like every later module command, carries the
keyword's other values. That is the collection's guarantee. Values a caller places in the
`environment` keyword of its own tasks, of a play that runs `discovery`, or of tasks reached
past the entry checks, keyword values Ansible prints while it rejects an invalid keyword, and
anything a callback plugin or log capture records, are outside it: do not put credentials in
`environment` keywords, and do not run with high verbosity where its output is kept.

Known limits:

- `--start-at-task` is unsupported in 2.0 (#515; enforcement is deferred to 2.1): it starts past
  the entry checks, and so does a user-written `tasks_from` entry into a task file other than
  those above. A collection module
  that builds a client and the report-writing `always` and `rescue` sections still refuse, and
  `checkpoint_phase` still refuses names in the controller environment and the keyword. But a
  task that calls `kubernetes.core` directly can then run with the override, and such a run can
  change the checkpoint and replace an earlier report even though a module refuses (see
  [Refusals before a report](artifact-schema.md#refusals-before-a-report)). Do not combine either
  with `K8S_AUTH_*` variables.
- An `environment` keyword whose variable names change between tasks is checked only as it
  resolves at the entry (see above); it is unsupported in 2.0.

## Inherited `ignore_errors` and `ignore_unreachable`

The roles stop unsafe work with `ansible.builtin.fail` and `ansible.builtin.assert` and record it
in a `rescue`. A task that inherits `ignore_errors: true` is ignored when it fails and its
`rescue` does not run, so a role could go on to delete or change what it had just refused to
touch. Under an inherited `ignore_unreachable: true`, a read that did not reach its host does not
count as failed and looks like one that found nothing, so a role could make a write that depends
on it. The entry check described above therefore also refuses a run whose caller hands the role
either keyword set to true (#742). It runs at the same entries and behaves the same way: before the
first Kubernetes request, in check mode too, under every tag selection that runs protected
Kubernetes work, with no checkpoint and no report written, and with no setting to turn it off.

| Where the keyword is set to true | Result |
| --- | --- |
| the play, or a block around the role | refused |
| a `roles:` entry, a role that depends on this collection's role, or its `dependencies` entry | refused |
| `import_role` | refused |
| `apply` of `include_role` | refused |
| `include_role` itself | `ignore_errors`: not refused, the role does not inherit it; `ignore_unreachable`: Ansible rejects the keyword there |

The nearest value counts: a block that sets the keyword to false around the role, inside a play
that sets it to true, is not refused. A template is resolved with the variables of the entry check. It
passes only when it gives false; one that is undefined, uses `omit` or gives something other than
true or false is refused with a fixed message that does not quote it.
`ignore_errors: "{{ ansible_check_mode }}"` is therefore refused in check mode only. For
`ignore_unreachable` Ansible can reject an invalid template itself, with its own message, before
the check runs. The template must give the same result for every task of the run: one that
becomes true after the entry check is not seen and is not supported.

Remove the keyword, or set it to false. To handle a failed run, call the role in a block that has
a `rescue`:

```yaml
- block:
    - ansible.builtin.include_role:
        name: tomazb.acm_switchover.decommission
  rescue:
    - ansible.builtin.debug:
        msg: "Decommission failed: {{ ansible_failed_result.msg | default('unknown error') }}"
```

`ignore_errors: true` on `include_role` itself does not do this: a failure inside the role still
stops the play for that host. A `rescue` does not run for a host that Ansible cannot reach; the
play stops for that host.

The check does not cover the `discovery` role, which changes nothing on a cluster, or a run that
starts past the entry checks (`--start-at-task`, or a user-written `tasks_from` entry into a task
file other than the documented ones), which is unsupported in 2.0 (enforcement deferred to 2.1).

## Templated hub and checkpoint extra vars

Values passed through Ansible extra vars (`-e` / `extra_vars`) are re-evaluated on every task
read. A Jinja template whose result changes during a run can therefore pass an entry or rescue
identity proof on one hub (or with checkpointing enabled) and redirect a later write to another
hub (or skip a rescue comparison).

To close this extra-vars vector, the collection refuses a run that supplies a Jinja template
(`{{`, `{%`, `{#`, or a `#jinja2:` override header) through `-e` / `extra_vars` (any `-e` form:
`key=value`, JSON, `@file.yml`, or `@file.json`) for either of these inputs (breaking refusal,
`ACM515_TEMPLATED_EXTRA_VARS`, #515):

- **`acm_switchover_hubs`**: the whole value or any nested key or value (covering `primary`,
  `secondary`, `kubeconfig`, `context`, and any nested mapping or list entry).
- **`acm_switchover_execution.checkpoint.enabled`**: a templated `acm_switchover_execution`
  mapping, a templated `acm_switchover_execution.checkpoint` mapping, or a templated
  `acm_switchover_execution.checkpoint.enabled` value.

Unrelated templated fields inside `acm_switchover_execution` (for example
`acm_switchover_execution.mode: "{{ target_mode }}"` when `checkpoint.enabled` is a literal
boolean, in a complete `acm_switchover_execution` dictionary) remain accepted, and static literal
values in `-e` continue to work. The complete-dictionary rule (#630; see
[Supplying a settings dictionary](#supplying-a-settings-dictionary)) still applies whenever
`acm_switchover_execution` is supplied — omit the entire `acm_switchover_execution` dictionary to
keep role defaults.

The refusal runs at every Kubernetes-reaching playbook and role entry (all except the local-only
`discovery`), strictly after the `K8S_AUTH_*` (#669) and inherited
`ignore_errors`/`ignore_unreachable` (#742) checks, inside `admit_internal_inputs` and the
`checkpoint_phase`, `acm_decommission_confirm`, and `acm_uid_guarded_delete` actions, and at the
start of every report-writing `always` or `rescue` section. It applies in every execution mode
(`execute`, `dry_run`, `validate`) and native `--check`, before any Kubernetes request,
checkpoint mutation, or report write, and propagates as a policy refusal without writing a
failure checkpoint or report. The check never evaluates Jinja and never prints template bodies or supplied scalar values. It
reports only bounded, printable offending key paths (plain key names matching
`[A-Za-z0-9_-]{1,64}`, capped at 20 paths and 128 characters per path; templated or non-printable
keys are replaced with `<key>` and extra paths beyond 20 are counted rather than printed) and
actionable remediation (pass literal values in `-e`, or define non-varying values in
inventory/vars). Keep sensitive material out of mapping key names.

Remaining #515 gaps — **unsupported in 2.0 (enforcement deferred to 2.1)**:

- `--start-at-task`, which starts past play/role entry guards outside the `#517` protected cases;
- undocumented `tasks_from` entries into task files outside the documented entry points;
- inventory, play, or vars-file templates whose value changes during a run (including
  task-dependent `environment` templates whose variable names vary per loop item).

## Core Input Variables

### `acm_switchover_hubs`

| Key | Type | Default | Description |
|-----|------|---------|-------------|
| `primary.context` | str | required for switchover, decommission, RBAC bootstrap, and Argo CD requests targeting primary | Primary hub kubeconfig context |
| `primary.kubeconfig` | str | required for decommission, RBAC bootstrap, and Argo CD requests targeting primary | Primary hub kubeconfig path |
| `secondary.context` | str | required for switchover, restore-only, and Argo CD requests targeting secondary | Secondary or restore target hub kubeconfig context |
| `secondary.kubeconfig` | str | required for Argo CD requests targeting secondary | Secondary or restore target hub kubeconfig path |

### `acm_switchover_operation`

| Key | Type | Default | Description |
|-----|------|---------|-------------|
| `method` | `passive`, `full` | `passive` | Switchover activation strategy |
| `old_hub_action` | `secondary`, `decommission`, `none` | `secondary` | Finalization action for the old hub |
| `activation_method` | `patch`, `restore` | `patch` | Passive activation mechanism; `restore` is valid only with `method=passive` |
| `min_managed_clusters` | int or null | null | Omitted/null derives expected non-local ManagedCluster names/count from preflight. Restore-only activation defaults to a minimum of one. To permit an empty destination through both activation and post-activation, explicitly set `min_managed_clusters: 0` and have no expected names. `allow_zero_managed_clusters` affects only post-activation resolution when the minimum is omitted and no names are expected. An explicit value is an additional count floor, like the Python CLI: it never clears the expected names, so explicit `0` permits an empty non-local ManagedCluster target only when no name is expected, and a positive value enforces that minimum count beside the names. `allow_zero_managed_clusters` likewise resolves to false whenever names are expected |
| `skip_managed_cluster_expectations` | bool | `false` | Request the audited waiver of the expected ManagedCluster **name** check (never the count floor). Requires `managed_cluster_expectation_waiver` |
| `managed_cluster_expectation_waiver.scope` | `activation`, `post_activation`, `both`, or null | null | Name check the waiver covers; required when `skip_managed_cluster_expectations` is true. Restore-only refuses every scope (`waiver_expected_names_empty`): it records no expected name |
| `managed_cluster_expectation_waiver.actor` | str | `""` | Who requests the waiver; non-empty when requested |
| `managed_cluster_expectation_waiver.reason` | str | `""` | Why the waiver is requested; non-empty when requested |
| `managed_cluster_expectation_waiver.request_id` | str or null | null | Optional change or ticket reference; cannot be empty when set |
| `migration_cleanup_repair.actor` | str | `""` | Audited acknowledgement of a journaled Restore cleanup in `recovery_required`: who requests it. Naming any `migration_cleanup_repair` field requests it, and then all are required: non-empty `actor` and `reason`, a non-empty `inspected_evidence` list, and the UUID `run_id` and `operation_id` the recovery error names. Accepted only in `recovery_required` after a fresh read proves the journaled Restore absent; clear it once the cleanup is repaired, since a repeated request is then refused |
| `migration_cleanup_repair.reason` | str | `""` | Why the cleanup repair is requested |
| `migration_cleanup_repair.inspected_evidence` | list[str] | `[]` | References to the evidence the operator inspected |
| `migration_cleanup_repair.run_id` | str | `""` | The UUID run ID the recovery error names |
| `migration_cleanup_repair.operation_id` | str | `""` | The UUID operation ID the recovery error names |
| `restore_only` | bool | `false` | Set by `playbooks/restore_only.yml`; direct role invocations must set it explicitly |

A direct role invocation validates operator inputs before ordinary phase mutations. Finalization prepares its inputs and identity read-only before phase entry; any recorded Argo CD re-pause obligation still precedes Backup proof and ordinary phase work. A direct invocation of the `activation`, `post_activation`, or
`finalization` role validates these operator inputs at the role's own entry, restores the ManagedCluster
expectation the checkpoint recorded, and refuses a waiver whose scope has no expected name. In
execute mode `activation` and `post_activation` also refuse when no expectation is recorded and
`min_managed_clusters` is unset; `finalization` does not. A `validate` entry stays non-mutating.
The waiver and repair inputs are rejected in `validate` mode and for the standalone decommission
playbook.

With the checkpoint enabled, a direct invocation of the `activation`, `primary_prep` or
`post_activation` role first compares the hub contexts and fresh live `kube-system` Namespace
UIDs, with the operation, against the identity the checkpoint is bound to. The comparison is
read-only and runs before checkpoint entry, Argo CD re-pause recovery and any other hub read
or write, in `execute`, `dry_run` and `validate` and in native check mode, so a hub context
that now names another cluster is refused before anything is written to a hub or the
checkpoint. Executing finalization performs the same comparison before checkpoint entry or
recovery mutations, native check mode included. The comparison is against the checkpoint as
recorded: `checkpoint.reset` and `checkpoint.reset_from` cannot excuse a mismatch there in any
mode, previews included. Only the preflight identity barrier of an executing `switchover` or
`restore_only` run applies a reset and rebinds the checkpoint. In `dry_run` mode and check mode
that barrier refuses `checkpoint.reset: true`, because a preview discards nothing and would report
the phases of the old run; plain `validate` accepts it. `checkpoint.reset_from` rewinds only on the
recorded cluster UIDs: over another cluster, or over a checkpoint of another schema, it is refused at
the barrier in every mode, and only `checkpoint.reset: true` moves the checkpoint (see
[Checkpoint Resume And Reset](artifact-schema.md#checkpoint-resume-and-reset)).
At a later phase the role's own checkpoint entry applies `checkpoint.reset_from` to the completion
markers only and keeps the recorded identity; `checkpoint.reset: true` resets nothing there. So the
same entry, with or without the directive, and the next role still pass on the same hubs. The
exception is a completed `finalization`: its read-only assessment is refused while `checkpoint.reset`
or `checkpoint.reset_from` is set. No
input changes the binding at a later phase: not a `cluster_uid` in `acm_switchover_hubs`, not a
supplied `acm_switchover_hub_identities`. An executing entry over a checkpoint that records no
identity, or over no checkpoint at all, is refused before any write with either directive, as it is
without one: run `preflight` (`tasks_from: identity_barrier`) first. A migration journal without a
recorded identity belongs to no known hub, so the way out is `preflight` with
`checkpoint.reset: true`, which discards the journal. Earlier builds could empty the recorded
cluster UIDs when a directive was set at a direct role entry; such a checkpoint names no hub and is
refused in the same way. The comparison covers schema `"2.0"` only, so an enabled checkpoint with
another `schema_version` is refused too, in every mode the comparison runs in; run `preflight` with
`checkpoint.reset: true`. The preflight barrier refuses such a checkpoint in the same way (#646).
A checkpoint recorded by another version of the collection is refused too. One recorded without a
version, as builds before #646 did, is accepted.
The comparison does not ask for a completed `preflight`. Plays that enter `activation`,
`post_activation` and `finalization` directly after `preflight` (`tasks_from: identity_barrier`)
record a migration journal and no completed `preflight`, and pass it on a first entry and on a
retry. `primary_prep` and the preflight barrier still refuse to run over a journal without their
own completed marker.
That refusal happens at a phase role entry, which a direct role entry reaches in every mode. A
shipped `validate` run ends after preflight, reaches no phase role entry and makes no such
comparison.
In `dry_run` and `validate`, `acm_switchover_test_overrides.non_live_hub_identities` stands in
for the live reads, as at the preflight barrier. The shipped playbooks have proved the identity
at preflight already, so a playbook run repeats this read-only comparison at each of these role
entries. Their failure rescue runs the same comparison again before any recovery write: the
Argo CD resume, the checkpoint rewind to `primary_prep` and the migration-journal rescue. It
covers the hubs the playbook's own routing sends those writers to, named as a literal list in
the rescue task (both hubs in `switchover.yml`, the secondary in `restore_only.yml`), not only
the hubs the operation binds: a restore-only operation, whose checkpoint records no primary hub
identity, is refused there, and so is an enabled checkpoint that records no identity yet. If it
is refused, the rescue fails at that point and makes none of those writes, on either hub,
whether a role entry refused or an ordinary phase failure met a hub that has since changed or
cannot be read. The refusal keeps the original error and says that Argo CD Applications paused
earlier in the run stay paused. Restore access to the hubs the checkpoint records first, then choose:

- **Retry the operation.** Do not resume the Applications. The refused rescue did not rewind the
  checkpoint, so a retry skips a completed `primary_prep`, where the switchover pause runs, and a
  retry under a migration journal pauses them only when a re-pause marker is recorded. Before the
  retry, verify that auto-sync is still off for every Application the run paused (both hubs for a
  switchover, the secondary for restore-only), and restore the pause where it is not. Do not rely
  on the retry to check this.
- **Abandon the operation.** Only then resume them with `playbooks/argocd_resume.yml` after review.

The same choice applies when a role entry refused but the hubs answer again for the rescue's own
comparison. The rescue still makes none of those writes, and with Argo CD management on, the
reported failure says so and gives the same guidance.

The refusal comes from the rescue's own live reads, not from a play variable, so a static value of a public input (an
`acm_switchover_*` extra var, an inventory or vars-file value) cannot re-enable those writes,
and the playbooks reject a supplied `_acm_role_entry_identity_refused` (in `dry_run` and
`validate`, `non_live_hub_identities` stands in for the live reads here as well;
`acm_switchover_argocd_mock_apps` is refused in `execute` mode from any variable source, #517).
The proof is untagged like the writers, so no `--tags`
or `--skip-tags` selection, `ANSIBLE_RUN_TAGS` and `ANSIBLE_SKIP_TAGS` included, runs a writer
without it. Reserved internal variables (`_acm_*`, `_argocd_*`, `_checkpoint_*` and the listed
internal results, including `-e _argocd_discover_hub=primary` in `restore_only.yml` and
`-e _argocd_resume_effective_hubs`, whether literal or templated) supplied as extra vars are
refused before any recovery write or protected decision (#517). Templated `acm_switchover_hubs`
and templated `acm_switchover_execution.checkpoint.enabled` (including templated
`acm_switchover_execution` or `checkpoint` mappings) supplied via `-e` are also refused before
any hub request, checkpoint mutation, or report write (#515; see
[Templated hub and checkpoint extra vars](#templated-hub-and-checkpoint-extra-vars)). Outside
those boundaries, three entry patterns are unsupported in 2.0 with enforcement deferred to 2.1
(#515): inventory, play, or vars-file templates whose result changes during the run (including
task-dependent `environment` templates), `--start-at-task` outside the `#517` cases, and
undocumented user-written `tasks_from` entries outside those cases. Writes made before the refusal, while the hub still answered as the bound cluster,
are not undone: `restore_only.yml`, for example, records the Argo CD pause `run_id` in the
checkpoint before activation. The comparison runs only when checkpointing is enabled: with the
checkpoint disabled there is no recorded identity and no comparison, at a role entry or in the
rescue. The checkpoint action's `proof_hubs` argument, which the rescue uses, refuses to run against
an enabled checkpoint outside check mode, before any checkpoint transition or write; with the
checkpoint disabled its success proves no earlier binding. `checkpoint.enabled` must be the boolean `true` or
`false` at these role entries and in the rescue: another value, such as the string `"true"`, is
refused before any hub read. A direct `primary_prep` entry refuses a restore-only operation, which
skips primary preparation.

### `acm_switchover_managed_clusters`

Optional mapping of managed-cluster names to direct kubeconfig data used for
klusterlet probing and remediation. When entries include `kubeconfig`,
preflight RBAC validation also checks the managed-cluster
`open-cluster-management-agent` permissions through that kubeconfig before
post-activation reaches klusterlet operations. It is never a ManagedCluster
expectation: as in the Python CLI, restore-only records no expected name, and
neither the names nor the count floor is derived from this mapping.

| Key | Type | Default | Description |
|-----|------|---------|-------------|
| `<cluster>.kubeconfig` | str | optional | Managed-cluster kubeconfig path for direct klusterlet probe/remediation and managed-cluster RBAC validation. One file; a path containing `:` is refused (`kubeconfig_path_unsupported`) |
| `<cluster>.context` | str | optional | Managed-cluster kubeconfig context. If omitted, the file's `current-context` is used and must name exactly one context (`context_ambiguous` otherwise); a named context that does not exist is `context_missing` |

The mapping says which clusters the collection inspects directly; it is not proof
of which cluster a context reaches. Before the klusterlet modules read anything
through a mapped context, they validate the mapped file (the same size, YAML and
structure rules as the Python CLI, plus first-wins for identical duplicate names
and `kubeconfig_duplicate_conflict` for differing ones). They then require the
selected context's `cluster.server` to equal the ManagedCluster's own
`spec.managedClusterClientConfigs[].url`, read fresh from the secondary hub. A
different host is `target_identity_mismatch`; the same host with a different
scheme, port or path is `endpoint_mismatch_unverified`; a missing URL is
`endpoint_unavailable`. Each failure fails that cluster only, before any
managed-cluster client is built. See `docs/operations/usage.md`
(Post-activation klusterlet remediation, Endpoint identity).

### `acm_switchover_features`

| Key | Type | Default | Description |
|-----|------|---------|-------------|
| `manage_auto_import_strategy` | bool | `false` | Temporarily set ACM 2.14+ auto-import strategy for activation |
| `token_expiry_warning_hours` | int | `4` | Preflight warns when a hub kubeconfig token expires within this many hours, as the Python CLI does at 4 hours |
| `skip_observability_checks` | bool | `false` | Explicitly bypass Observability preflight, primary prep, post-activation, and old-hub finalization checks, except the critical preflight `thanos-object-storage` Secret check, which runs whenever preflight runs and the secondary hub has the observability namespace. Observability failures are blocking by default when this is `false`. On a resume past preflight, adding it is honoured from the resumed phase on and dropping it is refused when the run started with it while Observability was detected (see [Observability on a resume](#observability-on-a-resume)) |
| `skip_gitops_check` | bool | `false` | Skip read-only GitOps marker checks |
| `skip_rbac_validation` | bool | `false` | Skip RBAC self-validation in preflight |
| `disable_observability_on_secondary` | bool | `false` | Deprecated compatibility setting; old-hub MCO deletion is now automatic when keeping the old hub as secondary |
| `argocd.manage` | bool | `false` | Pause ACM-touching Argo CD Applications during switchover; blocks ApplicationSet-managed child apps, child apps whose parent Application can restore auto-sync, unknown Application impact, and failed post-patch pause verification |
| `argocd.resume_on_failure` | bool | `false` | Best-effort resume of Applications paused by the current run if switchover fails. Without a migration journal a switchover retry rewinds to `primary_prep` (restore-only resumes the secondary Applications without rewinding checkpoint phases); with one it records a durable re-pause marker first, never rewinds, and the retry re-pauses before further phase work (requires `checkpoint.enabled`) |
| `klusterlet.strict_remediation` | bool | `false` | Module-level immediate failure toggle for klusterlet remediation. The role still fails after the post-remediation re-check when remediation failed or klusterlets remain on the wrong hub |

### `acm_switchover_execution`

| Key | Type | Default | Description |
|-----|------|---------|-------------|
| `mode` | `execute`, `validate`, `dry_run` | `execute` | Runtime mode. A template such as `"{{ run_mode }}"` behaves like the mode it renders, in the roles and in the checkpoint. Checkpoint tasks refuse any other value, and a template that renders to `omit`, and save nothing. A mode left out of a supplied `acm_switchover_execution`, or rendered to `omit`, is refused at the entry (see [Supplying a settings dictionary](#supplying-a-settings-dictionary)). When the whole dictionary is not supplied to a direct `argocd_manage` or `rbac_bootstrap` invocation, `playbooks/argocd_resume.yml` or the standalone decommission, the mode is `dry_run`, because those define no default execution dictionary. `validate` runs the checkpoint preflight (loading and verifying checkpoint state, including hub-identity binding) along the same path used by `execute`, but does not persist checkpoint transitions or perform mutations — so misconfigured checkpoints fail fast before any execute-mode run. `dry_run` also does not persist checkpoint transitions. In `validate` and `dry_run` no role writes to a cluster or writes durable local state: the writes run only in `execute`, or the role refuses the mode before any of them (decommission and the finalization old-hub Observability adapter refuse `validate`). Access reviews (never persisted) and report artifacts are the only objects and files a preview still creates. `validate` and `dry_run` results report what was planned, never a skipped write as applied (see [Preview results](#preview-results-validate-and-dry_run)). A direct `primary_prep` entry refuses any other mode before its first checkpoint action. Direct `decommission` and `argocd_manage` entries reject unknown modes before any API request, including under native check mode. `rbac_bootstrap` and `playbooks/argocd_resume.yml` refuse `validate` and any unknown mode before any read, as the Python CLI refuses `--validate-only` with `--setup` or `--argocd-resume-only`. Native Ansible check mode is non-mutating even when this is `execute`: it runs the execute branch, writes go to the API server as server-side dry runs (`kubernetes.core.k8s_scale` sends none), and published role results (`acm_switchover_pause_backups_result.changed`, `acm_switchover_restore_activation_result.changed`, the Argo CD `paused`/`restored` counts) report the would-change verdict under `--check`. The `old_hub_action: secondary` finalization adapter (`disable_old_hub_observability.yml`) refuses `mode: validate` explicitly, before any read or delete: its shared MultiClusterObservability teardown has no non-mutating validate path. |
| `verbose` | bool | `false` | Enable verbose collection output where roles expose additional debug detail |
| `force` | bool | `false` | Operator override flag reserved for compatibility with Python CLI state-reset workflows |
| `report_dir` | str | `./artifacts` | Directory for JSON report artifacts; validated by the safe-path policy. A report path that resolves to the checkpoint (`checkpoint.path`) or one of its lock files is refused before the file is touched (see [artifact-schema.md](artifact-schema.md#report-and-summary-paths-never-alias-the-checkpoint)) |
| `checkpoint.enabled` | bool | `false` | Enable file-backed phase checkpointing. Required (`true`) in execute mode for the `activation` role, which records the R4-04 migration journal in the checkpoint before any Restore mutation and refuses to run without it (the `switchover` and `restore_only` playbooks refuse at the identity barrier, before any phase mutates anything; the shipped `examples/group_vars/all.yml` enables it), and for the `old_hub_action: secondary` finalization adapter's MultiClusterObservability teardown, which persists a durable identity map before its guarded delete and refuses to run without it — the default `false` now fails that path closed with an explicit message before any read, instead of failing opaquely mid-teardown. |
| `checkpoint.backend` | str | `file` | Checkpoint backend; only `file` is currently supported |
| `checkpoint.path` | str | `.state/switchover.json` | Checkpoint JSON path; validated by the safe-path policy before controller-side reads or writes. Report and summary writers refuse a destination that resolves to this file or one of its lock files, whether or not checkpointing is enabled |
| `checkpoint.reset` | bool | `false` | Start a fresh checkpoint from `preflight` and ignore existing checkpoint content. Applies at the executing `preflight` identity barrier, which refuses it in `dry_run` mode and check mode. At a later phase it resets nothing, and a completed `finalization` is refused while it is set |
| `checkpoint.reset_from` | phase name or empty string | `""` | Remove the named phase and every downstream phase from `completed_phases`. It rewinds only on the recorded cluster UIDs: the `preflight` barrier refuses it over other ones, whichever phase it names, and over a checkpoint of another schema or collection version. At a later phase the recorded hub identity stays as it is, and a completed `finalization` is refused while this is set. With a migration journal, `activation`, `post_activation`, or `finalization` keeps and revalidates it (for example `post_activation` re-runs post-activation when a completed `post_activation` marker lacks its evidence), and `preflight` or `primary_prep` is refused |
| `concurrency.klusterlet_probe_workers` | int | `10` | Maximum concurrent klusterlet probe workers (at most 32); set to `1` for sequential probing |
| `concurrency.klusterlet_remediation_workers` | int | `10` | Maximum concurrent klusterlet remediation workers (at most 32); set to `1` for sequential remediation |
| `timeouts.klusterlet_request_seconds` | int | `30` | Per Kubernetes API request timeout for direct klusterlet probe/remediation calls |
| `timeouts.klusterlet_worker_seconds` | int | `180` | Worker future timeout window for each parallel klusterlet probe/remediation batch |
| `timeouts.klusterlet_recheck_seconds` | int | `300` | Total post-remediation wait for klusterlet hub secret convergence before failing persistent wrong-hub results |
| `timeouts.klusterlet_recheck_interval_seconds` | int | `10` | Poll interval for post-remediation klusterlet hub secret convergence checks |

The full variable name is `acm_switchover_execution.checkpoint.reset_from`.
Checkpoint `reset_from` accepts `preflight`, `primary_prep`, `activation`, `post_activation`, or `finalization`.
When `playbooks/argocd_resume.yml` loads a checkpoint to recover a missing
Argo CD `run_id`, the checkpoint must contain operation identity data with hub
contexts and live cluster UIDs. The playbook re-reads `kube-system` namespace
UIDs and fails before resume patches if the live hubs do not match. Supplying an
explicit `acm_switchover_argocd.run_id` or `acm_switchover_execution.run_id`
preserves the existing explicit-run-id path and skips checkpoint loading.

### Test-only non-live hub identities

`acm_switchover_test_overrides.non_live_hub_identities` is an explicit test
fixture contract for `validate` and `dry_run` only. It may supply a non-empty
`cluster_uid` for each required hub while those non-live modes avoid API reads.
Do not set it for an operator run: `execute` ignores it, including native
Ansible check mode, and instead reads fresh live `kube-system` Namespace UIDs.
Public facts, registered variables, cached values, and
`acm_switchover_hubs.<role>.cluster_uid` never satisfy the identity barrier.

For a normal two-hub operation, both trusted UIDs must differ. Restore-only
requires only the secondary UID. Neither `checkpoint.reset` nor
`checkpoint.reset_from` changes this identity rule.

### Argo CD management safety

For direct `argocd_manage` resume, set public `acm_switchover_argocd.mode` to
`resume` and pass `_argocd_discover_hub: primary` or `secondary` in the `vars:`
on the `include_role` task. The selector is role-scoped. Supplying it as an
extra variable is refused (#517). Direct pause and discovery still default to
`primary`. The selected hub requires a named kubeconfig and context in
`acm_switchover_hubs`, including when preview still reads from the cluster. The
standalone resume playbook supplies its own selector for each role invocation.

```yaml
- name: Resume Argo CD auto-sync on the secondary hub
  ansible.builtin.include_role:
    name: tomazb.acm_switchover.argocd_manage
  vars:
    acm_switchover_argocd:
      mode: resume
      run_id: "{{ recorded_argocd_run_id }}"
    _argocd_discover_hub: secondary
```

Entering `roles/argocd_manage/tasks/pause.yml` or `resume.yml` directly via
`tasks_from` in `execute` mode without that role entry's own discovery is
refused (#517). The mock Application list `acm_switchover_argocd_mock_apps` is a
preview fixture: it is honored only from play or role variables in `dry_run` or
`validate`, and any `execute` run, native check mode included, refuses it
regardless of variable source (#517).

When `acm_switchover_features.argocd.manage` is `true`, the collection refuses to patch unsafe Applications. The switchover checks the Applications of both hubs for the blockers below before the first pause, and a run refused by that first check pauses none. Two refusals can come later, when the pause of a hub starts, and on the secondary hub they leave the primary hub's Applications paused: a blocker that appeared since the first check, because each hub is discovered again before its pause, and the refusal to overwrite the saved sync policy of another run. Remove the blocker or clean up the earlier pause and retry, or resume with `playbooks/argocd_resume.yml`. Applications owned by an ApplicationSet block the run when they touch ACM resources, also when their auto-sync is off, because the parent controller can revert child changes. Remediate by pausing or updating the parent ApplicationSet, generator, or template before retrying.

An auto-sync Application that touches ACM resources also blocks the run when it is a child of another Application (app-of-apps) that can turn its auto-sync back on: an Application on the same hub that may be its parent has auto-sync on, or the child names a parent that could not be identified on that hub. An Application may be the parent when its `status.resources` lists the child, or when the child's `argocd.argoproj.io/tracking-id` annotation, `argocd.argoproj.io/instance` label, or generic `app.kubernetes.io/instance` label names it. The generic label blocks only when an Application with that name has auto-sync on. Do what the message says, then retry. Leave `acm_switchover_argocd.namespace` unset for a pause: with discovery limited to one namespace, a child that names its parent without a namespace is always refused, because the parent can be an Application in another namespace. A resume also reads the whole hub unless the variable is set. The `argocd_discovery_namespaces` in the checkpoint are written only for older versions; a resume uses only their hub names, which say where Argo CD was found at the first pause and can miss a hub that a re-pause paused. The rules and their limits are described under [Managed pause safety checks](../../../../docs/operations/usage.md#argo-cd-detection-and-management).

Auto-sync is off when `spec.syncPolicy.automated` is absent or null, or when `automated.enabled` is the boolean `false`; such an Application is not paused, is not counted by the preflight advisory, and blocks the run only in the ApplicationSet case above.

Auto-sync Applications also block when `status.resources` is missing, empty, or malformed because the role cannot rule out ACM impact. Refresh or sync the Application until Argo CD reports its resources, or inspect and pause it manually. The role judges an Application by the resource list Argo CD last reported; Argo CD has no field that says whether that list is still current. After patching in `execute` mode, the role re-reads each Application and fails if `spec.syncPolicy.automated` remains enabled. Under native check mode the patch is a server-side dry run that stores nothing, so the re-read is skipped. In `validate` and `dry_run` nothing is patched; the summary counts the plan instead (see [Preview results](#preview-results-validate-and-dry_run)).

Resume is fail-closed on unresolved obligations (ADR-0001; see `coexistence.md`):

- `acm_switchover_argocd.run_id` is the obligation signal. It is minted only
  after pause-mode discovery confirms Argo CD is installed, and checkpoints
  persist it without the `acm_switchover_execution.run_id` fallback — a
  non-empty value means a pause may have landed.
- Resume fails when that run_id is set but Application discovery reports Argo
  CD absent (or errors); a silent no-op would drop the resume obligations.
  Restore API visibility and retry. The gate is per-hub: when the checkpointed
  discovery-namespaces map carries per-hub evidence, a hub with no recorded
  pause discovery is skipped so the other hub is still resumed; the standalone
  playbook attempts both hubs and aggregates failures at the end.
- Resume never patches `spec.syncPolicy` without a recoverable
  `acm-switchover.argoproj.io/original-sync-policy` annotation. A matching
  pause marker with a missing or empty policy annotation fails the phase;
  Applications paused by the Python tool (whose policy lives in the Python
  state file) must be resumed with `acm_switchover.py --argocd-resume-only`.
- An `original-sync-policy` annotation without its `paused-by` marker is
  reported and left untouched — ownership cannot be established.

## Preflight Result Facts

| Variable | Type | Description |
|----------|------|-------------|
| `acm_switchover_validation_results` | list[dict] | Accumulated preflight findings |
| `acm_switchover_preflight_summary.passed` | bool | False when any critical finding fails |
| `acm_switchover_preflight_result.report` | dict | Structured preflight report payload |
| `acm_switchover_preflight_result.path` | string | Path to the written JSON report |
| `acm_switchover_expected_managed_cluster_names` | list[str] | Non-local ManagedCluster names observed on the primary during preflight, derived only from a positively complete strict read (an unreadable, incomplete, nameless or duplicate inventory fails preflight as `preflight-managed-cluster-inventory`); empty for restore-only because no primary is available |
| `acm_switchover_expected_managed_cluster_count` | int | Count derived from `acm_switchover_expected_managed_cluster_names`; restore-only records `0` here but still requires a restored non-local ManagedCluster unless `min_managed_clusters: 0` is set explicitly (activation and post-activation) or, for post-activation only with the minimum omitted, `allow_zero_managed_clusters` is enabled |
| `acm_switchover_primary_has_observability` | bool | Effective primary Observability detection after `skip_observability_checks`; persisted in checkpoints and restored automatically at skipped preflight and direct `primary_prep`, `activation`, `post_activation`, and `finalization` role entries when not explicitly set by the caller (Observability tasks are skipped when `skip_observability_checks: true`) |
| `acm_switchover_secondary_has_observability` | bool | Effective secondary Observability detection after `skip_observability_checks`; persisted in checkpoints and restored automatically at skipped preflight and direct `activation`, `post_activation`, and `finalization` role entries when not explicitly set by the caller (Observability tasks are skipped when `skip_observability_checks: true`) |

## Execution Phase Result Facts

Each role publishes a typed result fact. All facts persist in play scope and are aggregated into `switchover-report.json`.

| Variable | Phase | Key Fields |
|----------|-------|------------|
| `acm_switchover_primary_prep_result` | primary_prep | `phase`, `status`, `changed`; a preview adds `preview: true` and `reason` (the mode). The step results are separate facts: `acm_switchover_pause_backups_result` (`changed`, `operation`), `acm_switchover_auto_import_result` (`changed`, `disabled_clusters`, `status`, `target_strategy`), `acm_switchover_observability_scale_result` (`changed`, `scaled`; set only when Observability is present) |
| `acm_switchover_activation_result` | activation | `status`, `changed`, `method`, `restore`, `patch`, `disable_auto_import_clear` (the #600 step's result: `changed` and `cleared`, `would_clear` in check mode, or `skipped` and `reason` in a preview), `immediate_import` |
| `acm_switchover_post_activation_result` | post_activation | `status`, `changed`, `summary.passed`, `summary.total`, `summary.pending`, `klusterlet_probe`, `klusterlet_remediation` |
| `acm_switchover_finalization_result` | finalization | `status`, `changed`, `old_hub_action` |

### Preview results (validate and dry_run)

Outside `execute`, a role writes nothing, and every result it publishes reports what was
planned rather than what was applied. `execute` output is unchanged: the preview keys below
appear only in `validate` and `dry_run`. Where a preview reads nothing, `planned` says only
that execute would run the step.

| Fact | Preview values |
|------|----------------|
| `acm_switchover_primary_prep_result` | `status: pass`, `changed` (would-change, as below), `preview: true`, `reason: <mode>` |
| `acm_switchover_pause_backups_result` | `changed` = would-change (an action other than `none` is planned), `operation` (the plan), `applied: false`, `reason: <mode>` |
| `acm_switchover_auto_import_result` | `changed: false`, `disabled_clusters: []`, `status: skipped`, `reason: <mode>`, `planned: true` (execute would read ManagedClusters and annotate every non-local one that lacks the marker; the preview does not read them), `target_strategy` |
| `acm_switchover_observability_scale_result` | `changed: false`, `scaled: false`, `planned` (a compactor StatefulSet was discovered and would be scaled to 0), `reason: <mode>` |
| `acm_switchover_argocd_summary`, `acm_switchover_argocd_summary_by_hub.<hub>` | `paused` and `restored` stay applied counts (0), plus `planned_pause` and `planned_resume`: the Applications discovery found that execute would pause (auto-sync on) or restore (paused by the current run_id with a recoverable policy). A preview pause changes nothing, so a later preview resume counts only Applications already paused by that run_id. Mock mode counts every mock Application, as its execute summary does |
| `acm_switchover_rbac_bootstrap_result` (`dry_run`; validate is refused) | `assets_applied: []`, `planned_assets`, `generated_kubeconfig: ""`, `generated_kubeconfigs: {}`, `planned_kubeconfigs` (role to path; `{}` unless `generate_kubeconfigs`) |

In `dry_run` this changes values the collection published before #284: the compactor result
reported `scaled: true` and the RBAC result listed the plan as `assets_applied` with the
kubeconfig paths it would write, although nothing was scaled, applied or written. The
switchover report's `argocd.summary` aggregates the applied `paused`/`restored` counts only.

### post_activation summary fields

| Field | Type | Description |
|-------|------|-------------|
| `summary.passed` | bool | True when all clusters are joined and available |
| `summary.total` | int | Total number of ManagedClusters evaluated |
| `summary.pending` | list[str] | Names of clusters not yet joined or available |
| `klusterlet_probe.results` | list[dict] | Per-cluster klusterlet hub comparison results |
| `klusterlet_probe.wrong_hub_clusters` | list[str] | Clusters whose klusterlet kubeconfig still points at a different hub (a different host; the only result that is remediated) |
| `klusterlet_probe.unverified_clusters` | list[str] | Clusters whose hub endpoint could not be proven (for example `endpoint_mismatch_unverified`, `expected_endpoint_unavailable`, `client_endpoint_mismatch`); also listed in `failed_clusters`, and never remediated |
| `klusterlet_probe.skipped_clusters` | list[str] | Clusters skipped because direct klusterlet probing could not run, commonly because no managed-cluster kubeconfig was supplied |
| `klusterlet_remediation.results` | list[dict] | Per-cluster remediation steps and status |
| `klusterlet_remediation.failed_clusters` | list[str] | Clusters where remediation failed; non-empty fails post-activation after the klusterlet re-check |

### post_activation input variables

| Variable | Type | Default | Description |
|----------|------|---------|-------------|
| `acm_switchover_managed_clusters` | dict | `{}` | Optional managed-cluster kubeconfigs used for preflight managed-cluster RBAC validation plus klusterlet probe and remediation |
| `acm_switchover_execution.concurrency.klusterlet_probe_workers` | int | `10` | Maximum concurrent klusterlet probe workers (at most 32); set to `1` for sequential probing |
| `acm_switchover_execution.concurrency.klusterlet_remediation_workers` | int | `10` | Maximum concurrent klusterlet remediation workers (at most 32); set to `1` for sequential remediation |
| `acm_switchover_execution.timeouts.klusterlet_request_seconds` | int | `30` | Per Kubernetes API request timeout for direct klusterlet probe/remediation calls |
| `acm_switchover_execution.timeouts.klusterlet_worker_seconds` | int | `180` | Worker future timeout window for each parallel klusterlet probe/remediation batch |
| `acm_switchover_execution.timeouts.klusterlet_recheck_seconds` | int | `300` | Total post-remediation wait for klusterlet hub secret convergence before failing persistent wrong-hub results |
| `acm_switchover_execution.timeouts.klusterlet_recheck_interval_seconds` | int | `10` | Poll interval for post-remediation klusterlet hub secret convergence checks |
| `acm_switchover_features.klusterlet.strict_remediation` | bool | `false` | Module-level immediate failure toggle. Leave `false` for the role's normal remediation, re-check, then fail behavior |

Post-activation klusterlet probing is stricter than best-effort status logging:
wrong-hub klusterlets are remediated, probed again, and then fail the role if
they still point at the wrong hub or if remediation reported failed clusters.
Clusters without entries in `acm_switchover_managed_clusters` are skipped for
direct klusterlet probing/remediation because the collection has no managed
cluster kubeconfig to reach them. That skip is non-fatal only when
ManagedCluster readiness already passed; if the cluster is still pending, the
ManagedCluster verification result remains the blocking failure.

Remediation re-proves each requested cluster in the same invocation and changes
only the clusters it has just found `wrong_hub`; the requested names authorize
nothing. If any requested cluster is `failed` or `unverified`, no cluster in the
batch is changed, and the wrong-hub peers report
`remediation_blocked_by_unproven_cluster`. The module then fails whatever
`klusterlet.strict_remediation` says; that toggle still governs only failures of
attempted mutations. Refusal results carry a `detail` field with the mapped path and
entry locations, never file content.

Spoke clients are built from a snapshot of the mapped context, captured once per module
invocation; the mapped files are not read again. The selected user and cluster must meet
these rules, or the cluster is unverified before any client exists:

- every file-backed credential (`certificate-authority`, `client-certificate`,
  `client-key`, `tokenFile`) is read once, when the cluster is selected, and must be a
  regular, non-empty file within the kubeconfig size limit. A credential path that is
  itself a symbolic link (its parent directories resolve normally), a directory, FIFO or
  device, or an empty, oversized or unreadable file is refused (`credential_symlink`,
  `credential_not_regular`, `credential_empty`, `credential_oversized`,
  `credential_unreadable`). Relative paths resolve against the file that defined the entry;
- an inline `token` wins over `tokenFile`. A token file is read as strict UTF-8 with
  trailing whitespace removed. An empty token, an empty `*-data` field, or `*-data` that is
  not valid base64 is refused;
- a user with an `exec` credential plugin or an `auth-provider` is refused
  (`exec_credential_unsupported`, `auth_provider_unsupported`): their credentials are
  produced when the client is built, outside anything that was checked. A context that
  names a user that does not exist, a user without a usable credential (a token, a basic
  username/password pair, or a client certificate with its key), or a malformed basic pair
  is refused (`credential_unsupported`): an anonymous client is never built;
- TLS verification must be provable: `insecure-skip-tls-verify` must be absent or the
  boolean `false` (the Kubernetes client treats the string `"false"` as true), and an `http`
  server, `tls-server-name` or `proxy-url` is refused (`tls_verification_unproven`).

A worker that misses `timeouts.klusterlet_worker_seconds` is still a failure, but the
module waits for it and reports what it really did (`changed`, `steps`,
`completed_after_timeout: true`); the private credential directory is removed only after
every worker has finished.

Klusterlet worker future timeouts are treated as failed cluster results even when
`klusterlet.strict_remediation` is `false`, because a timed-out worker means the
module could not establish the cluster's post-switchover state.

When `acm_switchover_features.skip_observability_checks` is `false` and
Observability is detected, Observability failures block the workflow by default:
Thanos scale-down in `primary_prep`, post-activation scale-up/readiness/restart
verification, and old-hub Observability termination in `finalization` must
succeed. Set `skip_observability_checks: true` only as an explicit bypass when
Observability will be handled separately.

In `execute` mode, `primary_prep` waits up to 300 seconds for the scaled-down Thanos compactor
StatefulSet to report no replicas. It then checks that no compactor Pod is left, for up to 30
retries, 10 seconds apart. Neither limit is configurable. Check mode does not wait.

In `execute` mode, `post_activation` first waits until the `observability-observatorium-api`
Deployment and the `observability-thanos-compact` StatefulSet both exist. Each pass reads
both, for up to 60 retries, 10 seconds apart; the limit is not configurable. Check mode reads
both once and does not wait for them. If one is still missing in the last pass, the role fails and names it.
A failed read ends the wait at once, with a message that names the workload it could not read.
A reply that is not the requested workload, or has no valid `spec.replicas`, is a failed read.
In all these cases the role fails without scaling, restarting or waiting for Pods.

After the restart, the role waits again, for up to 60 retries, 10 seconds apart, until every
desired replica of both workloads is ready and the observatorium-api rollout is complete. Then it
waits for the Pods. A StatefulSet that has not created its Pod does not show in the Pod list, so
the role fails and names it in `workloads not ready` even when every listed Pod is healthy. The
published `acm_switchover_observability_check_result` (alias `acm_observability_check_result`)
lists the same workloads in `failures.not_ready_workloads`.

### Observability on a resume

Preflight checkpoints both the raw Observability detection for each hub
(`primary_observability_detected`, `secondary_observability_detected`) and the
effective decision after `skip_observability_checks` (`primary_has_observability`,
`secondary_has_observability`) in `operational_data`. A run that resumes past a completed
preflight keeps that decision, with two rules for a flag that changed (#635), the
same as the Python CLI:

- **Adding the flag is honoured from the resumed phase on.** `primary_prep` skips
  the Thanos compactor scale-down, `post_activation` skips the Observability
  verification, and `finalization` with `old_hub_action: secondary` skips the old
  hub's MultiClusterObservability deletion. Each affected role reports once that
  the flag was added on this resume and what it skips; the checkpoint is not
  rewritten. `finalization` with `old_hub_action: decommission` reports that the
  integrated decommission does not read the flag: its teardown follows
  `acm_switchover_decommission.has_observability`.
- **Dropping the flag is refused.** When the checkpoint records Observability as
  detected and skipped on either hub and the resume does not set the flag, the
  shipped playbooks fail after the identity barrier and Argo CD re-pause recovery,
  before the first phase and outside the failure rescue: nothing is resumed or
  reset, and nothing is written except by a pending Argo CD re-pause, which runs
  first and clears its marker. A direct `primary_prep`, `activation`,
  `post_activation` or `finalization` role entry refuses after the phase's
  checkpoint enter and Argo CD re-pause recovery (`finalization` also after its
  identity proof; `primary_prep` has no re-pause recovery), before any phase work
  and outside the phase rescue, so it records no failure and no Argo CD re-pause
  obligation. On an executing direct entry the checkpoint enter has already
  recorded the entered phase and, at the first executing phase of the run, the
  resume summary. The message names the hubs and the next step: set
  `skip_observability_checks: true` to keep the recorded decision, or, before
  activation only, start a new run with
  `acm_switchover_execution.checkpoint.reset: true` so preflight validates
  Observability; that discards this run's checkpoint, including a recorded
  migration journal. `validate` mode is not refused.
- **A checkpoint without raw detection** (written before #635) cannot show
  whether the flag was dropped. It resumes with its recorded decision unchanged,
  and the run reports once that a dropped flag cannot be detected for it and
  which Observability work runs or stays skipped on each hub.
- **A run that re-runs preflight** (`checkpoint.reset_from: preflight`, or a
  new checkpoint) through the shipped playbooks decides afresh from the flag it
  is given and is not refused, in `dry_run` too, where the old checkpoint facts
  are not overwritten. The playbook exempts only its own play: the phase roles
  are told by a variable of the playbook's phase block, not by a fact, so a
  preflight in an earlier play of the same `ansible-playbook` run exempts
  nothing. A direct role entry always decides from the checkpoint, so a custom
  play that runs preflight itself in `dry_run` and then enters the roles is
  refused when the old checkpoint records the bypass.
- **Restore-only after an Argo CD failure rescue:** the Python CLI's journal-free
  restore-only rescue sets the retry to re-run preflight, which then decides
  afresh; the collection keeps preflight complete, so a retry without the flag is
  refused there. Which side re-runs preflight on a resume is #587; until it is
  decided, set the flag again or rerun preflight with
  `checkpoint.reset_from: preflight`.

## Phase 6 Non-Core Input Variables

### `acm_switchover_decommission`

| Key | Type | Default | Description |
|-----|------|---------|-------------|
| `confirmed` | bool | `false` | Must be `true` to proceed outside `dry_run` mode |
| `interactive` | bool | `false` | Reserved for future interactive prompting |
| `has_observability` | `auto`, `true`, `false` | `auto` | Auto-detect `open-cluster-management-observability` by default; `true`/`false` force the observability deletion path on or off. Auto-detection fails closed on API errors; only a successful lookup with no namespace disables Observability deletion/checks. |
| `acknowledge_observability_not_migrated` | bool | `false` | Converts a *proven absent* destination-hub Observability install into a proceed for the MultiClusterObservability teardown, and nothing else. It never overrides an unverifiable or partially present destination, and it is refused when the gate would pass anyway. Valid only for an integrated switchover with `old_hub_action: decommission`; rejected in validate mode, with `restore_only`, and for the standalone decommission playbook. |

Decommission always re-checks matching Hive `ClusterDeployment` resources before
live non-local `ManagedCluster` deletion. Matching ClusterDeployments must have
`spec.preserveOnDelete=true`; unsafe values or unclassified Hive API lookup
errors, including a missing Hive API/CRD, stop the role before ManagedClusters
are deleted. A successful lookup with no matching ClusterDeployments is accepted.

Standalone decommission requires non-empty
`acm_switchover_hubs.primary.kubeconfig` and
`acm_switchover_hubs.primary.context`. The role refuses to rely on Ansible's
implicit or default kube context before any Kubernetes operation runs.
The standalone playbook defaults to `dry_run` when `acm_switchover_execution` is not
supplied. Before any other task it refuses a partly supplied settings dictionary and
`checkpoint.enabled: true` unless `checkpoint.path` is a non-empty string (see
[Supplying a settings dictionary](#supplying-a-settings-dictionary)). It rejects
unrecognized mode values before checkpoint entry or Kubernetes access.
The decommission role refuses `validate` outside native Ansible check mode.
Live `execute` requires checkpointing.

After the UID-guarded `MultiClusterHub` delete, decommission drains the remaining
ACM Pods in `open-cluster-management`, deciding ownership by owner chain against
the operator Deployment recorded with the teardown rather than by Pod name. By
default, the drain is bounded at 1200 seconds — 40 passes polled every 30 seconds.
Pods that still block the drain at the end of that budget, a drain pass that
cannot be read, and a recorded operator identity that no longer holds all fail
the role — in execute mode an inconsistent identity is first written as
`recovery_required` — matching the Python CLI's fail-closed behavior.

### `acm_switchover_rbac_bootstrap`

| Key | Type | Default | Description |
|-----|------|---------|-------------|
| `role` | str | `operator` | Role profile: `operator` (write), `validator` (read-only), or `both` |
| `include_decommission` | bool | `false` | Append decommission-scoped ClusterRole manifests for `ClusterDeployment` list safety validation plus `ManagedCluster`, `MultiClusterHub`, and `MultiClusterObservability` delete; valid with `role: operator` or `role: both`; baseline operator RBAC already grants `MultiClusterObservability` delete for normal old-hub finalization |
| `include_import_secret_read` | bool | `false` | Append the import Secret read extension (`deploy/rbac/extensions/import-secret-read/`: a ClusterRole and ClusterRoleBinding granting the operator service account `get` on `secrets` in every namespace); valid with `role: operator` or `role: both`. Needed on the new (secondary) hub when `acm_switchover_managed_clusters` entries carry a `kubeconfig`: klusterlet verification reads each cluster's `<cluster>-import` Secret there, and preflight refuses the run without the grant. With `validate_permissions`, the cluster-wide read is checked too |
| `generate_kubeconfigs` | bool | `false` | Generate kubeconfigs after manifest apply |
| `validate_permissions` | bool | `false` | Run `acm_rbac_validate` after apply |
| `token_duration` | str | `24h` | Token validity duration for generated service account kubeconfigs |
| `output_dir` | str | `./kubeconfigs` | Directory for generated service account kubeconfigs |

In execute mode, `rbac_bootstrap` checks the Observability namespace before applying
RBAC. When the namespace is absent, the role reports the skip and omits the
Observability Roles and RoleBindings. If enabled, permission validation skips the
Observability checks. A failed read stops bootstrap. On a hub without Observability,
leave the namespace absent so switchover can correctly detect that topology.

`rbac_bootstrap` requires `acm_switchover_hubs.primary.kubeconfig` and
`acm_switchover_hubs.primary.context`, the hub every read and write of the role targets (#714).
Unless both are non-empty strings (a vaulted string counts), the role refuses at its entry,
before any cluster read or write, in every mode and under native check mode, and the refusal
names the field, never its value. It never falls back to the kubeconfig's `current-context` or
to the default kubeconfig discovery, as `scripts/setup-rbac.sh` and `acm_switchover.py --setup`
never do. The entry check is untagged, like every task that reaches a cluster call, and each
call re-checks its own kubeconfig and context, so no tag selection skips it. A direct
`include_role` of `tomazb.acm_switchover.rbac_bootstrap` is refused the same way.

### `acm_switchover_discovery` / input facts

| Variable | Type | Default | Description |
|----------|------|---------|-------------|
| `acm_switchover_discovery.bridge_script` | str | `scripts/discover-hub.sh` | Bridge script used for kubeconfig context enumeration until full native discovery coverage |
| `acm_switchover_discovery_restore_state` | str | `none` | Observed restore state (e.g. `passive-sync`) |
| `acm_switchover_discovery_managed_clusters` | int | `0` | Number of non-local ManagedClusters registered |

## Phase 6 Result Facts

| Variable | Playbook | Key Fields |
|----------|----------|------------|
| `acm_switchover_discovery_result` | discovery | `playbook`, `hub_role`, `status` |
| `acm_switchover_decommission_result` | decommission | `phase`, `mode`, `status`, `substeps`; `refusal` (`reason`, `message`, `clusters`) is set for the detached-ManagedCluster refusal before any delete (`managed_clusters_not_detached` or `managed_cluster_inventory_unverifiable`) and for `managed_cluster_no_longer_detached` at a ManagedCluster delete (#629). A named read at a ManagedCluster delete that cannot be read fails as `unverifiable`, is recorded as a cluster left on the hub, and publishes `status: fail` with `refusal: {}` |
| `acm_switchover_rbac_bootstrap_result` | rbac_bootstrap | `phase`, `mode`, `role`, `assets_applied`, `generated_kubeconfig`, `generated_kubeconfigs`, `status`; `dry_run` adds `planned_assets` and `planned_kubeconfigs` (see [Preview results](#preview-results-validate-and-dry_run)); `validate` is refused |
