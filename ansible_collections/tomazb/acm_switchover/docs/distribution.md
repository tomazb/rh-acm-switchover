# Distribution and Packaging Strategy

Supported `ansible-core`, `kubernetes.core`, Python, and AAP versions are
governed by [`compatibility.md`](compatibility.md), which is the authority for
every support claim below.

## Targets

- Ansible Galaxy-compatible packaging
- Automation Hub-compatible packaging
- execution environment for AAP (build input only — see below)

## Collection Primary Distribution

The collection is the canonical operator artifact. Distribution hierarchy:

| Artifact | Role |
| --- | --- |
| Galaxy / Automation Hub package | Canonical operator-facing distribution unit |
| Execution environment (ansible-builder) | Intended AAP runtime, built from `execution-environment.yml`. **Build input only: not repository-tested, not published, and carrying no certification claim.** No CI lane builds it. |
| Helm chart (`deploy/helm/acm-switchover-rbac/`) | Implementation asset consumed by the `rbac_bootstrap` role — not a parallel operator UX |
| Raw RBAC YAML (`deploy/rbac/`) | Implementation asset consumed by the `rbac_bootstrap` role — not a parallel operator UX |

The Helm chart and raw RBAC manifests are **not** standalone distribution targets. Operators using the
collection deploy RBAC through `playbooks/rbac_bootstrap.yml`, which internally applies the manifests
from `deploy/rbac/`.

The bundled baseline operator RBAC includes `delete` on
`observability.open-cluster-management.io/multiclusterobservabilities` because
normal finalization deletes old-hub MCO when observability is present. The
optional decommission assets are still required for `ClusterDeployment` list
safety validation, `ManagedCluster`/`MultiClusterHub` teardown permissions, and
`get`, `delete` on `multiclusterobservabilities` -- `get` is the strict named read
the standalone teardown performs before deletion and again for the final absence
proof, listed here so the extension is self-consistent with the calls that teardown
makes.

## Archive contents

The archive that `ansible-galaxy collection build` produces holds exactly the
collection files that git tracks outside `tests/`, without `galaxy.yml`, plus
the `MANIFEST.json` and `FILES.json` that the build generates: the roles,
plugins, playbooks, examples, these documents, `meta/runtime.yml`, the README,
the MIT license text (`LICENSE`, an identical copy of the file at the repository
root), and the dependency files (`requirements.yml`, `requirements.txt`,
`bindep.txt`, `execution-environment.yml`).

`build_ignore` in `galaxy.yml` keeps these out:

- `tests/`. The tests run from a repository checkout only; they are in the
  repository at the release tag.
- `.state/`, `artifacts/` and `kubeconfigs/`, the default output directories of
  the collection's own playbooks when they are run from the collection
  directory. `kubeconfigs/` holds generated service-account credentials.

`ansible-galaxy` does not read `.gitignore`, so any other untracked file in the
collection directory is packed too. Build a release archive from a clean
checkout of the release commit, and check that same file before it is
published. Run the check from the root of that checkout, with the archive in
the same directory; the pattern must match exactly one file:

```bash
python scripts/release/check_collection_archive.py tomazb-acm_switchover-*.tar.gz
```

The check stops with exit status 2 when the file is not a gzip stream with a
valid trailer that starts with a tar. It fails with exit status 1, one line per
problem, on anything after the last member but zero bytes, and fewer zero bytes
than the two end blocks of a tar; on any member under `tests/`, any file git
does not track, any tracked file that is missing, any link or other member that
is not a regular file or directory, any directory that holds no shipped file,
and any duplicate or non-canonical member name. Member names in its output are
escaped. It compares with the checkout that holds the script, so run it from
the checkout the archive was built from. git refuses a checkout that belongs to
another user (`safe.directory`), and the check then stops with exit status 2
rather than compare with nothing. Both collection CI lanes run it on the archive
they build, then install that archive and syntax-check every playbook from the
installed copy.

## AAP Contract

- same playbooks as local CLI usage
- same variable model as local CLI usage
- survey and `extra_vars` values treated as untrusted input
- hub connections come only from the kubeconfig files named in `acm_switchover_hubs`: do not
  attach an **OpenShift or Kubernetes API Bearer Token** credential, whose `K8S_AUTH_*`
  variables the collection refuses before any Kubernetes request, and put no credentials in
  `environment` keywords, whose values Ansible prints at `-vvv` and, for an invalid keyword,
  can print at normal verbosity (see
  [Kubernetes connection environment](variable-reference.md#kubernetes-connection-environment-k8s_auth_))

No AAP combination is repository-tested, and no formal certification claim is
made. See [Ansible Automation Platform](compatibility.md#ansible-automation-platform)
for which AAP versions are upstream-compatible and on what basis.

## Lock Model

Current boundaries define the rule only:

- local file-backed checkpoints require advisory locking
- shared or controller-backed checkpoints require a Lease-style or equivalent coordination mechanism
- lock failures must be explicit and operator-visible
