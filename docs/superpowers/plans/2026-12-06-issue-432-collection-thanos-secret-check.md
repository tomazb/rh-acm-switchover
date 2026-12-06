# Collection thanos-object-storage Secret check implementation plan

> For agentic workers. Use Superpowers executing-plans to build the approved design task by
> task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal**
Collection preflight requires the `thanos-object-storage` Secret on the secondary hub as
Python does, and Python records an unreadable Secret read as a critical result.

**Architecture**
`acm_k8s_read_outcome` gains `return_resources` (default `true`); the shared strict-read
seam passes it through. A new preflight task file reads the Secret through the seam with
`return_resources: false` and records one critical result from the read status. Python
wraps only the Secret read in `ObservabilityPrereqValidator`.

**Tech stack**
Python 3.11+, Ansible Collection tasks, ansible-core 2.16 and 2.21, pytest, loopback fake
Kubernetes APIs.

**Spec**
[Approved design](../specs/2026-12-06-issue-432-collection-thanos-secret-check-design.md)
(decisions 1A, 2A, 3 yes).

## Global constraints

- Base and merge base `5d47f42fbca2b61c1eb063fec9873777012d405b` (`origin/ansible`).
- No edit to protected files (`docs/ACM_SWITCHOVER_RUNBOOK.md`, `.claude/skills/**`,
  `completions/`, `get-pip.py`, `*.lock`), to `AGENTS.md`, or to any RBAC surface.
- Mirrored implementation, no cross-import. Role YAML writes `thanos-object-storage` and
  `open-cluster-management-observability` as literals; tests tie them to the constants.
- Messages, both form factors, verbatim: `thanos-object-storage present on secondary hub`,
  `thanos-object-storage missing on secondary hub`,
  `thanos-object-storage could not be read on secondary hub`. No exception text in any
  message or detail.
- Python check name `Observability object storage secret`; Collection result id
  `preflight-observability-object-storage-secret`, severity `critical`, statuses
  `pass` / `fail` / `error`.
- Secret content never reaches a task result, registered variable, fact, log or report.
- Execute reads the configured secondary hub; seam fixtures apply only in `dry_run` and
  `validate` (`_acm_read_allow_fixtures: "{{ _acm_preflight_preview }}"`).
- `skip_observability_checks` has no effect on this check in either form factor.
- Host limits: through uv, one command at a time, never `-n auto`. Commit with
  `git -c user.name="Tomaž Borštnar" -c user.email="1279460+tomazb@users.noreply.github.com"`.
- Shared documents (#433 edits the adjacent matrix row 99, `validation-rules.md` and the
  changelog): keep edits minimal and contiguous.

## Fixtures and tests that reach the check (design "first step")

- Preview fixtures with the namespace on the secondary hub: `backup_failure.yml`,
  `missing_execution_block.yml` (stops at the identity barrier), `passive_success.yml`,
  `rbac_and_backup_failure.yml`, `restore_only_rbac_secondary_only.yml`,
  `version_mismatch.yml`. All pass through `tests/conftest.py` `_seed_fixture_defaults`,
  which seeds the key `ok`.
- Execute runs against `FakeArgoCDHub`: inventories built by `take_preflight_inventory`
  (`tests/integration/conftest.py:350`, `test_preflight_discovery_runtime.py`) and set by
  hand (`test_restore_only_extra_vars_runtime.py:46,413-434`,
  `test_argocd_scoped_discovery_runtime.py:796,1290`). `add_preflight_responses` serves the
  Secret by default, so none of them needs an edit.
- Scenario and switchover fixtures have no observability namespace on the secondary hub.
- No existing test asserts a complete list of preflight result ids or includes.

## Review focus

1. A 403 or 500 on the Secret GET: must be `error`, critical, never `fail` or `pass`.
2. A status-less seam fact (`read_status` missing or `None`): `error`.
3. `-vvv` on an execute run: no Secret `data` value in stdout, stderr or the report.
4. Restore-only with the namespace present and the Secret absent: fails, as in Python.
5. Native check mode (`--check`): still reads the live Secret; absent still fails.

Each line has its test in Task 3.

---

## Task 1. Python records an unreadable Secret read as a critical result

**Files:**
- Modify: `modules/preflight/namespace_validators.py` (`ObservabilityPrereqValidator.run`)
- Test: `tests/test_preflight_validators_unit.py` (`TestObservabilityPrereqValidator`),
  `tests/test_main.py` (`TestPreflightPhase`)

**Interfaces:**
- Produces: on any exception from `secondary.secret_exists(OBSERVABILITY_NAMESPACE,
  THANOS_OBJECT_STORAGE_SECRET)`, one result `("Observability object storage secret",
  False, "thanos-object-storage could not be read on secondary hub", critical=True)`.

- [ ] **Step 1: Write the failing test** `test_unreadable_secret_is_a_critical_failure`,
  parametrized over `ApiException(status=403, reason="Forbidden")` whose `body` holds a
  sentinel string, and a transport error (`urllib3.exceptions.MaxRetryError` or
  `ConnectionError`) carrying the sentinel. Namespace present. Assert exactly one result:
  `check == "Observability object storage secret"`, `passed is False`,
  `critical is True`, `message == "thanos-object-storage could not be read on secondary hub"`,
  sentinel not in the message.
- [ ] **Step 2: Write the characterization test**
  `test_skip_observability_flag_does_not_bypass_object_storage_secret_check` in
  `TestPreflightPhase`: `_run_phase_preflight` with `skip_observability_checks=True`,
  a recording `PreflightValidator` subclass patched in, `namespace_exists` true,
  `secret_exists` false. Assert the run returns false and the recorded results contain the
  check, failed, critical, message `thanos-object-storage missing on secondary hub`.
- [ ] **Step 3: Run both; record the result.**
  Run: `uv run --with-requirements requirements.txt --with-requirements requirements-dev.txt pytest tests/test_preflight_validators_unit.py tests/test_main.py -k "ObservabilityPrereq or skip_observability_flag" -n 0 -p no:cacheprovider -q`
  Expected: the unreadable cases FAIL (the exception escapes `run`); the flag case PASSES
  on base (decision 1A keeps Python's behaviour; recorded as characterization).
- [ ] **Step 4: Wrap only the `secret_exists` call** in `try/except Exception as exc:`;
  log `logger.warning("Unable to read the Observability object storage secret on the secondary hub (%s).", type(exc).__name__)`,
  record the result above, return.
- [ ] **Step 5: Run Step 3's command** (`uv run --with-requirements requirements.txt --with-requirements requirements-dev.txt pytest tests/test_preflight_validators_unit.py tests/test_main.py -k "ObservabilityPrereq or skip_observability_flag" -n 0 -p no:cacheprovider -q`). Expected: all PASS.
- [ ] **Step 6: Commit** `fix(preflight): record an unreadable thanos-object-storage read as a critical result (#432)`.

## Task 2. `return_resources` withholds read content inside the module

**Files:**
- Modify: `ansible_collections/tomazb/acm_switchover/plugins/modules/acm_k8s_read_outcome.py`
  (`_argument_spec`, `_exit_outcome`, `run_module`, `DOCUMENTATION`, `RETURN`)
- Modify: `ansible_collections/tomazb/acm_switchover/roles/activation/tasks/strict_read.yml`
- Test: `ansible_collections/tomazb/acm_switchover/tests/unit/test_k8s_read_outcome.py`,
  `ansible_collections/tomazb/acm_switchover/tests/unit/test_discover_resources_contracts.py`

**Interfaces:**
- Produces: module option `return_resources: bool = True`. With `false` every outcome
  exits with `resources=[]`; `read_status` and `resource_version` are unchanged.
- Produces: seam input `_acm_read.return_resources` (optional), passed as
  `return_resources: "{{ _acm_read.return_resources | default(omit) }}"`.

- [ ] **Step 1: Write the failing tests** in `test_k8s_read_outcome.py`:
  `test_return_resources_false_withholds_an_ok_get` (a served `v1` Secret GET returning an
  object whose `data` holds the sentinel: `read_status == "ok"`, `resources == []`,
  `resource_version` equal to the object's, sentinel absent from the whole exit payload);
  `test_return_resources_false_keeps_not_found_and_error` (404 and 403 give `not_found` and
  `error` as with the default); `test_return_resources_defaults_to_true` (`_argument_spec()`
  default `True`, and an `ok` read still returns its resources).
- [ ] **Step 2: Write the failing seam test**
  `test_strict_read_seam_passes_return_resources_through` in
  `test_discover_resources_contracts.py`: the module task in `strict_read.yml` has
  `return_resources` equal to `"{{ _acm_read.return_resources | default(omit) }}"`.
- [ ] **Step 3: Run them.**
  Run: `PYTHONPATH=. uv run --python 3.12 --with 'ansible-core==2.21.*' --with pytest --with pyyaml --with 'kubernetes>=28.0.0' pytest ansible_collections/tomazb/acm_switchover/tests/unit/test_k8s_read_outcome.py ansible_collections/tomazb/acm_switchover/tests/unit/test_discover_resources_contracts.py -q -p no:cacheprovider`
  Expected: the new tests FAIL (unsupported parameter; missing key).
- [ ] **Step 4: Implement.** Add the option to `_argument_spec` and `DOCUMENTATION`;
  `_exit_outcome` drops resources when `module.params.get("return_resources") is False`;
  `RETURN.resources` says it is empty when `return_resources=false`. Add the seam line.
- [ ] **Step 5: Run Step 3's command.** Expected: all PASS.
- [ ] **Step 6: Commit** `feat(collection): let strict reads withhold resource content (#432)`.

## Task 3. Collection preflight records the Secret check

**Files:**
- Create: `ansible_collections/tomazb/acm_switchover/roles/preflight/tasks/validate_observability_secret.yml`
- Modify: `roles/preflight/tasks/post_identity.yml` (include after `validate_namespaces.yml`),
  `roles/preflight/tasks/discover_resources.yml` (reset the fact in the first task),
  `plugins/module_utils/constants.py` (`THANOS_OBJECT_STORAGE_SECRET = "thanos-object-storage"`)
- Modify (test support): `tests/conftest.py` `_seed_fixture_defaults`,
  `tests/integration/preflight_fake_api.py`, `tests/integration/argocd_fake_api.py`,
  `tests/integration/conftest.py` (`run_preflight_fixture` gains `verbosity: int = 0`)
- Test: `tests/test_constants_parity.py` (root),
  `tests/ansible_engine/test_preflight_observability_secret_parity.py` (new, root),
  `ansible_collections/.../tests/unit/test_discover_resources_contracts.py`,
  `ansible_collections/.../tests/integration/test_preflight_discovery_runtime.py`

**Interfaces:**
- Consumes: Task 2's `_acm_read.return_resources`.
- Produces: seam key `secondary_observability_object_storage_secret`; fact
  `_acm_preflight_observability_secret_read` (reset to `{}` per invocation); record task
  named `Record the secondary hub Observability object-storage Secret check`, `details`
  `{namespace, secret, read_status}`; `recommended_action` on `fail`:
  `Create the thanos-object-storage Secret in the open-cluster-management-observability namespace on the secondary hub and re-run preflight`,
  on `error`:
  `Check secondary hub API access and that the run identity may get Secrets in the open-cluster-management-observability namespace, then re-run preflight`,
  on `pass`: `None`.
- Produces (fake hub): `OBJECT_STORAGE_SECRET_PATH`, `SECRET_CANARY` in
  `preflight_fake_api.py`; inventory key `object_storage_secret` (list of 0 or 1 Secret;
  missing key means present with the canary); `/api/v1` discovery lists `secrets`;
  `FakeArgoCDHub.preflight_denials: set[str]` answers 403 Forbidden.

- [ ] **Step 1: Write the failing root tests.** Add
  `"THANOS_OBJECT_STORAGE_SECRET": "THANOS_OBJECT_STORAGE_SECRET"` to `CONSTANT_PAIRS`.
  Create the engine parity test: Python side runs `ObservabilityPrereqValidator` on a mock
  client for present / absent / unreadable (`ApiException(403)`) / namespace absent; the
  Collection side renders the record task's `when` and `set_fact` (with its `vars` in
  order) from `validate_observability_secret.yml` with `read_status` `ok` / `not_found` /
  `error`, flag off and on. Assert equal pass/fail (`passed` ↔ `status == "pass"`),
  `critical` ↔ `severity == "critical"`, equal message, and no result from either when the
  namespace is absent (read and record `when` both false). Also assert a missing
  `read_status` and `None` give `error`, and that the read task's `name` and `namespace`
  equal the Collection constants.
- [ ] **Step 2: Write the failing Collection contract tests** in
  `test_discover_resources_contracts.py`: `test_preflight_reads_the_object_storage_secret_strictly`
  (one seam include in the new file with the Interfaces input, `read_mode: get`,
  `_acm_read_allow_fixtures` from `_acm_preflight_preview`);
  `test_every_secret_strict_read_withholds_resources` (every `_acm_read` with
  `kind: Secret` across role tasks sets `return_resources: false`; asserts at least one
  exists); `test_post_identity_includes_the_secret_check_after_namespaces` (directly after
  `validate_namespaces.yml`, same `acm_switchover_preflight_summary.passed` guard);
  `test_discovery_resets_the_secret_read_per_invocation`.
- [ ] **Step 3: Write the fake-hub support and the failing integration tests** in
  `test_preflight_discovery_runtime.py` (execute unless named):
  `test_execute_secret_present_passes` (result `pass`, one GET of the named path, no list);
  `test_execute_secret_absent_fails` parametrized over flag `false` / `true` (`fail`,
  critical, run fails, no writes); `test_execute_secret_denied_is_error` (403 → `error`,
  run fails); `test_execute_secret_server_error_is_error` (500 via `preflight_failures`);
  `test_namespace_absent_sends_no_secret_request` (namespace removed from the secondary
  inventory: no Secret request, no result); `test_restore_only_secret_absent_fails`;
  `test_native_check_reads_the_secret` (`--check`, Secret absent: one GET, run fails); `test_validate_honours_a_seeded_secret_read`
  (seeded `not_found` → `fail`, no Secret request); `test_execute_ignores_a_seeded_secret_read`
  (seeded `ok`, hub absent → `fail`); `test_secret_content_never_reaches_output` (`-vvv`,
  canary absent from stdout, stderr and the report; the Secret GET occurred).
  Add `reads.setdefault("secondary_observability_object_storage_secret", _ok([]))` to the
  preview block of `_seed_fixture_defaults`.
- [ ] **Step 4: Run them on base code; record RED.**
  Run: `uv run --with-requirements requirements.txt --with-requirements requirements-dev.txt pytest tests/test_constants_parity.py -n 0 -p no:cacheprovider -q`,
  `uv run --python 3.12 --with-requirements requirements.txt --with 'ansible-core==2.21.*' --with pytest pytest tests/ansible_engine/test_preflight_observability_secret_parity.py -q -rs -p no:cacheprovider`,
  `PYTHONPATH=. uv run --python 3.12 --with 'ansible-core==2.21.*' --with pytest --with pyyaml --with 'kubernetes>=28.0.0' pytest ansible_collections/tomazb/acm_switchover/tests/unit/test_discover_resources_contracts.py ansible_collections/tomazb/acm_switchover/tests/integration/test_preflight_discovery_runtime.py -q -p no:cacheprovider`
  Expected: FAIL for the constant pair, the parity test (no task file), the contracts, and
  every integration test that expects the result or a Secret request. The namespace-absent
  and execute-ignores-fixture cases may pass on base (no result is expected / base never
  reads); record which.
- [ ] **Step 5: Implement.** The constant; the task file (seam include, then record
  `set_fact` appending to `acm_switchover_validation_results`, both under
  `'open-cluster-management-observability' in (acm_secondary_namespace_names | default([]))`,
  status from `{'ok': 'pass', 'not_found': 'fail'}.get(read_status, 'error')`); the include;
  the reset.
- [ ] **Step 6: Run Step 4's commands, then the existing preflight integration files**
  (`test_preflight_role.py`, `test_restore_only_extra_vars_runtime.py`,
  `test_validate_mode_preview_runtime.py`, `test_argocd_scoped_discovery_runtime.py`) and
  the collection unit lane. Expected: all PASS.
- [ ] **Step 7: Commit** `feat(collection): require thanos-object-storage in preflight (#432)`.

## Task 4. Documents

**Files:** `docs/ansible-collection/parity-matrix.md:98`, `docs/reference/validation-rules.md`
(contents line + section 9), `ansible_collections/tomazb/acm_switchover/README.md`,
`ansible_collections/tomazb/acm_switchover/docs/variable-reference.md:99`, `CHANGELOG.md`,
`docs/ansible-collection/test-migration-catalog.md` (row after line 53),
`docs/development/testing.md` (`migration_reads` row at 787 names the new key; line 19
stops counting the engine files).

- [ ] **Step 1:** Copy each text verbatim from the design's "Documents" section.
- [ ] **Step 2:** Run `uv run --with-requirements requirements.txt --with-requirements requirements-dev.txt pytest tests/test_documentation_guardrails.py tests/test_constants_parity.py -n 0 -p no:cacheprovider -q`.
  Expected: PASS.
- [ ] **Step 3: Commit** `docs: record the collection thanos-object-storage check (#432)`.

## Task 5. Verify the candidate

- [ ] Root: Task 1 and Task 3 root files, `tests/test_documentation_guardrails.py`.
- [ ] Engine lane: `tests/ansible_engine` on py3.12 / ansible-core 2.21, then py3.11 / 2.16.
- [ ] Collection: unit lane and the Task 3 integration files on 2.21, then 2.16.
- [ ] `black --check`, `isort --check-only`, `flake8` on changed Python files; `git diff --check`;
  `git diff --name-only 5d47f42f -- docs/ACM_SWITCHOVER_RUNBOOK.md .claude/skills completions get-pip.py '*.lock'` empty.
- [ ] `git fetch origin`; if `origin/ansible` moved, rebase and re-run the focused tests.
- [ ] Self-review (not independent review evidence); stop before push.
