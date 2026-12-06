# Python preflight managed-cluster (spoke) RBAC check

Draft for operator approval. Not approved.
Governing issue [#433](https://github.com/tomazb/rh-acm-switchover/issues/433).
Related: [#350](https://github.com/tomazb/rh-acm-switchover/issues/350),
[#419](https://github.com/tomazb/rh-acm-switchover/issues/419), PR #431.

## Scope

Python preflight gains the spoke RBAC check that Collection preflight already has.
The slice covers `lib/rbac_validator.py`, a new validator in `modules/preflight/`, its
wiring in `modules/preflight_coordinator.py`, a behaviour-preserving move of kubeconfig
glue out of `modules/post_activation.py`, tests in both form factors and the documents
below. Collection runtime behaviour changes only if decision 2 is approved.

Branch `fix/433-python-spoke-rbac-preflight`; head, base and merge base
`5d47f42fbca2b61c1eb063fec9873777012d405b` (`origin/ansible`); clean tree. No protected
file and no `AGENTS.md` edit is needed.

## Issue facts re-verified at the base

Correct: the gap, the Collection task file, parity-matrix line 99, and
`check_rbac.py --managed-cluster` as Python's only spoke check. Corrections:

- **Python has no per-cluster kubeconfig input.** It discovers a spoke context by URL
  from the validated `KUBECONFIG` merge (`select_spoke_context`). "Each managed cluster
  whose kubeconfig the run will use" is therefore a derived set. `coexistence.md`
  already records this input-model difference for the klusterlet path.
- **The static manifests and the Helm chart hold no managed-cluster role.** The set
  lives in `lib/rbac_validator.py`, `acm_rbac_validate.py` and
  `deploy/acm-policies/policy-managed-cluster-rbac.yaml`. All three agree (operator:
  `secrets` get/create/patch, `deployments` get/patch; validator: get on both). No test
  holds the policy file equal to the matrix.
- **The Collection has no runtime test of this check**, only structural ones
  (`tests/unit/test_rbac_bootstrap_contracts.py`). It loops clusters sequentially with
  module-default timeouts; `klusterlet_probe_workers` applies to post-activation only.
- **An unreachable spoke is not an RBAC result in the Collection.** The namespace probe
  has no `failed_when` (a test pins that), so the task fails and preflight stops with
  `preflight-runtime-error`.
- **The namespace probe needs a permission the matrix does not grant** (decision 2).
- **#350 is partly stale.** Its "secondary-context endpoint resolution" was replaced in
  PR #356 by the `<cluster>-import` bootstrap server, which does not exist before
  activation. Only the fail-closed load remains. PR #351 is that load; #354 is the
  design amendment; endpoint identity and snapshot clients are #356 and #359.
- Python hub RBAC still logs the API's SSAR `reason` and stores exception text
  (`check_permission`, `_validate_hub`). Not changed here; the new path avoids both.

## Intent and why

A Python run can pause backups and activate the restore, then fail in post-activation
because its identity may not patch the bootstrap secret or restart the klusterlet on a
spoke. The Collection refuses such a run at preflight. The owner decided on 2026-12-01
that this difference is fixed before 2.0, so the capability can be `dual-supported`
without a footnote.

## Goals, non-goals, anti-goals

Goals:

- Before any mutation, Python proves the operator managed-cluster permission set on
  every spoke it has a usable kubeconfig context for, as a critical check.
- Same severity, same skip switch and the same no-kubeconfig outcome as the Collection.
- One permission matrix, one kubeconfig resolution path.
- Every outcome has a fixed reason. No API or exception text in the log or the result.

Non-goals: a new CLI flag or per-cluster opt-out; changing `check_rbac.py` output;
changing post-activation klusterlet behaviour; sanitising Python hub RBAC logging;
changing the permission matrix (unless decision 2b); a state or report schema change;
native Ansible `--check`.

Anti-goals: a second way to pick or open a spoke kubeconfig; a check that passes
because it could not look; failing preflight over a cluster the run has no kubeconfig
context for.

## Constraints

- Parity contract: mirrored implementation, no cross-import, parity tests.
- Preflight routes through its owner (`PreflightValidator`); post-activation keeps
  proving its own targets freshly, so nothing is cached from preflight.
- Spoke clients are built only from the validated merge through `build_snapshot` and
  `build_api_client` (R4-06). The official loader is not used for spokes.
- Commit `051ef43f`: the log carries code-controlled text only.
- Root tests must not import `ansible` at import time.

## Approaches

1. **New preflight validator over shared helpers (recommended).**
   `ManagedClusterRbacValidator` in `modules/preflight/` selects targets and builds
   clients with the same `lib/` functions post-activation uses, and asks one new
   function in `lib/rbac_validator.py` to probe the namespace and run the reviews
   against a supplied `ApiClient`. Outcomes are structured. Costs one new class and a
   small extraction from `post_activation.py`.
2. **Extend `validate_rbac_permissions`.** One call covers hubs and spokes. Fewest new
   names, but that function raises on the first failing hub and reports through a
   logged text report that includes API reasons. It would also pull kubeconfig
   discovery, a thread pool and credential files into `lib/rbac_validator.py`, and hub
   and spoke failures would share one result.
3. **`KubeClient(context=...)` per spoke with the existing
   `validate_managed_cluster_permissions()`**, as `check_rbac.py` does. Least code. It
   uses the official loader, so it accepts credentials post-activation refuses and
   skips the endpoint proof: a second resolution surface, which the issue forbids. It
   also raises raw exception text.

Recommendation: approach 1. It is the only one that reuses the fail-closed path and
gives fixed reasons without rewriting hub RBAC.

## Decisions for the operator

The rest of this document assumes the recommended option of each decision.

1. **#350: fold in or sequence.** The spoke check must run the validated load anyway.
   - *Sequence (recommended).* Here the load runs as the first step of the spoke check
     and reports its own critical result, `Kubeconfig load`. It does not run under
     `--skip-rbac-validation`, in restore-only or after a failed inventory read. #350
     follows as a small change: make the load unconditional and settle its Collection
     question. Seam: the coordinator loads once and passes the result in; the spoke
     validator never loads.
   - *Fold in.* Run the load in every preflight now. Python then has a preflight check
     the Collection lacks, so this change must also add a strict per-file load to
     Collection preflight (a new module operation) or record a new `Python only` row.
     That is no longer small.
2. **The agent-namespace probe needs `get` on the Namespace, which the documented spoke
   Role does not grant.** Read from source, not reproduced on a cluster: `kubernetes.core`
   6.6.0 raises on a 403, and `KubeClient.namespace_exists` does too. An identity that
   holds exactly the policy's Role would stop Collection preflight with a runtime error
   and fail `check_rbac.py --managed-cluster`.
   - *a. Mirror exactly:* 403 is critical in Python too. Least-privilege spoke contexts
     then fail Python preflight; file a follow-up for both form factors.
   - *b. Add `namespaces get` to the matrix,* the policy, both validators and the RBAC
     documents. Fixes the cause; a cross-surface RBAC change, and deployed policies need
     re-applying.
   - *c. Tolerate 403 on the probe in both form factors (recommended):* continue to the
     reviews; 404 stays a failure. About twenty lines of Collection YAML and its test.
     `validate_managed_cluster_permissions()` gets the same tolerance so the diagnostic
     agrees; its report format is unchanged. The builder first pins the current
     Collection behaviour with a fake-API test.
3. **A context exists but cannot be used** (`context_ambiguous`,
   `endpoint_mismatch_unverified`, a credential or TLS refusal). Recommended: critical,
   with the existing reason code. It matches the Collection's critical failure on an
   unusable mapped kubeconfig, and post-activation would refuse the cluster anyway.
   Alternative: report it as not checked and leave it to post-activation.
4. **Restore-only.** Python has no ManagedCluster inventory before the restore, so it
   cannot map contexts to clusters; the Collection still checks its mapped clusters.
   Recommended: the check does not run and records a passing, non-critical result with
   reason `no_inventory`; documented as part of the input-model difference.
   Alternative: use the secondary hub's inventory, which helps only on a resume.

## Behaviour in detail

Order: hub RBAC stays first. The spoke check runs at the end of `validate_all()`, after
`_validate_primary_managed_cluster_inventory()`, and reuses that one strict read. All
of preflight precedes PRIMARY_PREP, the first mutation. `--dry-run` and
`--validate-only` run it unchanged: it issues one Namespace GET and five
SelfSubjectAccessReviews per spoke, which the Collection's validate mode also treats as
non-mutating. It writes credential files to a private `0700` directory and removes
them; a failed removal is critical (`credential_cleanup_failed`). If the inventory
check failed, the spoke check does not run and adds nothing.

Steps. The coordinator runs the validated load (`load_merged_kubeconfig_with_sources`
on `KUBECONFIG`, with the size limit) and records `Kubeconfig load`. It loads even when
the inventory holds no non-local cluster, as post-activation does. On a load failure
the spoke result is not recorded. Otherwise, for each non-local ManagedCluster:
`managed_cluster_url`, `select_spoke_context`, `build_snapshot`, `build_api_client`,
then the Namespace read and the reviews through the new `lib/rbac_validator.py`
function. There is no name-based fallback.

| Aspect | Collection today | Python after this change |
| --- | --- | --- |
| Runs when | no earlier critical failure, `skip_rbac_validation` false; modes `execute`, `dry_run`, `validate` | `--skip-rbac-validation` absent; normal, `--dry-run`, `--validate-only`; only a failed inventory read suppresses it |
| Clusters checked | `acm_switchover_managed_clusters` entries with a `kubeconfig` | non-local ManagedClusters whose API URL selects one context in the validated merge |
| No kubeconfig for a cluster | not selected; appears in no result | `no_context`, or no usable URL (`endpoint_unavailable`, `endpoint_malformed`): not checked, never a failure, named in the message |
| Nothing to check | no result | one passing, non-critical result (my call) |
| Kubeconfig present but unusable | probe task fails; `preflight-runtime-error` | critical with the existing selection or snapshot reason (decision 3) |
| Permissions | operator set, always | the same, from `OPERATOR_MANAGED_CLUSTER_NAMESPACE_PERMISSIONS` |
| Namespace absent (404) | critical, denied `get namespaces` | critical, `agent_namespace_missing` |
| Namespace read forbidden (403) | probe task fails; `preflight-runtime-error` | continue to the reviews, in both form factors (decision 2) |
| Review denied | critical; API reason kept in report details | critical, `permission_denied` plus the denied `verb group/resource`; API reason dropped |
| Review errors or has no status | critical, counted as denied | critical, `review_failed` |
| Unreachable, 401, 5xx | probe task fails; `preflight-runtime-error`; preflight stops there | critical for that cluster: `unreachable` or `http_<status>`; other clusters and checks still run |
| Result | `preflight-rbac-managed-clusters`, critical fail or info pass | `RBAC Permissions (managed clusters)`, critical |
| Effect of a failure | preflight fails before any mutation | the same |
| Concurrency and timeouts | sequential; module defaults | `CLUSTER_VERIFY_MAX_WORKERS` (10) workers; `KLUSTERLET_API_READ_TIMEOUT` (30 s) per request; `KLUSTERLET_WORKER_TIMEOUT` (180 s) for the batch, then `worker_timeout`, critical |

A cluster stops at its first failure other than a denial; denials are all collected.
Workers finish before the credential directory is removed, as in post-activation.

Fixed reasons. Passing: `validated`. Not checked: `no_context`, `endpoint_unavailable`,
`endpoint_malformed`, `no_inventory`. Critical: `agent_namespace_missing`,
`permission_denied`, `review_failed`, `unreachable`, `http_<status>`, `worker_timeout`,
`credential_cleanup_failed`, and the existing codes `context_ambiguous`,
`endpoint_mismatch_unverified`, `client_endpoint_mismatch` and the `REASON_*` set of
`lib/kubeconfig_snapshot.py`.

Reporting. The reporter already logs only `RBAC permissions: passed|failed` for a name
that starts with `RBAC Permissions (`. `Kubeconfig load` needs one new entry in
`PREFLIGHT_PUBLIC_CHECK_CATEGORIES`. The validator logs one line per failed cluster
with the ManagedCluster name, the fixed reason and matrix-derived permission text, and
one line of counts. The stored message uses the same parts, for example
`validated on 4 managed cluster(s). Not checked: c3 (no_context)` or
`not proven on 2 of 5 managed cluster(s): c1 (permission_denied: patch apps/deployments); c2 (unreachable). Not checked: c3 (no_context)`.
A load failure keeps the loader's sanitized text, `kubeconfig_load_failed (<code>): <path>`.

Shared code. The matrix stays in the `RBACValidator` class tables, and the new function
and `check_permission` share one review request builder. The load wrapper and the
snapshot-for-context glue move from `PostActivationVerification` into `lib/`; its
methods `_load_kubeconfig_data` and `_spoke_snapshot` keep their names and delegate.

## Documents

Sibling #432 edits the adjacent parity row, the validation rules and the changelog.
Merge rule for all three: keep both changes, ordered by issue number.

Parity matrix, replace line 99 with:

```markdown
| Managed-cluster (spoke) RBAC validation | implemented | dual-supported | 2 | Both preflights check the operator managed-cluster permission set (`open-cluster-management-agent`: `secrets` get/create/patch, `deployments` get/patch) on each managed cluster they have a kubeconfig for, as a critical check that `--skip-rbac-validation` or `skip_rbac_validation` turns off. A cluster without a kubeconfig is not checked. Which clusters have one follows the recorded input-model difference: the Collection takes `acm_switchover_managed_clusters` entries with a `kubeconfig`; Python takes the non-local ManagedClusters whose API URL selects a context in the validated `KUBECONFIG` merge, and does not run the check in restore-only (#433) |
```

Add to the parity-test table of the same file:

```markdown
| `tests/ansible_engine/test_managed_cluster_rbac_preflight_parity.py` | Python and Collection spoke RBAC preflight reach the same verdict and severity over the same fake managed clusters (#433) |
```

Changelog, last bullet of `[Unreleased]` → `### Added`:

```markdown
- **Python preflight checks managed-cluster (spoke) RBAC, as the Collection does.** For every
  non-local ManagedCluster whose API URL selects a context in the validated `KUBECONFIG` merge,
  preflight proves the operator permissions in `open-cluster-management-agent` (`secrets`
  get/create/patch, `deployments` get/patch) and reports `RBAC Permissions (managed clusters)` as a
  critical check, including under `--dry-run` and `--validate-only`. A cluster with no matching
  context is not checked; `--skip-rbac-validation` skips the check; restore-only does not run it.
  A `KUBECONFIG` that fails the fail-closed load now fails this check at preflight
  (`Kubeconfig load`) instead of first failing in post-activation. Refs
  [#433](https://github.com/tomazb/rh-acm-switchover/issues/433).
```

With decision 2c, also under `### Fixed`:

```markdown
- Managed-cluster RBAC preflight no longer fails when the identity may not read the
  `open-cluster-management-agent` Namespace object, a permission the documented managed-cluster
  Role does not grant (Python + Collection). A forbidden read now continues to the permission
  reviews; a missing namespace still fails. Refs
  [#433](https://github.com/tomazb/rh-acm-switchover/issues/433).
```

`docs/reference/validation-rules.md`: a new section after section 8, with its contents
line, titled `Managed-Cluster (Spoke) RBAC Preflight`. It takes number 9 unless #432
adds a section too; then #432 is 9 and this is 10. Content: the table rows and the
reason list above.

`docs/operations/usage.md`: a paragraph `**Preflight managed-cluster RBAC:**` directly
before `**Post-activation klusterlet remediation:**`, stating which clusters are
checked, the reasons, and the skip flag. `docs/deployment/rbac-requirements.md`
(Managed-Cluster (Spoke) RBAC): "The collection preflight validates" becomes both form
factors. `README.md` flag table: `--skip-rbac-validation` covers hub and managed-cluster
checks. `coexistence.md`: one row under the input-model table for restore-only.
`behavior-map.md`: one row mapping the new validator to
`roles/preflight/tasks/validate_managed_cluster_rbac.yml`. `architecture.md` and
`testing.md`: add the new file where the preflight validators are listed.

## Testing and verification

Python, `tests/test_preflight_managed_cluster_rbac.py` (new): all permissions present;
one denied; namespace 404; namespace 403; cluster with no context; no usable URL;
unreachable; `http_500`; worker timeout; unusable context; load failure; restore-only;
`--skip-rbac-validation`; no API text in any message or log record; credential
directory removed on success and failure. `tests/test_preflight_coordinator.py`: order,
one strict read, validate-only and dry-run. `tests/test_rbac_validator.py`: the new
function against the exact matrix. `tests/test_check_rbac.py` and the files that cover
the moved glue (`tests/test_post_activation.py` and its `_endpoint_identity`,
`_kubeconfig_integrity` and `_snapshot` siblings) pass unchanged.

Collection, `tests/integration/test_preflight_role.py`: runtime cases on loopback fake
APIs for all present, one denied, namespace 404, namespace 403, a cluster without a
kubeconfig, unreachable, and validate mode. These pin what Python mirrors.

Parity: the new engine test above (lane `ansible-engine-parity`). Permission-matrix
parity is `tests/test_rbac_collection_parity.py`
(`test_collection_managed_cluster_rbac_expansion_matches_python`) and
`tests/properties/test_rbac_properties.py`; add a test that the ACM policy's two agent
Roles equal the matrix.

Focused commands (no `-n auto` on this host):

```bash
uv run --quiet --no-project --with-requirements requirements.txt \
  --with-requirements requirements-dev.txt python -m pytest \
  tests/test_preflight_managed_cluster_rbac.py -q -n 0 -p no:cacheprovider

PYTHONPATH=. uv run --quiet --no-project --with-requirements requirements.txt \
  --with-requirements requirements-dev.txt --with ansible-core --with jsonschema \
  python -m pytest ansible_collections/tomazb/acm_switchover/tests/integration/test_preflight_role.py \
  -q -n 0 -p no:cacheprovider -k managed_cluster
```

Gates before the PR, from `docs/development/testing.md`: root lane, formatting,
import-order, type and security gates; Collection unit, integration and scenario lanes,
syntax check and build; `ansible-engine-parity`; documentation guardrails; the
base-relative protected-file diff. Exact-head CI covers the whole lanes.

Mutation testing is on demand. `setup.cfg` targets `lib/validation.py`;
`lib/rbac_validator.py` and `modules/post_activation.py` have revision-bound historical
baselines only, and the preflight modules have none. No baseline gates this change.

## Left to the builder

- Names and signatures of the new `lib/` functions, and the home of the moved glue
  (`lib/kubeconfig_merge.py` or `lib/kubeconfig_snapshot.py`).
- The exception-to-reason mapping, provided each row of the table holds.
- The fake spoke API fixture, and whether the parity test drives the role or the task
  file.
- Exact wording of messages and document paragraphs, within the reasons fixed here.
- The Builder Simplification Gate note and a review of the RBAC surfaces listed in
  `AGENTS.md`, since preflight issues new API calls on spokes.
