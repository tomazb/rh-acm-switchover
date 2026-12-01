# Preflight discovery freshness in execute mode

Approved by the operator on 2026-11-30 after Fable and Astra's design reviews.
Governing issue [#346](https://github.com/tomazb/rh-acm-switchover/issues/346).

## Scope

Collection preflight performs 16 ordinary resource reads, nine primary and
seven secondary, and one strict primary ManagedCluster read. The ordinary
reads apply inconsistent conditions to supplied fixture data. In execute
mode, each applicable read must use the configured hub. Validators must
consume the results selected for this invocation.

The clean worktree on `fix/346-preflight-live-discovery` started at head,
base, and merge base `4264f136aa95e37f7cb8850638bfe402a035822a`. The
protected runbook and `.claude/skills/` diff was empty. The slice covers
Collection preflight discovery, its consumers, their fixtures, and the
related documentation. Discovery in primary prep and finalization has
separate ownership, as do #347 and #381.

## Approaches

1. Keep the existing sequential tasks and calculate preview eligibility once
   for preflight. Collect private results and select validation inputs with
   the same source rule for all reads. This preserves request and failure
   order with small, repetitive changes in each task.
2. Define a role-local list and include a small read task file for each entry.
   This can share more YAML while keeping each read a separate task. It adds
   a task file and dispatch logic, and needs explicit placement of the strict
   ManagedCluster read before the ordinary ManagedClusterBackup read.

Choose approach 1. Ansible 2.16 runs the remaining items in a module loop
before reporting an item failure. Sequential tasks preserve the first
failure and its module message for the existing checkpoint rescue. They also
preserve the current placement of the strict ManagedCluster LIST before
ManagedClusterBackup discovery.

## Behavior

- Preflight uses its effective execution mode, which defaults to `execute`
  when the mode is omitted. Only explicit `dry_run` and `validate` allow
  fixture input. An unspecified fixture still triggers the corresponding API
  read. Execute and native Ansible check mode with execution mode `execute`
  perform every applicable read. A failed read stops discovery through the
  existing failure path.
- Preflight supplies its fixture-eligibility decision to the existing strict
  ManagedCluster reader. Its fixture key remains
  `acm_switchover_test_overrides.migration_reads.primary_managedclusters`,
  and the shared reader keeps its existing default for other callers.
  This aligns partially specified preflight execution settings with the
  preflight identity barrier's execute default.
- Each run starts with a fresh private result set. After checking
  applicability, validators use the supplied fixture only when the invocation
  allows it and that fixture is present. Otherwise they use the current API
  result. A skipped register and facts from an earlier invocation cannot
  satisfy a current read. The 16 legacy `acm_*_info` names remain test
  fixture inputs for preview runs. Preflight does not publish live discovery
  to those names.
- Restore-only skips primary requests and supplies empty ordinary primary
  inventories, including after a full run on the same host. The current
  invocation has no strict primary ManagedCluster result in restore-only.
  Version, namespace, Observability and its RBAC namespace fallback, and
  backup and restore validators use the selected results. Both ManagedCluster
  Backup checks that enumerate ManagedClusters read `resources` from the
  selected strict primary inventory. Remove its unused public copy. The
  ManagedCluster Backup checks keep their current outcome rules. Changes to
  the handling of unavailable inventory are tracked in #347.
- Preserve API kinds, namespaces, label selectors, hub connections, report
  shape, and checkpoint boundaries. Preserve the current handling of an
  unmapped kind. Python's existing fresh-read behavior remains in parity
  with Collection execute preflight. RBAC permissions, dependencies, and
  release certification are outside the slice.
- Private names separate supported fixtures from role-owned results and
  validators under the documented Ansible trust boundary. Ansible's
  precedence rules still govern arbitrary extra vars. Document the preview
  fixture inputs in the testing guide and distinguish them from operator
  inputs in the variable reference.

## Verification

Use a structural test of the execute eligibility and data flow on the
unchanged base before implementing. Enumerate execute fixtures that reach
preflight discovery, including inputs supplied by fixture helpers. Convert
that set to use the existing loopback API infrastructure. Keep intentional
preview fixtures, including one that reads a resource left unspecified.

The fake API advertises each tested kind and serves its resource LIST path.
Verify the LISTs and hub routing, the Velero label selector query, and a
validation result that distinguishes API data from a preview fixture. An
unmapped kind can return an empty result without a LIST, so an empty count
alone establishes neither request nor success. Cover a mapped empty LIST
and a failed LIST separately. Inject an early read failure and verify that
the next discovery request does not occur.

Exercise native check mode with execution mode `execute`, omitted mode,
the shipped entry points that reach full preflight, and restore-only with
all seven secondary reads and zero primary discovery requests. Include a
full run followed by restore-only on the same host to check result lifetime.
Keep all runtime verification on loopback APIs.

Run Collection unit, integration, and scenario tests, playbook syntax
checks, and the Collection build on minimum and current supported lanes.
Run the affected parity and documentation and CI guardrails. Check the
base-relative protected-file diff and record the verification and required
pre-creation review in the PR.
