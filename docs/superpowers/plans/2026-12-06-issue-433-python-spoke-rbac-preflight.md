# Python spoke RBAC preflight implementation plan

> For agentic workers: use Superpowers executing-plans to build the approved design task
> by task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal**
Grant and name the spoke Namespace read (slice A). Then give Python preflight the
managed-cluster RBAC check the Collection already has (slice B).

**Architecture**
Slice A adds `("", "namespaces", ["get"])` to both managed-cluster matrix tables. The
same rule goes into the two agent Roles of the ACM policy. A forbidden Namespace read
becomes a named critical RBAC result in Collection preflight and in
`check_rbac.py --managed-cluster`.

Slice B adds `ManagedClusterRbacValidator` to Python preflight. It builds spoke clients
only through the R4-06 fail-closed path, and it fails wherever post-activation would stop.

**Tech stack**
Python 3.10+, kubernetes client, Ansible Collection tasks, `kubernetes.core` 6.x, pytest,
and loopback fake APIs.

**Spec**
[Approved design](../specs/2026-12-06-issue-433-python-spoke-rbac-preflight-design.md)
(approved by the operator on 2026-12-06).

## Global constraints

- Two PRs, A first. Slice A runs on branch `fix/433-spoke-namespace-grant`, cut from
  this plan's commit. Slice B waits for a later instruction.
- Protected files are never edited: `docs/ACM_SWITCHOVER_RUNBOOK.md`, `.claude/skills/**`,
  `completions/`, `get-pip.py` and `*.lock`. `AGENTS.md` is not edited either.
- RBAC cross-surface contract: every surface in the design's "Surfaces" table is changed
  or recorded as unaffected in the PR body.
- The grant is a Role rule with no `resourceNames`: `apiGroups [""]`,
  `resources ["namespaces"]`, `verbs ["get"]`. No ClusterRole.
- The Collection's fixed Namespace reasons are `agent_namespace_forbidden`,
  `agent_namespace_missing` and `agent_namespace_api_unavailable`. Python makes a direct
  GET and uses its fixed reasons. Keep raw API and exception text out of new messages.
- Collection tolerance: only a failed `k8s_info` whose `msg` matches `^Exception '403`
  followed by a non-digit. 401, 5xx, TLS and connection errors keep
  `preflight-runtime-error`.
- `scripts/generate-merged-kubeconfig.sh` is not changed (follow-up issue).
- Sibling work: #432 owns the adjacent parity row, the validation rules and changelog
  lines; PR #566 edits `tests/test_rbac_collection_parity.py` and
  `tests/test_documentation_guardrails.py`. Slice A does not touch the parity matrix or
  `test_rbac_collection_parity.py`, and adds one contiguous test to the guardrails file.
- Host rules: no `pytest -n auto`; focused tests through uv; no bare `git stash`. Commits
  pass `-c user.name='Tomaž Borštnar' -c user.email='1279460+tomazb@users.noreply.github.com'`.

Commands used below:

```bash
# PY: root tests
PY='uv run --quiet --no-project --with-requirements requirements.txt --with-requirements requirements-dev.txt python -m pytest -q -n 0 -p no:cacheprovider'
# COL_MIN / COL_CUR: collection tests on the two foundation lanes, one after the other
export ANSIBLE_COLLECTIONS_PATH="$(pwd):${HOME}/.ansible/collections"
COL_MIN="env PYTHONPATH=. uv run --quiet --no-project --python 3.11 --with-requirements requirements.txt --with-requirements requirements-dev.txt --with ansible-core==2.16.* --with jsonschema python -m pytest -q -n 0 -p no:cacheprovider"
COL_CUR="env PYTHONPATH=. uv run --quiet --no-project --python 3.12 --with-requirements requirements.txt --with-requirements requirements-dev.txt --with ansible-core==2.21.* --with jsonschema python -m pytest -q -n 0 -p no:cacheprovider"
```

## Review focus

1. **A 401 or a connection error on the probe must not be mistaken for a 403.** It still
   fails as `preflight-runtime-error`. Task A1 pins 401 and Task A4 keeps it pinned.
2. **A tolerated 403 has no `resources`.** It must not also be recorded as a missing
   namespace, and the reviews must not run. Task A4 asserts exactly one denied entry with
   reason `agent_namespace_forbidden`.
3. **A Role carrying `resourceNames` would make the access reviews deny.** The policy
   guard in Task A2 compares rules exactly, so an added `resourceNames` fails it.
4. **`check_rbac.py` on any API error other than 403 still raises.** Task A3 pins 500
   (raises `ApiException`) next to 403 (named result).
5. **The validator identity.** It needs the read too, and stays free of mutating verbs.
   Task A2 asserts the row in both roles; the existing property test keeps the second
   part.

---

## Slice A. Spoke RBAC grant

### Task A1: Pin today's collection behaviour on a spoke

**Files:**
- Modify: `ansible_collections/tomazb/acm_switchover/tests/integration/test_preflight_role.py`
  (handler `do_GET` at `:35-159`, server classes `:199-248`, new tests at the end)

**Interfaces:**
- Produces:
  - `_ConnectivityAPIServer(..., agent_namespace_status: int | None = None)`. `None`
    keeps today's 404 for `/api/v1/namespaces/open-cluster-management-agent`. 200 serves
    the Namespace object. 403 and 401 serve a `Status` body with that code and reason
    `Forbidden` or `Unauthorized`.
  - Helper `_run_spoke_rbac_preflight(run_preflight_fixture, connectivity_api_factory, tmp_path, agent_namespace_status) -> tuple[CompletedProcess, dict, _ConnectivityAPIServer]`.
    It runs `passive_success.yml` with `skip_rbac_validation: False`,
    `skip_observability_checks: True` and `skip_gitops_check: True`. Both hubs are
    allow-all servers. `acm_switchover_managed_clusters` is
    `{"spoke-a": {"kubeconfig": <tmp_path>/spoke-a.kubeconfig, "context": "spoke-a"}}`,
    pointing at an allow-all spoke server.

- [ ] **Step 1: Write the pinning tests.**
  - `test_spoke_rbac_passes_when_the_agent_namespace_is_readable_and_reviews_allow`: 200;
    exit 0; `preflight-rbac-managed-clusters` is `pass`; the spoke saw ≥ 1 SSAR, all with
    namespace `open-cluster-management-agent`.
  - `test_spoke_rbac_missing_agent_namespace_is_a_critical_rbac_failure`: `None` (404);
    exit ≠ 0; the result is `fail` and critical; exactly one denied entry, with
    `resource == "namespaces"` and `target == "spoke-a"`; no SSAR reached the spoke.
  - `test_spoke_rbac_forbidden_agent_namespace_read`: 403. The pinned base behaviour:
    exit ≠ 0, `preflight-runtime-error` present with
    `details.failed_task == "Verify managed cluster agent namespace exists"`, and no
    `preflight-rbac-managed-clusters` result. Pin `details.reason` to the observed value.
  - `test_spoke_rbac_unauthorized_agent_namespace_read_stays_a_runtime_error`: 401. The
    same assertions as the 403 pin.
- [ ] **Step 2: Run on the unchanged base.**
  Run: `$COL_CUR ansible_collections/tomazb/acm_switchover/tests/integration/test_preflight_role.py -k spoke_rbac`
  Expected: 4 passed. Record the output and the 403 `details.reason` in the ledger as
  the pinned behaviour.
- [ ] **Step 3: Commit** `test(preflight): pin collection spoke RBAC behaviour on 200, 404, 403 and 401 (#433)`.

### Task A2: Add the Namespace read to both matrices and the policy

**Files:**
- Modify: `lib/rbac_validator.py:221-234`
- Modify: `ansible_collections/tomazb/acm_switchover/plugins/modules/acm_rbac_validate.py:222-235`
- Modify: `deploy/acm-policies/policy-managed-cluster-rbac.yaml` (rules `:130-138` and
  `:164-172`, header `:8-10`, description `:21-24`)
- Test: `tests/test_rbac_integration.py` (guard next to `_POLICY_PATH`, `:952`)
- Test: `tests/test_rbac_validator.py` (next to `:932-945`)
- Test: `ansible_collections/tomazb/acm_switchover/tests/unit/plugins/modules/test_acm_rbac_validate.py`
  (`:626-680`)

**Interfaces:**
- Produces: `RBACValidator.OPERATOR_MANAGED_CLUSTER_NAMESPACE_PERMISSIONS` and
  `VALIDATOR_...` start with `("", "namespaces", ["get"])`, and so do the two collection
  tables. Slice B reads the operator table.

- [ ] **Step 1: Write the guard.**
  `TestManagedClusterPolicyMatchesMatrix.test_agent_roles_equal_the_permission_matrix`,
  parametrized over operator and validator. It loads the `Policy` document of
  `deploy/acm-policies/policy-managed-cluster-rbac.yaml` through `_load_policy_objects`,
  which gains a `path` parameter defaulting to `_POLICY_PATH`. It asserts that the
  Role `acm-switchover-<role>` in `open-cluster-management-agent` has rules equal, as a
  set of `(group, resource, verb)` with no `resourceNames` key, to the role's table under
  `MANAGED_CLUSTER_AGENT_NAMESPACE`.
- [ ] **Step 2: Run it on the base.**
  Run: `$PY tests/test_rbac_integration.py -k agent_roles_equal`
  Expected: 2 passed. Today the policy and the tables agree.
- [ ] **Step 3: Write the matrix tests.**
  - `tests/test_rbac_validator.py`: `test_managed_cluster_tables_grant_get_on_the_agent_namespace`
    asserts `("", "namespaces", ["get"])` is in both tables.
  - Collection: `test_managed_cluster_scope_includes_agent_namespace_read`, parametrized
    over `operator` and `validator`, asserts
    `("", "namespaces", "get", "open-cluster-management-agent") in permissions`.
- [ ] **Step 4: Run them.**
  Run: `$PY tests/test_rbac_validator.py -k agent_namespace` and
  `$COL_CUR ansible_collections/tomazb/acm_switchover/tests/unit/plugins/modules/test_acm_rbac_validate.py -k agent_namespace_read`
  Expected: FAIL, because the row is absent.
- [ ] **Step 5: Add the row to the four tables.**
  Add it first in each, with comment `# Namespace read - preflight confirms the agent
  namespace exists`.
- [ ] **Step 6: Run the matrix tests and the guard.**
  Run: the Step 4 commands, then `$PY tests/test_rbac_integration.py -k agent_roles_equal`
  Expected: the matrix tests pass, and the guard FAILS for both roles, missing
  `("", "namespaces", "get")`. Record the guard failure in the ledger.
- [ ] **Step 7: Edit the policy.**
  Add the rule first in both Roles, with the same comment. The header comment and the
  description say the Role also reads the agent Namespace.
- [ ] **Step 8: Run the guard and the RBAC set.**
  Run: `$PY tests/test_rbac_integration.py tests/test_rbac_validator.py tests/test_rbac_collection_parity.py tests/properties/test_rbac_properties.py`
  Expected: all pass.
- [ ] **Step 9: Commit** `feat(rbac): grant get on the agent Namespace to the managed-cluster Roles (#433)`.

### Task A3: Name a forbidden Namespace read in `check_rbac.py`

**Files:**
- Modify: `lib/rbac_validator.py:731-736` (`validate_managed_cluster_permissions`)
- Modify: `check_rbac.py:200-208`
- Test: `tests/test_rbac_validator.py`, `tests/test_check_rbac.py:133-170`

**Interfaces:**
- Produces: `validate_managed_cluster_permissions()` returns `(False, [entry])` on a 403,
  where `entry` is
  `"Missing permission in open-cluster-management-agent: get core/namespaces (agent_namespace_forbidden)"`.
  It does not raise, and it skips that namespace's reviews.

- [ ] **Step 1: Write the tests.**
  - `test_validate_managed_cluster_permissions_forbidden_namespace_read_is_named`:
    `namespace_exists` raises `ApiException(status=403)`. The result is `(False, [entry])`
    and `check_permission` is not called.
  - `test_validate_managed_cluster_permissions_other_namespace_errors_still_raise`: 500
    raises `ApiException`.
  - `test_managed_cluster_forbidden_namespace_read_reports_reapply` in
    `tests/test_check_rbac.py`: the real `RBACValidator` with a mocked `KubeClient` whose
    `namespace_exists` raises 403. Exit 1; stdout contains `agent_namespace_forbidden`,
    the governing-hub and unchanged-policy condition, the hand-maintained Role action, and
    `docs/deployment/rbac-requirements.md#managed-cluster-spoke-rbac`;
    no `Error during RBAC validation` record; no `rbac-deployment.md#managed-cluster-rbac`.
- [ ] **Step 2: Run them.**
  Run: `$PY tests/test_rbac_validator.py tests/test_check_rbac.py -k "forbidden_namespace or other_namespace_errors"`
  Expected: FAIL. The 403 propagates, and the report path prints
  `Error during RBAC validation`. The 500 test passes, which is the pin.
- [ ] **Step 3: Implement.**
  Catch `ApiException` with `status == 403` around `_namespace_exists_cached`; append the
  entry; set `all_valid = False`; `continue`. Use one module constant,
  `AGENT_NAMESPACE_FORBIDDEN = "agent_namespace_forbidden"`, in `lib/constants.py`. In
  `check_rbac.py`, replace the remediation lines with the design's fixed text and anchor.
- [ ] **Step 4: Run.**
  Run: `$PY tests/test_rbac_validator.py tests/test_check_rbac.py`
  Expected: all pass.
- [ ] **Step 5: Commit** `fix(rbac): report a forbidden agent Namespace read in check_rbac --managed-cluster (#433)`.

### Task A4: Name a forbidden Namespace read in collection preflight

**Files:**
- Modify: `ansible_collections/tomazb/acm_switchover/roles/preflight/tasks/validate_managed_cluster_rbac.yml:2-34`
- Modify: `ansible_collections/tomazb/acm_switchover/roles/preflight/tasks/validate_rbac.yml:112`
- Test: `ansible_collections/tomazb/acm_switchover/tests/unit/test_rbac_bootstrap_contracts.py:80-150`
- Test: `test_preflight_role.py` (the Task A1 tests)

**Interfaces:**
- Consumes: Task A1's `_run_spoke_rbac_preflight`.
- Produces:
  - The fact `_rbac_managed_cluster_agent_namespace_forbidden` (bool), set right after
    the probe.
  - Denied entries `{target, api_group: "", resource: "namespaces", verb: "get", namespace: none, reason: "agent_namespace_forbidden" | "agent_namespace_missing" | "agent_namespace_api_unavailable"}`.

- [ ] **Step 1: Update the structural tests.**
  - In `test_preflight_validates_configured_managed_cluster_rbac`, replace
    `assert "failed_when" not in namespace_check` (`:118`) with these assertions:
    `failed_when` mentions `_rbac_managed_cluster_agent_namespace.failed` and
    `Exception '403`, and does not mention `401`.
  - `test_managed_cluster_rbac_records_missing_agent_namespace` asserts:
    - the reason literal `agent_namespace_missing`;
    - no `_rbac_managed_cluster_agent_namespace.msg`;
    - `_rbac_managed_cluster_agent_namespace_forbidden` in its `when`.
  - New: `test_managed_cluster_rbac_records_forbidden_agent_namespace` asserts:
    - the task `Record forbidden managed cluster agent namespace read` exists;
    - its denied entry has the reason literal `agent_namespace_forbidden`;
    - its `when` uses the forbidden fact.
  - Assert that an unserved Namespace kind records `agent_namespace_api_unavailable`
    only when the forbidden fact is false. The enforced-policy and probe-condition guards
    that caught review mutations stay, as approved in ruling (c).
  - Assert that the summary names the governing hub, conditions re-apply on the unchanged
    shipped policy, directs custom or hand-maintained Roles to their own configuration,
    and refers to the diff-first RBAC requirements.
- [ ] **Step 2: Flip the runtime 403 test.** Rename it
  `test_spoke_rbac_forbidden_agent_namespace_read_is_a_named_rbac_failure`. It asserts:
  - exit ≠ 0;
  - no `preflight-runtime-error`;
  - `preflight-rbac-managed-clusters` is `fail` and critical, with exactly one denied
    entry, `{"target": "spoke-a", "resource": "namespaces", "verb": "get", "reason": "agent_namespace_forbidden"}`;
  - no SSAR reached the spoke;
  - `recommended_action` names the governing hub and permits re-apply only where
    the governing policy is the shipped file, unchanged.

  The 404 test additionally asserts reason `agent_namespace_missing`.
- [ ] **Step 3: Run.**
  Run: `$COL_CUR ansible_collections/tomazb/acm_switchover/tests/unit/test_rbac_bootstrap_contracts.py` and
  `$COL_CUR ansible_collections/tomazb/acm_switchover/tests/integration/test_preflight_role.py -k spoke_rbac`
  Expected: the new and changed structural tests FAIL; the runtime 403 and 404 tests
  FAIL; 200 and 401 pass.
- [ ] **Step 4: Implement.**
  - The probe gets `failed_when` as an AND of the two conditions:
    `_rbac_managed_cluster_agent_namespace.failed | default(false)` and
    `not ((_rbac_managed_cluster_agent_namespace.msg | default('') | string) is regex("^Exception '403(?![0-9])"))`.
  - A `set_fact` computes the forbidden fact from the same regex.
  - `Record forbidden ...` runs when the fact is true.
  - `Record unavailable ...` runs when the forbidden fact is false and the Namespace
    kind is unserved. `Record missing ...` requires the forbidden fact to be false, the
    kind to be served, and a result with no resources.
  - Change the `recommended_action` to the design's text.
- [ ] **Step 5: Run.**
  Run: the Step 3 commands.
  Expected: all pass. The ledger records the 403 before (Task A1) and after.
- [ ] **Step 6: Commit** `fix(preflight): report a forbidden agent Namespace read as managed-cluster RBAC (#433)`.

### Task A5: Documents, upgrade note and guardrail

**Files:**
- Modify: `docs/deployment/rbac-requirements.md:337-347, 383-385`
- Modify: `docs/deployment/rbac-deployment.md:287-305`
- Modify: `deploy/acm-policies/README.md` (`:20-31`, `:56-58`, `:78-82`, `:253-264`)
- Modify: `CHANGELOG.md` (`[Unreleased]` → `### Changed`, last bullet)
- Test: `tests/test_documentation_guardrails.py` (one test after `:482`)

- [ ] **Step 1: Write the guardrail.**
  `test_rbac_requirements_document_managed_cluster_namespace_read` asserts the
  `### Managed-Cluster (Spoke) RBAC` section contains `` `namespaces` (`get`) `` and
  `policy-managed-cluster-rbac.yaml`.
- [ ] **Step 2: Run it.** `$PY tests/test_documentation_guardrails.py -k managed_cluster_namespace_read`. Expected: FAIL.
- [ ] **Step 3: Write the documents.** Use the design's fixed texts.
  - `rbac-requirements.md`: list item
    `` `namespaces` (`get`), the `open-cluster-management-agent` Namespace only, for
    operator and validator ``, then the re-apply note. The security bullet names the read.
  - `rbac-deployment.md` Method 3: the managed-cluster apply command and the re-apply
    note.
  - Policies README: the Roles list, the direct-apply Role and an `#### Upgrading` note
    under "Deploy Managed Cluster Policy".
  - `CHANGELOG.md`: the design's `### Changed` bullet, verbatim.
- [ ] **Step 4: Run.** `$PY tests/test_documentation_guardrails.py`. Expected: all pass.
- [ ] **Step 5: Commit** `docs(rbac): document the agent Namespace read and the policy re-apply (#433)`.

### Task A6: Verify the slice and draft the PR body

- [ ] **Run the RBAC and Python set.**
  `$PY tests/test_rbac_validator.py tests/test_check_rbac.py tests/test_rbac_integration.py tests/test_rbac_collection_parity.py tests/properties/test_rbac_properties.py tests/test_documentation_guardrails.py`
  Expected: all pass.
- [ ] **Run the collection set on both lanes, min then current.**
  `$COL_MIN` then `$COL_CUR` on:
  - `ansible_collections/tomazb/acm_switchover/tests/unit/test_rbac_bootstrap_contracts.py`;
  - `.../tests/unit/plugins/modules/test_acm_rbac_validate.py`;
  - `.../tests/integration/test_preflight_role.py -k "spoke_rbac or rbac"`.

  Expected: all pass on each lane.
- [ ] **Run the formatting gates on changed Python.** Use the `requirements-dev.txt`
  versions through uv, on the changed `.py` files:
  - `black --check --line-length 120 --diff <files>`;
  - `isort --check-only --profile black --line-length 120 <files>`;
  - `flake8 --count --select=E9,F63,F7,F82 --show-source <files>`.

  Expected: "would be left unchanged", no isort output, and a count of 0.
- [ ] **Check the protected-file diff.** `git diff --name-only origin/ansible...HEAD -- docs/ACM_SWITCHOVER_RUNBOOK.md .claude/skills completions get-pip.py '*.lock'`
  Expected: empty.
- [ ] **Run `git fetch origin`.** If `origin/ansible` moved, rebase and re-run the
  focused sets.
- [ ] **Write the draft PR body** to the scratchpad. It covers summary, a surfaces table
  with each of the 23 items and its handling, "Operator action", "Not verified" (three
  items), tests run, and `Refs #433`. No push.

---

## Slice B. Python preflight spoke check

### Task B1: Move the kubeconfig glue into `lib/` (no behaviour change)

**Files:**
- Modify: `modules/post_activation.py:1430-1466, 1665-1681`
- Modify: `lib/kubeconfig_merge.py`, `lib/kubeconfig_snapshot.py`
- Test: `tests/test_kubeconfig_merge.py`, `tests/test_post_activation_snapshot.py`

**Interfaces:**
- Produces:
  - `lib/kubeconfig_merge.load_spoke_kubeconfig(kubeconfig_env: Optional[str]) -> Tuple[Dict[str, List[Dict[str, Any]]], Dict[Tuple[str, str], str]]`.
    It warns about an ignored size override, then calls
    `load_merged_kubeconfig_with_sources(kubeconfig_env, MAX_KUBECONFIG_SIZE)`.
  - `lib/kubeconfig_snapshot.snapshot_for_context(merged: Dict, sources: Dict[Tuple[str, str], str], context_name: str) -> SpokeSnapshot`.
    It is today's `_spoke_snapshot` body plus `_source_dir`, and logs the same refusal
    line.
  - `PostActivationVerification._load_kubeconfig_data` and `_spoke_snapshot` keep their
    names and delegate.

- [ ] **Step 1:** Write `test_snapshot_for_context_matches_post_activation_snapshot` and
  `test_load_spoke_kubeconfig_returns_sources`. Run them: FAIL (import error).
- [ ] **Step 2:** Implement and delegate.
  Run: `$PY tests/test_post_activation.py tests/test_post_activation_endpoint_identity.py tests/test_post_activation_kubeconfig_integrity.py tests/test_post_activation_snapshot.py` and the new tests.
  Expected: all pass, unchanged.
- [ ] **Step 3: Commit** `refactor(kubeconfig): share the spoke load and snapshot glue (#433)`.

### Task B2: Probe one spoke in `lib/rbac_validator.py`

**Files:**
- Modify: `lib/rbac_validator.py`, `lib/constants.py`
- Test: `tests/test_rbac_validator.py`

**Interfaces:**
- Produces:
  - `probe_managed_cluster_rbac(api_client: ApiClient, permissions: Dict[str, List[Tuple[str, str, List[str]]]], request_timeout: int) -> Tuple[str, List[Tuple[str, str, str]]]`,
    returning `(reason, denied)`. `denied` holds `(verb, group, resource)` triples, and is
    non-empty only for `permission_denied`.
  - Reason constants in `lib/constants.py`:
    - `MANAGED_CLUSTER_RBAC_VALIDATED = "validated"`
    - `MANAGED_CLUSTER_RBAC_PERMISSION_DENIED = "permission_denied"`
    - `AGENT_NAMESPACE_MISSING = "agent_namespace_missing"`
    - `AGENT_NAMESPACE_FORBIDDEN` (from A3)
    - `MANAGED_CLUSTER_RBAC_REVIEW_FAILED = "review_failed"`
    - `MANAGED_CLUSTER_RBAC_UNREACHABLE = "unreachable"`
    - `http_<status>` is built at runtime.
  - `check_permission` and the new function share `_build_access_review(api_group, resource, verb, namespace) -> V1SelfSubjectAccessReview`.

- [ ] **Step 1: Write the tests.** Mock `CoreV1Api.read_namespace` and
  `AuthorizationV1Api.create_self_subject_access_review` per case:
  - 200 with all allowed → `("validated", [])`;
  - one denied → `("permission_denied", [("patch", "apps", "deployments")])`, and all
    reviews still run;
  - 404 → `agent_namespace_missing`, with no reviews;
  - 403 → `agent_namespace_forbidden`, with no reviews;
  - 401 or 500 → `http_401` or `http_500`;
  - urllib3 `MaxRetryError` → `unreachable`;
  - a review returning `status=None` → `review_failed`;
  - the exact review set equals the operator table (6 reviews).

  Run them: FAIL.
- [ ] **Step 2:** Implement with `_request_timeout=request_timeout` on every call. Run:
  pass. **Commit** `feat(rbac): probe managed-cluster RBAC over a supplied client (#433)`.

### Task B3: `ManagedClusterRbacValidator`

**Files:**
- Create: `modules/preflight/managed_cluster_rbac.py`
- Modify: `modules/preflight/__init__.py`
- Test: `tests/test_preflight_managed_cluster_rbac.py` (new)

**Interfaces:**
- Consumes: B1 `snapshot_for_context`; B2 `probe_managed_cluster_rbac`;
  `managed_cluster_url`, `select_spoke_context` and `build_api_client`; `new_private_dir`
  and `remove_private_dir`.
- Produces:
  - `ManagedClusterRbacValidator(reporter).run(merged: Dict, sources: Dict[Tuple[str, str], str], managed_clusters: List[Dict]) -> None`.
    It records one result, `RBAC Permissions (managed clusters)`, critical.
  - `ManagedClusterRbacValidator(reporter).record_restore_only() -> None`. It records a
    passing, non-critical result whose message is `not run in restore-only (no_inventory)`.

- [ ] **Step 1: Write the tests.** All of them FAIL at first.
  - The design's "Testing and verification" Python list.
  - The three message examples, verbatim.
  - Exactly one critical result when any cluster fails; the `no_context` cluster is named
    under `Skipped (no kubeconfig context)` and does not fail the result.
  - A worker-timeout case with a patched `KLUSTERLET_WORKER_TIMEOUT`.
  - A cleanup-failure case: `remove_private_dir` raises `SnapshotError` →
    `credential_cleanup_failed`.
  - No `caplog` record contains a fake API's body text.
- [ ] **Step 2: Implement.** Use a `ThreadPoolExecutor(CLUSTER_VERIFY_MAX_WORKERS)`. The
  `KLUSTERLET_WORKER_TIMEOUT` deadline classifies unfinished workers and does not bound
  wall-clock completion. Mark them `worker_timeout`, cancel queued work and wait for
  running workers to finish before removing the credential directory and publishing
  the result. Every reason except `validated` and `no_context` is critical. Run: pass.
- [ ] **Step 3: Commit** `feat(preflight): check managed-cluster RBAC in Python preflight (#433)`.

### Task B4: Wire it into the coordinator

**Files:**
- Modify: `modules/preflight_coordinator.py:145-316, 318-356`
- Modify: `lib/constants.py:325-349` (add `("Kubeconfig load", "Kubeconfig load")`)
- Test: `tests/test_preflight_coordinator.py`

**Interfaces:**
- Produces: `_validate_primary_managed_cluster_inventory()` keeps its return value. It
  stores `self._managed_cluster_inventory: Optional[List[Dict]]`, which is `None` when the
  read failed or in restore-only.
- New: `_validate_managed_cluster_rbac() -> None`, called before `print_summary()`. It
  does the following:
  - in restore-only, calls `record_restore_only()` and returns;
  - returns if `skip_rbac_validation` is set or the inventory is `None`;
  - otherwise calls `load_spoke_kubeconfig`. On a `SwitchoverError` it records
    `Kubeconfig load` critical failed with the loader's text and stops. On success it
    records `Kubeconfig load` passed and runs the validator.

- [ ] **Step 1: Write the tests.** All FAIL at first.
  - The order: the spoke result follows `ManagedClusterInventory`.
  - One strict inventory read.
  - Skipped under `skip_rbac_validation`; skipped after a failed inventory read.
  - Restore-only records `no_inventory`.
  - A load failure records `Kubeconfig load` critical and no spoke result.
  - Validate-only and dry-run run the check.
- [ ] **Step 2:** Implement. Run the coordinator, reporter and constants tests: pass.
  **Commit** `feat(preflight): run the spoke RBAC check after the inventory read (#433)`.

### Task B5: Parity and collection coverage

**Files:**
- Create: `tests/ansible_engine/test_managed_cluster_rbac_preflight_parity.py`
- Modify: `test_preflight_role.py` (validate mode; a mapped cluster without a kubeconfig is
  not selected)

- [ ] **Step 1:** Write the engine test over shared fake spokes: all granted, one denied,
  404, 403 and unreachable. Assert the same verdict (pass or fail) and critical severity
  in both. Run on one lane: pass.
- [ ] **Step 2: Commit** `test(parity): spoke RBAC preflight verdict parity (#433)`.

### Task B6: Documents

**Files:**
- Modify: `docs/ansible-collection/parity-matrix.md:99` and its parity-test table
- Modify: `CHANGELOG.md` (`### Added`), `ansible_collections/tomazb/acm_switchover/docs/coexistence.md:285-292`
- Modify: `docs/reference/validation-rules.md`, `docs/operations/usage.md`
- Modify: `docs/deployment/rbac-requirements.md:343-347`, `README.md:298`
- Modify: `behavior-map.md`, `architecture.md`, `testing.md`

- [ ] **Step 1:** Apply the design's texts, merging with #432 by issue order. Run the
  documentation guardrails and the parity-matrix tests: pass.
- [ ] **Step 2: Commit** `docs(parity): record Python spoke RBAC preflight as dual-supported (#433)`.

### Task B7: Verify slice B

- [ ] Run the root lane selection for the changed modules, both collection lanes for the
  touched files, `ansible-engine-parity` on one lane, the formatting and type gates, and
  the protected-file diff. Run `graphify update .`. Draft the PR body. No push.
