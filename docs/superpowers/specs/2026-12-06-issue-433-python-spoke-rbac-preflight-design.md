# Python preflight managed-cluster (spoke) RBAC check

Approved by the operator on 2026-12-06.
Governing issue [#433](https://github.com/tomazb/rh-acm-switchover/issues/433).
Related: [#350](https://github.com/tomazb/rh-acm-switchover/issues/350),
[#419](https://github.com/tomazb/rh-acm-switchover/issues/419), PR #431.

## Scope

Two deliveries, in this order (see "Size and delivery"):

- **A. Spoke RBAC grant.** `get` on the `open-cluster-management-agent` Namespace joins
  the managed-cluster permission set on every surface. Collection preflight and
  `check_rbac.py --managed-cluster` report a forbidden Namespace read as a named RBAC
  failure. Collection discovery records an unserved Namespace kind separately.
- **B. Python preflight spoke check.** `lib/rbac_validator.py`, a new validator in
  `modules/preflight/`, its wiring in `modules/preflight_coordinator.py`, a
  behaviour-preserving move of kubeconfig glue out of `modules/post_activation.py`, the
  engine parity test, and the parity documents.

Slice A shipped through #593. Slice B uses `feat/433-python-spoke-rbac-preflight` from the
current `origin/ansible`. No protected file and no `AGENTS.md` edit is needed: the runbook, its TL;DR and
`.claude/skills/**` do not mention spoke RBAC, `check_rbac.py --managed-cluster` or the
managed-cluster policy (searched at the base).

## Issue facts re-verified at the base

Correct: the gap, the Collection task file, parity-matrix line 99, and
`check_rbac.py --managed-cluster` as Python's only spoke check. Corrections and
additions:

- **Python has no per-cluster kubeconfig input.** It discovers a spoke context by URL
  from the validated `KUBECONFIG` merge (`select_spoke_context`). `coexistence.md`
  already records this input-model difference for the klusterlet path.
- **The static manifests and the Helm chart hold no managed-cluster role.** The set lives
  in `lib/rbac_validator.py:221-234`, `acm_rbac_validate.py:222-235` and
  `deploy/acm-policies/policy-managed-cluster-rbac.yaml:130-138, 164-172`. All three agree
  today. No test holds the policy equal to the matrix, and no test reads the policy.
- **The Collection has no runtime test of this check**, only structural ones
  (`tests/unit/test_rbac_bootstrap_contracts.py:80-150`). It loops clusters sequentially.
- **The namespace probe needs a permission the matrix does not grant.** Decision 2 fixes
  that.
- **Post-activation stops on a spoke it cannot prove.** This is the reason for decision
  3; see "Why decision 3 is critical".
- **`check_rbac.py:208` points to an anchor that does not exist**
  (`rbac-deployment.md#managed-cluster-rbac`). Delivery A fixes it.
- **The documented spoke identity is not the policy's identity.**
  `scripts/generate-merged-kubeconfig.sh:244-251` in `--managed-cluster` mode mints a token
  for `open-cluster-management-agent/klusterlet` (`scripts/constants.sh:92-93`). The policy
  binds its Roles to `acm-switchover/acm-switchover-operator` and `-validator`. This is
  pre-existing and out of scope here; see "Not verified".
- **#350 is partly stale.** Only the fail-closed load remains. PR #351 is that load.
- Python hub RBAC still logs the API's SSAR `reason`. Not changed here; the new path does
  not.

## Intent and why

A Python run can pause backups and activate the restore, then fail in post-activation
because its identity may not patch the bootstrap secret or restart the klusterlet on a
spoke. The Collection refuses such a run at preflight. The owner decided on 2026-12-01
that this difference is fixed before 2.0, so the capability can be `dual-supported`.

## Goals, non-goals, anti-goals

Goals:

- Before any mutation, Python proves the operator managed-cluster permission set on every
  spoke it has a kubeconfig context for. Preflight fails wherever post-activation would
  stop; only a spoke with no context is skipped, as post-activation skips it.
- One permission matrix, which the least-privilege Role grants in full. A forbidden
  Namespace read is a named RBAC failure in both form factors and in `check_rbac.py`,
  never a runtime error.
- One kubeconfig resolution path. Every outcome has a fixed reason, and no API or
  exception text appears in a Python preflight log line or stored message.

Non-goals: a new CLI flag or per-cluster opt-out; changing post-activation klusterlet
behaviour; sanitising Python hub RBAC logging; a state or report schema change;
reconciling the merged-kubeconfig script's spoke identity with the policy's (follow-up).

Anti-goals: a second way to pick or open a spoke kubeconfig; reporting a cluster as
validated when it was not looked at; failing preflight over a cluster the run has no
kubeconfig context for; a ClusterRole for the namespace read.

## Constraints

- Parity contract: mirrored implementation, no cross-import, parity tests.
- RBAC cross-surface contract (`AGENTS.md`, "RBAC Cross-Surface Contract"): every
  surface below is reviewed, changed or recorded as unaffected.
- Preflight routes through `PreflightValidator`. Post-activation keeps proving its own
  targets, so nothing is cached from preflight.
- Spoke clients are built only from the validated merge through `build_snapshot` and
  `build_api_client` (R4-06). The official loader is not used for spokes.
- Commit `051ef43f`: preflight logs carry code-controlled text only.
- Root tests must not import `ansible` at import time.

## Approaches

1. **New preflight validator over shared helpers (chosen).**
   `ManagedClusterRbacValidator` in `modules/preflight/` selects targets and builds clients
   with the `lib/` functions post-activation uses. It asks one new `lib/rbac_validator.py`
   function to probe the namespace and run the reviews against a supplied `ApiClient`.
2. **Extend `validate_rbac_permissions`.** It raises on the first failing hub, logs API
   reasons, and would pull kubeconfig discovery and a thread pool into
   `lib/rbac_validator.py`.
3. **`KubeClient(context=...)` per spoke**, as `check_rbac.py` does. It uses the official
   loader, so it accepts credentials post-activation refuses and skips the endpoint proof:
   a second resolution surface, which the issue forbids.

## Operator decisions (2026-12-06)

1. **Sequence #350.** The validated kubeconfig load is the first step of the spoke check
   and records its own critical result, `Kubeconfig load`. It does not run under
   `--skip-rbac-validation`, in restore-only, or after a failed inventory read. Seam: the
   coordinator loads once and passes the result in; the spoke validator never loads.
   #350 follows and makes the load unconditional.
2. **Option b.** Grant `get` on the agent Namespace so the probe is permitted for a
   least-privilege identity (delivery A). Update existing deployments via the
   [diff-first upgrade procedure](../../deployment/rbac-requirements.md#managed-cluster-spoke-rbac).
3. **Critical (revised 2026-12-06).** Preflight fails wherever post-activation would
   stop. Only a spoke with no kubeconfig context (`no_context`) is skipped, as
   post-activation skips it. Critical, each with its existing reason:
   - an ambiguous or near-matching context, an unverified or mismatched endpoint;
   - no usable URL;
   - a refused credential or TLS setting (the `REASON_*` set);
   - unreachable, `http_<status>`;
   - a review that errors or returns no status;
   - a worker timeout.

   There is no "not checked" class and no warning result: the result is pass or critical
   failure. `credential_cleanup_failed` stays critical.
4. **Restore-only** does not run the check. It records a passing, non-critical result
   with reason `no_inventory`.

### Why decision 3 is critical

The first wording of decision 3 ("not checked") rested on post-activation classifying
such a spoke as unverified and continuing. At the base it does not continue; the
orchestrator confirmed this at `modules/post_activation.py:1283-1294`.

- `PostActivationVerification._verify_klusterlet_targets` (`modules/post_activation.py:1264-1294`)
  puts `unverified`, `failed` and timed-out clusters into `blocking` and raises
  `SwitchoverError` before any remediation. The klusterlet verify docstring
  (`:1215-1228`) states this.
- Unusable contexts are classified `unverified` at `:928, 933, 942, 947` and `:1711`.
- Connection errors, 401 and 5xx are classified `failed` at `:952` and `:1714-1747`.
- Only `no_context` and `unreachable` are non-fatal. `unreachable` there means the
  klusterlet secret is absent or carries no readable hub (`:1735, 1752`), which preflight
  does not read.

A preflight that let these through would pause backups and activate the restore, and
post-activation would then stop on the same spoke. That is the failure #433 exists to
move ahead of the first mutation. Making them critical closes it and brings Python to the
Collection's verdict wherever the Collection already fails.

## A. Spoke RBAC grant (decision 2b)

### How the grant is expressed

Add this rule to the existing `Role` objects in `open-cluster-management-agent`, with no
`resourceNames`:

```yaml
- apiGroups: [""]
  resources: ["namespaces"]
  verbs: ["get"]
```

No ClusterRole and no ClusterRoleBinding is needed. The grant works because of three
pieces of Kubernetes source, all at v1.33.0 (read from source, not run on a cluster):

1. **The request is attributed to the namespace it names.**
   `RequestInfoFactory.NewRequestInfo`, in
   `staging/src/k8s.io/apiserver/pkg/endpoints/request/requestinfo.go:194-221`, sets
   `requestInfo.Namespace = currentParts[1]` for `/api/v1/namespaces/{name}` (`:196`),
   then `Name = {name}` (`:217`) and `Resource = namespaces` (`:220`). The same lines
   appear in
   `k8s.io/apiserver` 0.36.4. A GET of the Namespace `open-cluster-management-agent`
   therefore carries namespace `open-cluster-management-agent`.
2. **RoleBindings in that namespace are consulted.**
   `RBACAuthorizer.Authorize`, in `plugin/pkg/auth/authorizer/rbac/rbac.go:78`, calls
   `VisitRulesFor(ctx, user, requestAttributes.GetNamespace(), ...)`.
   `DefaultRuleResolver.VisitRulesFor`, in
   `pkg/registry/rbac/validation/rule.go:179-220`, visits ClusterRoleBindings, then, when
   `len(namespace) > 0`, the RoleBindings of that namespace (`:208-209`). The existing
   RoleBinding in the agent namespace therefore applies.
3. **Name matching.** `rbac.go:178-188` (`RuleAllows`) and
   `pkg/apis/rbac/v1/evaluation_helpers.go:80-92` (`ResourceNameMatches`) let a rule with
   no `resourceNames` match any name. A rule with `resourceNames` matches only an equal
   name.

Sources: <https://github.com/kubernetes/kubernetes/blob/v1.33.0/staging/src/k8s.io/apiserver/pkg/endpoints/request/requestinfo.go>,
<https://github.com/kubernetes/kubernetes/blob/v1.33.0/pkg/registry/rbac/validation/rule.go>,
<https://github.com/kubernetes/kubernetes/blob/v1.33.0/plugin/pkg/auth/authorizer/rbac/rbac.go>,
<https://github.com/kubernetes/kubernetes/blob/v1.33.0/pkg/apis/rbac/v1/evaluation_helpers.go>.

**Why this is the narrowest grant that works.** A RoleBinding is only visited for
requests attributed to its own namespace, so the rule authorizes GET of exactly one
object, the agent Namespace. It does not authorize LIST or WATCH of namespaces: those
requests carry an empty namespace and need a ClusterRole: for `/api/v1/namespaces`,
`currentParts` has one element, so `NewRequestInfo` never sets `requestInfo.Namespace`
(the `len(currentParts) > 1` guard, `requestinfo.go:194-196`). A
ClusterRole bound cluster-wide would expose every Namespace. A ClusterRole bound by a
RoleBinding grants the same as the Role but adds a cluster-scoped object.

**Why no `resourceNames`.** Within this Role, `resourceNames` would add nothing, because
the request name always equals the namespace. It would also break both access-review
builders: `RBACValidator.check_permission` and `run_ssar.yml` send no name, so a
name-restricted rule would deny the review the matrix asks for.

The RBAC reference page says cluster-scoped resources need a ClusterRole. That holds for
listing namespaces, but not for reading one Namespace by name, for the reason in point 1.

### Which identities get it

| Identity | Gets `get namespaces` | Why |
| --- | --- | --- |
| Spoke operator (`acm-switchover-operator` Role, agent namespace) | yes | Preflight probes the namespace before the reviews, in both form factors |
| Spoke validator (`acm-switchover-validator` Role, agent namespace) | yes | `check_rbac.py --managed-cluster --role validator` runs the same probe. `get` keeps the validator tables free of mutating verbs (`tests/properties/test_rbac_properties.py:616-630`) |
| Decommission extension (`deploy/rbac/extensions/decommission`) | no | Hub-only ClusterRole; decommission never reads a spoke |
| Hub operator and validator | no change | Hub roles already read namespaces cluster-wide (`rbac-requirements.md`, guarded by `tests/test_documentation_guardrails.py:460-470`) |

The matrix grows by one review per spoke: operator 5 → 6, validator 2 → 3.

### Surfaces

Every surface named by the `AGENTS.md` RBAC cross-surface contract, plus the
policy-specific ones.

| # | Surface | File and line | Change |
| --- | --- | --- | --- |
| 1 | Python matrix | `lib/rbac_validator.py:221-234` | add `("", "namespaces", ["get"])` as the first row of `OPERATOR_` and `VALIDATOR_MANAGED_CLUSTER_NAMESPACE_PERMISSIONS` |
| 2 | Python spoke probe | `lib/rbac_validator.py:729-736` (`validate_managed_cluster_permissions`) | a 403 from `_namespace_exists_cached` becomes an error entry `agent_namespace_forbidden`; the reviews for that namespace are skipped. Other API errors still raise |
| 3 | Collection matrix | `plugins/modules/acm_rbac_validate.py:222-235` | the same row in both tables |
| 4 | Collection probe | `roles/preflight/tasks/validate_managed_cluster_rbac.yml` | Tolerate a 403 as `agent_namespace_forbidden`, record `agent_namespace_missing` for an empty read of a served kind, and record `agent_namespace_api_unavailable` for unserved discovery only when the forbidden fact is false. |
| 5 | Collection summary | `roles/preflight/tasks/validate_rbac.yml:112` | `recommended_action` names the re-apply (text below) |
| 6 | Diagnostic CLI | `check_rbac.py:203-208` | remediation names the re-apply; the dead anchor points to `docs/deployment/rbac-requirements.md#managed-cluster-spoke-rbac`. `:230-234` is unchanged and no longer reached on a 403 |
| 7 | ACM policy | `deploy/acm-policies/policy-managed-cluster-rbac.yaml:130-138` (operator Role), `:164-172` (validator Role), header comment `:8-10`, description `:21-24` | add the rule to both Roles with comment `# Namespace - preflight confirms the agent namespace exists`; header and description mention the read |
| 8 | Root manifests `deploy/rbac/` | none (searched: no `open-cluster-management-agent` object) | unaffected, hub-only |
| 9 | Bundled copy `roles/rbac_bootstrap/files/deploy/rbac/` | none | unaffected; mirrors item 8 (`test_collection_bundled_rbac_manifests_match_root_manifests`) |
| 10 | Helm chart `deploy/helm/acm-switchover-rbac/` | none | unaffected, hub-only |
| 11 | Collection wiring `preflight`, `decommission`, `rbac_bootstrap` | `preflight` per items 4-5; `decommission` and `rbac_bootstrap` none | the bootstrap applies hub manifests only |
| 12 | Doc: requirements | `docs/deployment/rbac-requirements.md:337-347` (spoke list and paragraph), `:383-385` (mitigations) | add `namespaces` (`get`, the agent Namespace only, operator and validator); add an upgrade note; the paragraph covers both form factors (delivery B) |
| 13 | Doc: deployment | `docs/deployment/rbac-deployment.md:287-305` (Method 3 names only the hub policy) | add the managed-cluster policy apply command and the re-apply note |
| 14 | Doc: implementation | `docs/development/rbac-implementation.md` | none: it has no spoke content (`:41` is the hub policy) |
| 15 | Doc: live certification | `docs/deployment/rbac-live-certification.md` | none: spokes are not live-certified today; recorded under "Not verified" |
| 16 | Policies README | `deploy/acm-policies/README.md:20-31`, `:56-58` (Roles list), `:78-82` (deploy), `:253-264` (direct-apply Role) | the Roles list and the direct-apply example gain the rule; an "Upgrading" note goes under "Deploy Managed Cluster Policy" |
| 17 | Changelog | `CHANGELOG.md` `[Unreleased]` → `### Changed` (heading at `:179`) | bullet below |
| 18 | Python tests | `tests/test_rbac_validator.py:871-935`; `tests/test_check_rbac.py:133-170` | add: 403 gives `(False, [agent_namespace_forbidden entry])` with no exception; 500 still raises; the report shows the re-apply line and the fixed anchor. The exact-set test (`:884`) derives from the table and passes unchanged |
| 19 | Matrix parity and properties | `tests/test_rbac_collection_parity.py:409`; `tests/properties/test_rbac_properties.py:616-630`; `tests/test_rbac_integration.py:43, 149, 920-937` | pass unchanged (they derive from the tables or check namespaces only) |
| 20 | New guard: policy equals matrix | `tests/test_rbac_integration.py`, next to `_POLICY_PATH` (`:952`) | parse the two agent Roles out of the policy's object templates and assert their rules equal the two tables exactly |
| 21 | Collection unit tests | `tests/unit/plugins/modules/test_acm_rbac_validate.py:626-680`; `tests/unit/test_rbac_bootstrap_contracts.py:118, 139-150` | assert the `namespaces` row in both scopes; replace `"failed_when" not in namespace_check` (`:118`) with assertions on the 403-only tolerance; update the missing-namespace test for the new gating and fixed reason |
| 22 | Collection runtime test | `tests/integration/test_preflight_role.py` (fake API with SSAR handler, `:60-260`) | add a Namespace GET handler and cases for 200, 404, 403 and 401 (below) |
| 23 | Doc guardrail | `tests/test_documentation_guardrails.py:450-482` | one assertion that the spoke list in `rbac-requirements.md` includes `namespaces` with `get` |

Counts: 7 surfaces change product code or manifests (items 1-7). 4 documents change
(items 12, 13, 16, 17). 7 test files change, including the new guard (items 18 and
20-23). 6 surfaces are reviewed and unaffected (items 8-11, 14 and 15). Item 19 passes
unchanged. No protected file is affected.

### What an identity with the old Role sees

An identity bound only to a Role applied before this change still gets a 403 on the
probe.

| Surface | Today, at the base (read from source, not reproduced) | Pinned by | After delivery A |
| --- | --- | --- | --- |
| Collection preflight | `k8s_info` fails: kubernetes.core 6.6.0 turns the 403 into `fail_json` with a message beginning `Exception '403`. The block rescue in `post_identity.yml:183-252` records `preflight-runtime-error` with reason `runtime_error`, naming the task `Verify managed cluster agent namespace exists`. The raw message goes to the checkpoint error | only structurally: `test_rbac_bootstrap_contracts.py:118` asserts the probe has no `failed_when`. No runtime test | `preflight-rbac-managed-clusters`, critical fail, with a denied entry `{target, api_group: "", resource: namespaces, verb: get, namespace: none, reason: agent_namespace_forbidden}` and the diff-first `recommended_action`. |
| `check_rbac.py --managed-cluster` | `KubeClient.get_namespace` (`@api_call`, `lib/kube_client.py:658-667`) logs `Failed to get namespace: HTTP 403` and re-raises. `check_rbac.py:230-234` logs `Error during RBAC validation: <API text>`; exit 1 | none | the report prints `✗ STATUS: PERMISSION VALIDATION FAILED` with `Missing permission in open-cluster-management-agent: get core/namespaces (agent_namespace_forbidden)` and the remediation block; exit 1. The `@api_call` error line still appears first |
| Python preflight (delivery B) | no spoke check | — | `RBAC Permissions (managed clusters)`, critical, `<cluster> (agent_namespace_forbidden: get namespaces)` plus the diff-first reference |

Collection probe rule for the builder:

- A failed `k8s_info` result is tolerated only when its message matches the anchored
  pattern `^Exception '403` followed by a non-digit. Everything else still fails the task,
  so 401, 5xx, TLS and connection errors keep today's `preflight-runtime-error`
  (decision 3's Collection side).
- After a tolerated 403 the registered result has `failed: false` and no `resources`.
  The `Record missing` condition (`:32-34`) would therefore fire, so it must exclude the
  forbidden case. The expand, review and collect tasks are gated on `resources` and skip
  correctly.
- The match is pinned by running real kubernetes.core against the fake API, not only by
  the structural test.

The builder pins today's behaviour first: the runtime 403 case in item 22 asserts
`preflight-runtime-error`. The builder then makes the change and flips the assertion.

Slice A shipped with three [owner rulings](https://github.com/tomazb/rh-acm-switchover/pull/581#issuecomment-7478190074).
They made the upgrade instruction conditional, distinguished unserved discovery from a
missing Namespace, and retained the additional guards that caught demonstrated mutations.
The [Slice B amendments](https://github.com/tomazb/rh-acm-switchover/issues/433#issuecomment-7488359740)
also clarify timeout reporting and the focused test selection.

Fixed reason codes and upgrade guidance:

- Collection preflight classifies an unserved Namespace kind as
  `agent_namespace_api_unavailable` only when the forbidden fact is false. A forbidden
  read remains `agent_namespace_forbidden`. An empty result for a served kind remains
  `agent_namespace_missing`.
- The Collection `recommended_action` and the `check_rbac.py` remediation refer to the
  [diff-first upgrade procedure](../../deployment/rbac-requirements.md#managed-cluster-spoke-rbac).
  Re-apply the shipped policy only where the governing-hub diff confirms the policy is
  the shipped policy with only the documented changes to the rules and description.
  For customized policies or hand-maintained Roles, add `get` on `namespaces` without
  `resourceNames` through the operator's configuration or by hand.
- Python preflight adds this sentence once if any cluster has `agent_namespace_forbidden`:
  `Use the diff-first procedure in docs/deployment/rbac-requirements.md#managed-cluster-spoke-rbac to grant get on the agent Namespace.`

### Upgrade guidance

The Slice A changelog and deployment docs give the conditional instruction:

- **`CHANGELOG.md`**, `[Unreleased]` → `### Changed`: the spoke operator and validator
  Roles now grant `get` on the `open-cluster-management-agent` Namespace. Use the
  [diff-first upgrade procedure](../../deployment/rbac-requirements.md#managed-cluster-spoke-rbac)
  before re-applying the policy. Update customized policy or hand-maintained Roles
  through their owning configuration. See [#433](https://github.com/tomazb/rh-acm-switchover/issues/433).
- **`docs/deployment/rbac-requirements.md`**, at the end of "Managed-Cluster (Spoke)
  RBAC" (`:347`): the same instruction in two sentences.
- **`deploy/acm-policies/README.md`**, a short "Upgrading" note under "Deploy Managed
  Cluster Policy" (`:78`). The same note goes in `rbac-deployment.md` Method 3 (`:287`).
- **2.0 release notes** (#419 owns them): one line under the upgrade or breaking section.
  The orchestrator relays it to #419, because this branch does not edit that file.

## B. Python preflight spoke check

### Order and flow

Hub RBAC stays first. The spoke check runs at the end of `validate_all()`, after
`_validate_primary_managed_cluster_inventory()`, and reuses that one strict read. All of
preflight precedes PRIMARY_PREP, the first mutation.

`--dry-run` and `--validate-only` run the check unchanged. It issues one Namespace GET
and six access reviews per spoke, which the Collection's validate mode also treats as
non-mutating. It writes credential files to a private `0700` directory and removes them.
If the inventory check failed, the spoke check does not run and adds nothing.

Steps:

1. The coordinator runs the validated load (`load_merged_kubeconfig_with_sources` on
   `KUBECONFIG`, with the size limit) and records `Kubeconfig load`.
2. On a load failure, the spoke result is not recorded.
3. Otherwise, for each non-local ManagedCluster: `managed_cluster_url`,
   `select_spoke_context`, `build_snapshot`, `build_api_client`, then the Namespace read
   and the reviews through the new `lib/rbac_validator.py` function. There is no
   name-based fallback.

A cluster stops at its first outcome other than a denial; denials are all collected.
The batch deadline classifies unfinished workers as `worker_timeout`. It does not bound
wall-clock completion. Cancel queued workers, wait for the running workers to finish,
then remove the credential directory and publish the result.

### Outcomes, side by side

| Aspect | Collection after A | Python after B |
| --- | --- | --- |
| Runs when | no earlier critical failure, `skip_rbac_validation` false; modes `execute`, `dry_run`, `validate` | `--skip-rbac-validation` absent; normal, `--dry-run`, `--validate-only`; a failed inventory read or load suppresses it |
| Clusters checked | `acm_switchover_managed_clusters` entries with a `kubeconfig` | non-local ManagedClusters whose API URL selects one context in the validated merge |
| Restore-only | runs for mapped clusters | not run; passing, non-critical, `no_inventory` (decision 4) |
| No kubeconfig for a cluster | not selected; appears in no result | `no_context`: skipped, named in the message, does not affect the result (post-activation skips it too) |
| Nothing to check | no result | one passing, non-critical result |
| Permissions | operator set, with `namespaces` get | the same, from `OPERATOR_MANAGED_CLUSTER_NAMESPACE_PERMISSIONS` |
| Namespace absent (404) | critical, `agent_namespace_missing` | critical, `agent_namespace_missing` |
| Namespace read forbidden (403) | critical, `agent_namespace_forbidden`; reviews skipped | critical, `agent_namespace_forbidden`; reviews skipped |
| Namespace kind unserved in discovery | critical, `agent_namespace_api_unavailable`; no GET or reviews | direct Namespace GET with no discovery step; its HTTP result determines the reason |
| Review denied | critical; the API reason stays in report details | critical, `permission_denied` plus `verb group/resource`; API reason dropped |
| Review errors or has no status | counted as denied, critical (unchanged) | critical, `review_failed`. The form factors agree |
| Unusable context: `context_ambiguous`, `endpoint_mismatch_unverified`, `client_endpoint_mismatch`, snapshot refusal; no usable URL: `endpoint_unavailable`, `endpoint_malformed` | discovery n/a; a mapped kubeconfig or context that cannot be used fails the probe task: `preflight-runtime-error` (unchanged) | critical, with that reason (decision 3). Both fail; which contexts exist to fail is the input-model difference |
| Unreachable, 401, 5xx on the probe or a review | `preflight-runtime-error` on the probe; preflight stops there (unchanged) | critical: `unreachable` or `http_<status>`; other clusters and checks still run. Both fail |
| Batch timeout | n/a (sequential, module defaults) | critical, `worker_timeout` |
| Credential cleanup fails | n/a | critical, `credential_cleanup_failed` |
| Result | `preflight-rbac-managed-clusters`, critical fail or info pass | `RBAC Permissions (managed clusters)`: pass or critical fail |
| Concurrency and timeouts | sequential | `CLUSTER_VERIFY_MAX_WORKERS` (10); `KLUSTERLET_API_READ_TIMEOUT` (30 s) per request; `KLUSTERLET_WORKER_TIMEOUT` (180 s) per batch |

`credential_cleanup_failed` concerns credential files left on the operator's disk, not a
spoke. Post-activation also fails its step on it (`_discard_spoke_material`).

### Fixed reasons and severity

| Class | Reasons | Result |
| --- | --- | --- |
| Validated | `validated` | counts toward pass |
| Skipped | `no_context` | named; does not affect the result |
| Not run | `no_inventory` (restore-only) | passing, non-critical result |
| Critical | `permission_denied`, `agent_namespace_missing`, `agent_namespace_forbidden`, `review_failed`, `endpoint_unavailable`, `endpoint_malformed`, `context_ambiguous`, `endpoint_mismatch_unverified`, `client_endpoint_mismatch`, the `REASON_*` set of `lib/kubeconfig_snapshot.py`, `unreachable`, `http_<status>` (any status but 403/404 on the probe; any status on a review), `worker_timeout`, `credential_cleanup_failed` | critical failure |

The one result `RBAC Permissions (managed clusters)` is a critical failure if any cluster
has a critical reason, and passing otherwise. There is no warning result.

`Kubeconfig load` is its own critical result (decision 1).

### Reporting

- **Log, reporter line.** Category only, per `051ef43f`: `✓ RBAC permissions: passed`
  or `✗ RBAC permissions: failed`. A name starting `RBAC Permissions (` already maps to
  that category. `Kubeconfig load` needs one entry in
  `PREFLIGHT_PUBLIC_CHECK_CATEGORIES` (`lib/constants.py:325-349`).
- **Log, validator lines.**
  - One ERROR line per failed cluster: cluster name, reason and, for a denial,
    matrix-derived `verb group/resource`.
  - One INFO line of counts.
  - Cluster names are those the strict inventory read already validated.
- **Summary block.** A failure is listed under `Failed checks:` as
  `✗ RBAC permissions: failed`, and preflight stops before any mutation.
- **Report.** `RunRecord.record_preflight_results` (`lib/run_record.py:274-281`) stores
  the entry with `check`, `passed`, `critical` and `message`. It reaches
  `preflight-report.json` with no schema change. Message examples:
  - pass: `validated on 4 managed cluster(s). Skipped (no kubeconfig context): c3`
  - critical: `not proven on 3 of 5 managed cluster(s): c1 (permission_denied: patch apps/deployments); c2 (context_ambiguous); c4 (agent_namespace_forbidden: get namespaces). Use the diff-first procedure in docs/deployment/rbac-requirements.md#managed-cluster-spoke-rbac to grant get on the agent Namespace. Skipped (no kubeconfig context): c3`
  - restore-only: `not run in restore-only (no_inventory)`
- A load failure keeps the loader's sanitized text:
  `kubeconfig_load_failed (<code>): <path>`.

### Shared code

- The matrix stays in the `RBACValidator` class tables.
- The new function and `check_permission` share one review-request builder.
- The load wrapper and the snapshot-for-context glue move from
  `PostActivationVerification` into `lib/`. Its methods `_load_kubeconfig_data` and
  `_spoke_snapshot` keep their names and delegate.

## Documents

Sibling #432 edits the adjacent parity row, the validation rules and the changelog.
Merge rule for all three: keep both changes, ordered by issue number.

Delivery A: the changelog `### Changed` bullet and the RBAC documents in items 12, 13 and
16.

Delivery B:

Parity matrix, replace line 99 with:

```markdown
| Managed-cluster (spoke) RBAC validation | implemented | dual-supported | 2 | Both preflights check the operator managed-cluster permission set (`open-cluster-management-agent`: `namespaces` get, `secrets` get/create/patch, `deployments` get/patch) on each managed cluster they have a kubeconfig for, as a critical check that `--skip-rbac-validation` or `skip_rbac_validation` turns off. Both fail preflight on a denied permission, a missing agent namespace, a forbidden read of it, an access review that errors or returns no status, and a kubeconfig that cannot be used or a cluster that cannot be reached. The recorded input-model difference remains in which clusters are checked: the Collection takes the `acm_switchover_managed_clusters` entries with a `kubeconfig`; Python takes the non-local ManagedClusters whose API URL selects a context in the validated `KUBECONFIG` merge, fails on a context it cannot prove (ambiguous or near-matching, no usable URL), and skips a cluster with no matching context, as its post-activation does. The Collection stops at the first such failure with `preflight-runtime-error`; Python names each failed cluster in one result. Python does not run the check in restore-only (#433) |
```

Add to the parity-test table of the same file:

```markdown
| `tests/ansible_engine/test_managed_cluster_rbac_preflight_parity.py` | Python and Collection spoke RBAC preflight reach the same verdict and severity over the same fake managed clusters for every outcome both form factors share: all granted, one denied, namespace 404, namespace 403, an unreachable spoke (#433) |
```

Changelog, last bullet of `[Unreleased]` → `### Added`:

```markdown
- **Python preflight checks managed-cluster (spoke) RBAC, as the Collection does.** For every
  non-local ManagedCluster whose API URL selects a context in the validated `KUBECONFIG` merge,
  preflight proves the operator permissions in `open-cluster-management-agent` (`namespaces`
  get, `secrets` get/create/patch, `deployments` get/patch) and reports
  `RBAC Permissions (managed clusters)`, including under `--dry-run` and `--validate-only`. A
  denied permission, a missing agent namespace or a forbidden read of it fails preflight, and so
  does every spoke post-activation would stop on: a context that cannot be used or proven, a
  cluster that does not answer, a review without a status, a timeout. A cluster with no matching
  context is skipped;
  `--skip-rbac-validation` skips the check; restore-only does not run it. A `KUBECONFIG` that fails
  the fail-closed load now fails preflight (`Kubeconfig load`) instead of first failing in
  post-activation. Refs [#433](https://github.com/tomazb/rh-acm-switchover/issues/433).
```

`ansible_collections/tomazb/acm_switchover/docs/coexistence.md`, two rows appended to the
input-model table (`:285-292`):

```markdown
| Preflight spoke RBAC, a cluster that cannot be proven | critical, named with its reason in `RBAC Permissions (managed clusters)`; other clusters are still checked | critical: a mapped kubeconfig that cannot be used or reached stops preflight (`preflight-runtime-error`); a review without a status counts as denied |
| Preflight spoke RBAC in restore-only | not run; passing result `no_inventory` | runs for the mapped clusters |
```

Other documents:

- **`docs/reference/validation-rules.md`.** A new section after section 8, with its
  contents line, titled `Managed-Cluster (Spoke) RBAC Preflight`. It takes number 9
  unless #432 also adds a section; then #432 is 9 and this is 10. Content: the outcome
  and severity tables above.
- **`docs/operations/usage.md`.** A paragraph `**Preflight managed-cluster RBAC:**`
  directly before `**Post-activation klusterlet remediation:**`, stating which clusters
  are checked, that every outcome but a skipped cluster is critical, and the skip flag.
- **`docs/deployment/rbac-requirements.md:343-347`.** "The collection preflight
  validates" becomes both form factors.
- **`README.md:298`.** `--skip-rbac-validation` covers hub and managed-cluster checks.
- **`behavior-map.md`.** One row mapping the new validator to
  `roles/preflight/tasks/validate_managed_cluster_rbac.yml`.
- **`architecture.md` and `testing.md`.** Add the new file where the preflight
  validators are listed.

## Testing and verification

Delivery A, focused: the item 18 and 20-23 tests; then the RBAC lane from `AGENTS.md`
(Python and Collection RBAC tests, parity, manifest and chart consistency).

Delivery B:

- **Python, `tests/test_preflight_managed_cluster_rbac.py` (new).** Cases:
  - all granted; one denied; namespace 404; namespace 403 (the diff-first sentence appears
    once);
  - cluster with no context (skipped, the result still passes);
  - no usable URL; unusable context; unreachable; `http_500`; review without status;
    worker timeout. Each is critical with its reason;
  - several failed clusters at once (each is named, and other clusters are still checked);
  - load failure; restore-only; `--skip-rbac-validation`;
  - no API text in any message or log record;
  - credential directory removed on success and on failure.
- **`tests/test_preflight_coordinator.py`.** Order, one strict read, validate-only and
  dry-run.
- **`tests/test_rbac_validator.py`.** The new function against the exact matrix.
- The moved-glue files (`tests/test_post_activation.py` and its `_endpoint_identity`,
  `_kubeconfig_integrity` and `_snapshot` siblings) pass unchanged.
- **Collection, `tests/integration/test_preflight_role.py`.** Delivery A's cases plus
  validate mode and a cluster without a kubeconfig. These pin what Python mirrors.
- **Parity.** The engine test above, in lane `ansible-engine-parity`.

Focused commands (no `-n auto` on this host):

```bash
uv run --quiet --no-project --with-requirements requirements.txt \
  --with-requirements requirements-dev.txt python -m pytest \
  tests/test_rbac_validator.py tests/test_check_rbac.py tests/test_rbac_integration.py \
  -q -n 0 -p no:cacheprovider

PYTHONPATH=. uv run --quiet --no-project --with-requirements requirements.txt \
  --with-requirements requirements-dev.txt --with ansible-core --with jsonschema \
  python -m pytest ansible_collections/tomazb/acm_switchover/tests/integration/test_preflight_role.py \
  -q -n 0 -p no:cacheprovider -k spoke_rbac
```

Gates before each PR, from `docs/development/testing.md`:

- the root lane, plus the formatting, import-order, type and security gates;
- the Collection unit, integration and scenario lanes, the syntax check and the build;
- `ansible-engine-parity` (delivery B);
- the documentation guardrails;
- the base-relative protected-file diff.

Exact-head CI covers the whole lanes. Delivery A also gets the RBAC review called for by
`AGENTS.md`.

Mutation testing is on demand. No baseline gates either delivery.

## Size and delivery

**Two PRs, A first.**

- **A, the spoke RBAC grant.** Seven product and manifest surfaces, about 60 changed
  lines. Seven test files, about 250 lines, most of it the fake-API runtime cases. Four
  documents.
  - It stands alone: it fixes a live Collection defect (a least-privilege identity stops
    preflight with a runtime error) and a `check_rbac.py` crash.
  - It carries the operator-facing upgrade action, and it gets the RBAC and security
    review on a small diff.
  - Alone it adds no parity divergence. Python preflight still lacks the check, which is
    the gap already recorded at line 99.
- **B, the Python check.**
  - Product code, about 450 lines: the new validator (~250), the `lib/rbac_validator.py`
    function (~80), the glue move (~60), the coordinator wiring (~40) and the constants.
  - Tests, about 700 lines, including the engine parity test.
  - Ten documents.
  - It depends on A's matrix row and 403 naming. It flips the parity row and carries the
    #432 merge points.

One PR would be about 1,500 lines across about 30 files, and it would mix a manifest
change operators must act on with a feature. #350 follows B.

## Not verified

- **No cluster was used.** That a Role in the agent namespace authorizes the Namespace
  GET is read from Kubernetes v1.33.0 source. It is not exercised on OpenShift, whose
  kube-apiserver uses the same parser and authorizer.
- **The 403 message shape** (`Exception '403...`) is read from kubernetes.core 6.6.0 and
  the client source. Delivery A's runtime test pins it.
- **Re-applying the unchanged shipped policy** is expected to add the rule to the
  existing Roles in place. No live enforcement was tested. Follow the
  [diff-first upgrade procedure](../../deployment/rbac-requirements.md#managed-cluster-spoke-rbac).
- **The spoke identity.** Whether the `klusterlet` service account used by
  `generate-merged-kubeconfig.sh --managed-cluster` can read the Namespace was not
  checked. Re-applying the policy helps only identities bound by the policy's
  RoleBindings. Suggested as a follow-up issue.

## Left to the builder

- Names and signatures of the new `lib/` functions, and the home of the moved glue
  (`lib/kubeconfig_merge.py` or `lib/kubeconfig_snapshot.py`).
- The exception-to-reason mapping, provided each row of the outcome table holds.
- The Collection probe expression, provided only an anchored 403 is tolerated and the
  missing-namespace record excludes it.
- The fake spoke API fixture, and whether the parity test drives the role or the task
  file.
- Exact wording of document paragraphs, within the fixed texts and reasons here.
- The Builder Simplification Gate note and the RBAC surface review.
