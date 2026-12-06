# Collection preflight: thanos-object-storage Secret check

Approved by the operator on 2026-12-06.
Governing issue [#432](https://github.com/tomazb/rh-acm-switchover/issues/432).

Decisions taken: 1A (the skip flag does not bypass the check, in either form factor),
2A (an unreadable Secret read is a named critical result in both; in Python only the
Secret read is wrapped), and 3 yes (the two findings under Scope are filed as separate
parity issues by the orchestrator and are not fixed here). See
[Decisions for the operator](#decisions-for-the-operator).

## Scope

Add Python's preflight check for the `thanos-object-storage` Secret to Collection
preflight, with parity tests and documents. This commit adds only this file.

Branch `fix/432-collection-thanos-secret-check`. Base, head and merge base
`5d47f42fbca2b61c1eb063fec9873777012d405b` (`origin/ansible`). Clean tree, empty
protected-file diff. The fix needs no protected-file or `AGENTS.md` edit.

Size: a small change. About 80 lines of product code (one module option, one seam line,
one task file, one constant, ten lines of Python), 300 to 400 lines of tests, seven
documents.

### Issue facts re-checked at the base

Correct: the validator, its critical severity, its condition, and the matrix row
(`docs/ansible-collection/parity-matrix.md:98`). Wrong or incomplete:

1. **The skip flag does nothing to this check in Python.** `--skip-observability-checks`
   never reaches it (`_run_phase_preflight`, `acm_switchover.py:737-750`;
   `modules/preflight_coordinator.py:293-299`). See decision 1.
2. **Python does not handle an unreadable read.** `secret_exists`
   (`lib/kube_client.py:1006-1043`) is false only on 404. Any other failure raises and
   ends the run as `Unexpected error`, exit 1, with no summary and no recorded results.
   That fails closed, but not as a check result. See decision 2.
3. **`docs/reference/validation-rules.md` has no entry to update.** It documents input
   validation, plus one live check in section 8. This check becomes section 9.
4. **The Collection documents the flag as bypassing "Observability preflight" checks**
   (`ansible_collections/tomazb/acm_switchover/docs/variable-reference.md:99`).
5. Python also runs the check in restore-only.
6. All eight preflight fixtures set `skip_observability_checks: true`, and six have the
   observability namespace on the secondary hub.

RBAC needs no change. `get` on `secrets` in `open-cluster-management-observability` is
granted to and validated for the operator and validator roles on every surface:
`lib/rbac_validator.py:174-176,207-209`, `acm_rbac_validate.py`
(`*_HUB_NAMESPACE_PERMISSIONS`), `deploy/rbac/role.yaml` and its identical bundled copy,
and the Helm `templates/role.yaml:41-51,143-153`. `list` is not granted, so the read is
a named GET.

Found and left out (filed as separate parity issues per decision 3):

- With the flag set, the Collection skips Observability RBAC self-validation
  (`roles/preflight/tasks/validate_rbac.yml:30-40`). Python skips it only when the
  namespace is absent.
- `scripts/preflight-check.sh:612-640` checks the Secret only when the primary hub also
  has the namespace. Python does not nest it.

## Intent and why

A Collection run passes preflight today when the secondary hub has the observability
namespace but no `thanos-object-storage` Secret. Observability then cannot start on the
new hub. Python refuses that run before anything changes. The owner decided on
2026-12-01 to close this difference before 2.0.

## Goals, non-goals, anti-goals

Goals:

- Both form factors reach the same preflight result for: Secret present, Secret absent,
  namespace absent, read unreadable.
- Secret content never reaches a task result, registered variable, fact, log or report.
- The matrix row becomes `dual-supported`.

Non-goals: validating the Secret's content; a primary-hub check; a metadata-only
(`PartialObjectMetadata`) request; new retries; the two findings above.

Anti-goals: a fixture or cached value satisfying the check in execute mode; an unreadable
read counted as present or as absent; a divergence under the skip flag.

## Constraints

- Mirrored implementation, no cross-import. `THANOS_OBJECT_STORAGE_SECRET` is added to
  the Collection's `plugins/module_utils/constants.py` and to `CONSTANT_PAIRS` in
  `tests/test_constants_parity.py`. Role YAML writes the name as a literal, as it does
  for `observability-thanos-compact`; the parity test ties the literal to the constant.
- Freshness spec (2026-11-30): execute reads the configured hub; fixtures apply only in
  `dry_run` and `validate`; an earlier invocation's result cannot satisfy this one.
- The root test lane has no Ansible, so a test that renders role YAML belongs in
  `tests/ansible_engine/`.

## Approaches

1. **Shared strict-read seam with resources withheld (recommended).** Add
   `return_resources` (default `true`) to `acm_k8s_read_outcome`. With `false`, an `ok`
   outcome returns `resources: []` and nothing else changes.
   `roles/activation/tasks/strict_read.yml` passes `_acm_read.return_resources` through.
   Preflight reads the Secret through the seam with `false`, then one `set_fact` records
   the result. The Secret body is dropped inside the module process. This reuses the
   seam's preview-only fixtures, its `no_log`, its sanitized outcomes and its contract
   tests. Cost: one option on a module with about 60 call sites, 38 through the seam
   (the default keeps their behaviour). The decision lives in Jinja, so parity is tested
   in the engine lane.
2. **A dedicated presence module with the decision in `module_utils`.** The decision
   becomes a pure function the root lane can import. Cost: a new module (docs, sanity,
   unit tests) and a second preview-fixture mechanism, for a three-way decision.
3. **An ordinary `kubernetes.core.k8s_info` read with `no_log`,** like the 16 existing
   reads. Smallest diff. Rejected: the whole Secret stays in a registered variable for
   the rest of the play, and absent cannot be told from denied. Today's seam unchanged
   fails the same way: it publishes `resources` in a fact that `-v` prints.

Approach 1 is the smallest change that keeps Secret content inside the module and meets
the freshness rules with no new mechanism.

## Decisions for the operator

**1. Does `skip_observability_checks` bypass the check?**

- **A (recommended): no, as in Python today.** The Collection check depends only on the
  namespace. It changes no Python behaviour and is the stricter outcome. An operator
  with a leftover namespace and no Secret is blocked in both form factors until they
  create the Secret or remove the namespace. The sentence in fact 4 is corrected.
- B: yes, in both. Python learns the flag and skips the validator; the Collection
  records `skip`. Matches the flag's documented meaning, but weakens an existing Python
  check and is a larger change.
- C: bypass in the Collection only. A divergence; rejected.

**2. What is the result of an unreadable read?**

- **A (recommended): a named critical result in both.** `ObservabilityPrereqValidator`
  records a failed Secret read as a critical failure, as sibling validators do (for
  example `ClusterDeploymentValidator`). Today a denied read also discards the RBAC
  result and the summary. Only the Secret read is wrapped. This is the only Python
  runtime change.
- B: Python unchanged. The Collection records the named result; Python still ends with
  `Unexpected error`. Both refuse the run, in different shapes.

**3. File the two findings under Scope?** Recommended: yes, as separate parity issues.

Taken on 2026-12-06: 1A, 2A, 3 yes.

## Behaviour in detail

Decisions 1A and 2A assumed.

| | Python | Collection (new) |
| --- | --- | --- |
| Runs when | the secondary hub has `open-cluster-management-observability`; switchover and restore-only | the same, from this invocation's secondary Namespace inventory |
| Namespace absent | no result | no read, no result |
| Read | named GET through `KubeClient.secret_exists`; the object is discarded | one strict named GET through the seam, `return_resources: false` |
| Present | `Observability object storage secret`, passed, critical | `preflight-observability-object-storage-secret`, `critical`, `pass` |
| Absent (404) | failed, critical | `critical`, `fail` |
| Unreadable | failed, critical (today: exception) | `critical`, `error` |
| Skip flag | no effect | no effect |
| Critical failure | preflight fails, nothing mutated | the same; report written, role fails |

The messages are the same in both: `thanos-object-storage present on secondary hub`,
`thanos-object-storage missing on secondary hub` and, new,
`thanos-object-storage could not be read on secondary hub`. No message or detail derives
from exception text.

Collection specifics:

- New `roles/preflight/tasks/validate_observability_secret.yml`, included in
  `post_identity.yml` directly after `validate_namespaces.yml` with the same
  `acm_switchover_preflight_summary.passed` guard. Its read and its record task both run
  only when the namespace is in `acm_secondary_namespace_names`.
- Seam input: key `secondary_observability_object_storage_secret`, hub `secondary`,
  `read_mode: get`, `api_version: v1`, `kind: Secret`, `resource_name: secrets`, the
  namespace and name, `return_resources: false`,
  `_acm_read_allow_fixtures: "{{ _acm_preflight_preview }}"`. A preview fixture is
  `acm_switchover_test_overrides.migration_reads.<key>`:
  `{read_status: ok, resources: [], resource_version: "1"}`.
- `read_status` `ok` is `pass`, `not_found` is `fail`, anything else or a missing status
  is `error`. The read fact is reset in the first task of `discover_resources.yml`.
- `details`: `namespace`, `secret`, `read_status`. `recommended_action`: on `fail`,
  create the Secret in that namespace on the secondary hub and re-run preflight; on
  `error`, check API access and that the run identity may `get` Secrets there, then
  re-run preflight.
- With the flag set, the Collection has not self-validated Observability RBAC. A denied
  read is then the `error` case.
- The module's `DOCUMENTATION` and `RETURN` describe the new option.

## Testing and verification

On this host run through uv, one command at a time, never `-n auto`.

- **Root lane.** `tests/test_preflight_validators_unit.py`: the three existing cases
  plus unreadable (a 403 and a transport error): critical, fixed message, no exception
  text. The flag case goes through `acm_switchover._run_phase_preflight`, the first
  place that receives the flag: flag set, namespace present, Secret absent, preflight
  fails on this check. `tests/test_constants_parity.py`: the new pair.
  `uv run --with-requirements requirements.txt --with-requirements requirements-dev.txt
  pytest <files> -n 0 -p no:cacheprovider`
- **Ansible-engine parity lane.** New
  `tests/ansible_engine/test_preflight_observability_secret_parity.py`, modelled on
  `test_managed_cluster_expectation_parity.py`. It runs the Python validator on a mock
  client and renders the Collection record task's `when` and `set_fact` with Ansible's
  templar over the same four cases, feeding it the fact the seam publishes. The
  Collection side is rendered with the flag off and on. It requires equal pass or fail,
  equal criticality, equal message, and no result from either when the namespace is
  absent.
  `uv run --python 3.12 --with-requirements requirements.txt --with 'ansible-core==2.21.*'
  --with pytest pytest tests/ansible_engine -q -rs`, then `--python 3.11` with `2.16.*`.
- **Collection unit.** `return_resources: false` withholds resources on `ok` and changes
  nothing else (`test_k8s_read_outcome.py`). A parsed-YAML guard requires every strict
  read of kind `Secret` to set it (`test_discover_resources_contracts.py`).
  `PYTHONPATH=. uv run --python 3.12 --with 'ansible-core==2.21.*' --with pytest --with
  pyyaml --with 'kubernetes>=28.0.0' pytest <files> -q`
- **Collection integration, loopback API** (`test_preflight_discovery_runtime.py`, same
  uv form). Execute: present, absent (404), denied (403), namespace absent (no Secret
  request is sent), flag set with the Secret absent (still fails), restore-only, native
  check mode. The fake hub serves the Secret with a canary value in `data`; a run at
  `-vvv` asserts the canary is absent from stdout, stderr and the report. Preview: a
  pre-seeded key is honoured in `validate` and ignored in `execute`.
- **At PR time.** Collection unit, integration and scenario suites, playbook syntax
  checks and the collection build on ansible-core 2.16 and 2.21, plus
  `ansible-test sanity` for the new option. Exact-head CI is the authority.

## Documents (exact text, decisions 1A and 2A)

Rows 98 and 99 of the matrix are adjacent, and #433 edits row 99. Whichever PR merges
second sees a textual conflict there, in the changelog and in `validation-rules.md`.
Resolve it by keeping both texts whole. The second PR numbers its section 10.

`docs/ansible-collection/parity-matrix.md`, replace row 98:

```markdown
| Observability object-storage secret (`thanos-object-storage` on the secondary hub) | implemented | dual-supported | 2 | When the secondary hub has the observability namespace, both form factors require the Secret as a critical preflight check, for switchover and restore-only: Python `ObservabilityPrereqValidator` (`modules/preflight/namespace_validators.py`), Collection `roles/preflight/tasks/validate_observability_secret.yml` (`preflight-observability-object-storage-secret`). A read that proves neither presence nor absence fails the check. `--skip-observability-checks` / `acm_switchover_features.skip_observability_checks` does not bypass it. The Collection read returns no Secret content (#432) |
```

`docs/reference/validation-rules.md`, a contents line after the ACM Minor line, and a
section after section 8:

```markdown
- [Observability Object-Storage Secret](#9-observability-object-storage-secret)

### 9. Observability Object-Storage Secret

This is a live preflight check, not an input check.

**Rules**:
- It runs when the secondary hub has the `open-cluster-management-observability` namespace, for a
  switchover and for restore-only. Without that namespace nothing is read and no result is recorded.
- It is one named read of the Secret `thanos-object-storage` in that namespace on the secondary
  hub. Only existence is used; the collection read returns no Secret content.
- It is **critical**. Present passes (`thanos-object-storage present on secondary hub`). Absent
  fails (`thanos-object-storage missing on secondary hub`). A read that proves neither fails
  (`thanos-object-storage could not be read on secondary hub`); it is never taken as present or
  as absent.
- `--skip-observability-checks` and `acm_switchover_features.skip_observability_checks` do not
  bypass it.
- Python reports it as `Observability object storage secret`; the collection as
  `preflight-observability-object-storage-secret` with `details.read_status`.
- The run identity needs `get` on Secrets in that namespace on the secondary hub. The operator and
  validator roles grant it.
```

`ansible_collections/tomazb/acm_switchover/README.md`, after "Preflight ACM minor contract":

```markdown
## Preflight Observability object-storage secret

When the secondary hub has the `open-cluster-management-observability` namespace, preflight
requires the `thanos-object-storage` Secret there, for a switchover and for restore-only. It is
one strict named read with `return_resources: false`, so only the read status leaves the module.
The critical result `preflight-observability-object-storage-secret` is `pass` when the Secret is
present, `fail` when it is absent and `error` when the read proves neither.
`acm_switchover_features.skip_observability_checks` does not bypass it.
```

`ansible_collections/tomazb/acm_switchover/docs/variable-reference.md:99`, description cell:

```markdown
Explicitly bypass Observability preflight, primary prep, post-activation, and old-hub finalization checks, except the critical preflight `thanos-object-storage` Secret check, which always runs when the secondary hub has the observability namespace. Observability failures are blocking by default when this is `false`
```

`CHANGELOG.md`, first entry under `[Unreleased]` `### Added`:

```markdown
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
```

`docs/ansible-collection/test-migration-catalog.md`, a row after line 53:

```markdown
| `tests/ansible_engine/test_preflight_observability_secret_parity.py` | parity | Observability object-storage Secret preflight check (Python validator against the collection task file) |
```

Also: the `migration_reads` row at `docs/development/testing.md:787` names the new
fixture key.

## Left to the builder

- Private fact names, and renaming `return_resources` if `ansible-test sanity` objects.
- Which exceptions Python catches around the Secret read. The constraint: any failure
  other than 404 becomes the critical result, and none of its text reaches the message.
- First step of the plan: list every fixture, test and example that reaches preflight
  with the observability namespace on the secondary hub. Preview runs get the key seeded
  as `ok` in `tests/conftest.py` `_seed_fixture_defaults`, as `primary_managedclusters`
  is. Execute runs need the fake hub (`tests/integration/preflight_fake_api.py`) to list
  `secrets` in `/api/v1` discovery and serve the Secret.
- The wording of the `testing.md` edit, and the sentence at `docs/development/testing.md:19`
  that counts the files under `tests/ansible_engine/`.
- Any existing test that asserts a complete list of preflight result ids.
- If decision 1B or 2B is chosen, revise the behaviour table, tests and texts to match.
