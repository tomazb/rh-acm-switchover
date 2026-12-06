# Container image documentation for 2.0

Approved by the operator on 2026-12-06.
Governing issue [#545](https://github.com/tomazb/rh-acm-switchover/issues/545).

## Scope

Branch `docs/545-container-image-docs`. Base, head and merge base were
`5d47f42fbca2b61c1eb063fec9873777012d405b` (`origin/ansible`; `release-2.0` is
at the same commit). The checkout was clean and the protected-file diff empty.

The slice covers the statement of where the image lives, every image reference
in the operator documents, and one guardrail test. The workflow, the
Containerfile and all protected files stay as they are.

## Intent and why

A first-time 2.0 user gets three answers today: `container.md` says no image is
published, while `install.md` and `quickref.md` say to pull `latest` from Quay.
After this change the documents give one answer, it matches what the release
workflow produces, and a test fails when the two drift apart.

## Current state

From `.github/workflows/container-build.yml` at the base commit:

| Topic | What the workflow does |
| --- | --- |
| Trigger | A pushed `v*.*.*` tag, a push to `main`, or a manual dispatch. `v2.0.0` is tagged on `release-2.0`, so only the tag push builds the release. |
| Registries | Always `ghcr.io/tomazb/acm-switchover` (`:19`). `quay.io/tomazborstnar/acm-switchover` only when `QUAY_USERNAME` and `QUAY_PASSWORD` are both set (`:67`); otherwise a warning and GHCR alone. |
| Tags for `v2.0.0` | `2.0.0`, `2.0`, `2`, `sha-<7 hex>` and `latest`. The workflow's own `latest` rule is off for tags, but `docker/metadata-action` adds `latest` to a non-prerelease semver tag unless `flavor: latest=false` is set, and it is not (checked in the action's v5 README). A push to `main` also moves `latest`. |
| Platforms | `linux/amd64`, `linux/arm64`. |
| Signature | cosign without a stored key, through GitHub OIDC, on every tag by digest (`:186-197`). A verifier must name the identity `https://github.com/tomazb/rh-acm-switchover/.github/workflows/container-build.yml@refs/tags/v2.0.0` and the issuer `https://token.actions.githubusercontent.com`. cosign 2.0 and later refuse `cosign verify <image>` without them. |
| SBOM | BuildKit SBOM and provenance attestations in the image index (`:179-180`). A separate `sbom.spdx.json` is attached to the GitHub Release (`:214-228`, `:400-401`). Nothing is attached with cosign. |

From `gh` on 2026-12-06:

- No Actions secret is set. As configured, `v2.0.0` publishes to GHCR only,
  while #419 lists "the quay.io container image".
- The workflow has run five times and failed five times. It has never published
  a version tag or created a Release. Three `main` runs failed after the push
  step, so GHCR probably holds a `latest` built from 1.6.x in May 2026.
- The `gh` token lacks `read:packages`, so existing tags and the visibility of
  either registry are unknown.

Corrections to the issue:

1. The workflow also publishes on pushes to `main` and on manual dispatch, and
   release tags produce `latest` too.
2. The Quay path is off today, because the secrets are not set.
3. The inventory is larger. `container.md` has 21 run and manifest examples
   with the bare name `acm-switchover:latest`, `install.md:399` has one more,
   and `quickref.md` has 11 Quay references. A cluster cannot pull a bare name.
4. `cosign download sbom` (`container.md:389`) finds nothing.
5. Two more documents are wrong: `deploy/helm/acm-switchover-rbac/README.md:194`
   (Quay `latest`) and `docs/development/ci.md`, the named authority for
   container publishing, which lists a `:v1.0.0` tag the workflow never
   produces (`:109`) and says version tags do not move `latest` (`:116`).

## Goals, non-goals, anti-goals

Goals:

1. One statement of registries, tags and signature check, identical in
   `container.md`, `install.md` and `quickref.md`.
2. Every image reference in the operator documents resolves once `v2.0.0` is
   tagged.
3. A verification command that names the signer, so it can succeed.
4. A test that ties the documents to the workflow.

Non-goals: the workflow, the Containerfile and the image labels; the execution
environment image (#561); the state of `main` (#546); old tags in the
registries.

Anti-goals:

- Wording tied to a date ("not yet", "now"). It is false on one of the two days.
- Reporting the verification command as tested before it has run.
- Recommending `latest` for a tool that changes production hubs.
- A version literal that someone must bump at every release.

## Constraints

- The documents merge to `ansible` before `v2.0.0` exists. After the freeze in
  #419, the merge also needs a cherry-pick PR to `release-2.0`.
- Agents do not contact the registries.
- The statement cannot hold relative links: the documents live in two
  directories.
- `X.Y` and `X` point at the most recently published matching release. A
  `2.0.3` published after `2.1.0` moves `2` back, so the wording says "most
  recently published", not "newest".
- `test_container_docs_state_dirs_and_cli_examples_are_valid` must keep
  passing: at least 12 parseable CLI examples and 6 `--entrypoint` examples (16
  and 8 today), each image token containing `acm-switchover`.
  `tests/test_ci_guardrails.py` needs `container.md` to keep citing
  `kubernetes>=29.0.0`.
- No protected file and no `AGENTS.md` edit is needed. The runbook has no image
  reference. Three troubleshooting skills name only the upstream
  `quay.io/stolostron/must-gather` image (`pending-import.skill.md:224`,
  `restore-stuck.skill.md:275-276`, `grafana-no-data.skill.md:248`).

## Approaches

1. **Reword only.** Fix `container.md:5`, the placeholder tags, the cosign
   lines and the version history. Smallest diff, but 22 bare-name examples and
   `latest` remain, so the second acceptance point fails and nothing stops the
   next drift.
2. **One statement in three documents, qualified examples, one test.** The
   statement sits under the same heading in each document. A test requires the
   three copies to be equal and allows only the image names and tag forms read
   from the workflow. About 45 mechanical line edits and one test.
3. **One owner, two pointers.** Only `container.md` names registry, tags and
   verification; the others link to it and use a `$IMAGE` variable. Least
   duplication. Rejected: the acceptance asks for the statement in all three, a
   cheat sheet that cannot be pasted loses its purpose, and a variable breaks
   the existing parser-backed test.

Recommendation: approach 2. It meets the acceptance as written, and its test is
the workflow-derived allowlist that `AGENTS.md` asks of static guards.

## Decisions for the operator

**Decisions taken, 2026-12-06.**

- D1: (a). Quay in the examples, both registries named. The operator's words
  were "Both registries".
- D2: (a). The moving major tag `2`, with the sentence that tells operators to
  pin `X.Y.Z` or the digest.
- D3, D4 and D5: as recommended.
- The question: no images exist in either registry, so the sentence "Image
  publishing starts with release 2.0.0" stays.
- The calls listed under "Changes in detail" stand.

The options as they were put to the operator follow.

**D1. Registry in the examples.**
(a) Quay in the examples, both registries named. Follows #419 and the existing
documents. Needs the Quay repository public and both secrets set before the
tag; without them the build falls back to GHCR with only a warning.
(b) GHCR only. True as configured today. #419's wording changes, and fewer
enterprise allow-lists include `ghcr.io`.
Recommendation: (a), because #419 records it as the release definition.

**D2. Tag in the examples.**
(a) The moving major tag `2`. True for all of 2.x with no release work. The
statement tells operators to pin `X.Y.Z` or the digest for a real switchover.
(b) The exact tag `2.0.0`. Reproducible, but stale from 2.0.1. Keeping it
current makes the documents a ninth version surface, with a new row in the
`AGENTS.md` table and in the metadata guardrail.
(c) `latest`, as today. `main` pushes move it and `main` is still 1.6.x (#546).
Recommendation: (a).

**D3. Version history and placeholder tags.** Recommendation: delete the
history section and link to `CHANGELOG.md` and the Releases page instead; the
"Using Specific Version" examples use `2.0.0` and `2.0`.

**D4. The Helm chart README and `ci.md`.** Fix them here or file follow-ups.
Recommendation: here. The test cannot hold the line otherwise.

**D5. When #545 closes.** The third acceptance point needs a published image.
Recommendation: the PR says `Refs #545` and merges before the tag; #545 closes
when the check below is recorded on it. Proposed additions to "Publishing" in
#419, run by the owner or with the owner's go-ahead:

- Before the tag: Quay repository public, both secrets set (D1a).
- After the tag: the `v2.0.0` run is green including `publish-release`. Logged
  out of both registries, pull `2.0.0`, `2.0` and `2` from each; if GHCR
  refuses, make the package public. Run the documented `cosign verify` against
  each and paste the output on #545. Replace the `cosign verify` lines in the
  generated Release body, which lack the identity and fail. Close #545.

Optional, under #419: dispatch the workflow by hand on `release-2.0` before the
tag. It publishes only a `sha-` tag, moves no `latest`, creates no Release, and
would be the workflow's first complete run. It does not replace the post-tag
check: that image is signed for the branch, and the documented command rightly
rejects it.

**Question.** Does either registry already hold images, pushed by hand or by
the `main` runs? If version tags older than 2.0.0 exist, the sentence "Image
publishing starts with release 2.0.0" is dropped.

Outside this change and needing a follow-up issue: the release notes the
workflow generates print `cosign verify` without the identity
(`container-build.yml:371`, `:376`). Also noticed: the image labels say
`vendor=Red Hat`, `container.md:508` links to a URL that does not exist, and
`ci.md:222-235` describes workflow variables that do not exist.

## Changes in detail

Written for D1(a) and D2(a).

**The statement** goes under a heading named `Published image`, at the level
that fits each document. The text from that heading to the next heading is
identical in the three documents:

````markdown
Every release from 2.0.0 on publishes a signed container image for `linux/amd64` and
`linux/arm64`. Two registries carry it under the same tags:

- `quay.io/tomazborstnar/acm-switchover`
- `ghcr.io/tomazb/acm-switchover`

| Tag | Example | Points at |
| --- | --- | --- |
| `X.Y.Z` | `2.0.0` | One release. Pin this tag, or the image digest, for a switchover you must be able to repeat or audit. |
| `X.Y` | `2.0` | The most recently published `2.0.z` release. |
| `X` | `2` | The most recently published `2.y.z` release. The examples in this documentation use it. |

The registries also hold `latest` and `sha-<commit>` tags. They track individual builds,
including builds of the `main` branch, not releases. Do not run a switchover from them.
Image publishing starts with release 2.0.0. To run an earlier release, build the image
from source.

```bash
podman pull quay.io/tomazborstnar/acm-switchover:2
```

Verify the signature with cosign 2.0 or later. The release workflow of this repository
signs the image through GitHub's identity service, without a stored key. The command
names that workflow and accepts only an image built from a release tag:

```bash
cosign verify \
  --certificate-identity-regexp '^https://github\.com/tomazb/rh-acm-switchover/\.github/workflows/container-build\.yml@refs/tags/v[0-9]+\.[0-9]+\.[0-9]+$' \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com \
  quay.io/tomazborstnar/acm-switchover:2
```

Each [GitHub Release](https://github.com/tomazb/rh-acm-switchover/releases) carries the
image's SBOM as `sbom.spdx.json`.
````

Every sentence describes releases by version, so it reads the same before and
after the tag.

Under D1(b), the first paragraph ends "It is published to
`ghcr.io/tomazb/acm-switchover`.", the list goes, and the commands use that
name. Under D2(b), the sentence "The examples in this documentation use it."
moves to the `X.Y.Z` row and the commands use `2.0.0`.

**Files.** "Canonical" is `quay.io/tomazborstnar/acm-switchover:2`.

| File | Lines | Change |
| --- | --- | --- |
| `docs/getting-started/container.md` | `3-5` | "Overview" becomes "Published image" with the statement. |
| | `7-17` | "Building the Image" removed; "Building Custom Image" (`445-478`) already has the steps. |
| | `47 52 96 110 124 137 152 166 182 208 224 254 266 285 329 359 379 403 416 431 442` | `acm-switchover:latest` becomes canonical. |
| | `238`, `244` | Canonical name with `2.0.0`, and with `2.0`. |
| | `382-390` | Both commands removed; one line points to "Published image". |
| | `455 458 467 477` | Local builds are named `localhost/acm-switchover:<tag>`, with one sentence on using that name in the examples. |
| | `490` | "Pin an exact release tag (`X.Y.Z`) or the image digest in production." |
| | `510-517` | "Version History" deleted; links to `CHANGELOG.md` and Releases join "Related Documentation". |
| `docs/getting-started/install.md` | `373-381` | "Published image" with the statement, before "Quick Container Run"; `380` becomes canonical. |
| | `399` | Job `image:` becomes canonical. |
| `docs/operations/quickref.md` | `375-379` | "Pull Image" becomes "Published image" with the statement. |
| | `386 394 408 422 437 476 491 500 510 519` | Canonical. |
| `deploy/helm/acm-switchover-rbac/README.md` | `194` | Canonical (D4). |
| `docs/development/ci.md` | `102-118` | Example tag `v2.0.0`; the list is `2.0.0`, `2.0`, `2`, `sha-<7 hex>`, `latest`, with no `v` prefix; release tags move `latest` too (D4). |
| `CHANGELOG.md` | `[Unreleased]`, `### Fixed` | One entry. |
| `tests/test_documentation_guardrails.py` | end of file | One new test. |

Not changed: `README.md` and `docs/README.md` (no image reference),
`CHANGELOG.md:2528` (a released section), the workflow, the Containerfile.

My calls, for you to check: local builds take the `localhost/` prefix so the
test can tell them from published images; manifests use the same tag as the
shell examples; the early build section in `container.md` goes because the
later one repeats it.

## Testing and verification

One new test beside `test_container_docs_state_dirs_and_cli_examples_are_valid`
asserts:

1. The allowlist comes from the workflow: the Quay name from `env`; the GHCR
   name from `env` plus the owner `tomazb` as a test constant; the three
   `type=semver` patterns still in the `meta` step.
2. The "Published image" section exists in the three documents with equal
   bodies. It contains each registry name the decision names, and its
   `cosign verify` carries an identity flag, the issuer and the path
   `.github/workflows/container-build.yml`.
3. Every `…acm-switchover:<tag>` reference in `container.md`, `install.md`,
   `quickref.md` and the Helm chart README is an allowlisted name with a tag of
   the form `X`, `X.Y` or `X.Y.Z` and a major of 2 or more, or it is
   `localhost/acm-switchover:<tag>`. A bare name fails. `ci.md` follows the
   same rule and may also use `latest` and `sha-` tags.
4. No `cosign verify` line lacks an identity flag, and `cosign download sbom`
   is absent.

The matcher must not flag `system:serviceaccount:acm-switchover:...` (Helm
README `:223`) or `/var/lib/acm-switchover:Z` (`container.md:441`).

Evidence the builder records: the test fails on the unchanged documents, naming
the bare references, `:v1.0.0` and the missing section. It passes after the
edits. Each of four applied mutations fails for its own reason: a `:latest`
reference, a `:v2.0.0` reference, one changed word in one copy of the
statement, a removed identity flag.

Gates, per the documentation row of the verification matrix:
`tests/test_documentation_guardrails.py`, `tests/test_ci_guardrails.py` and
`tests/test_container_supply_chain.py`, without `-n auto`; the black and isort
checks from `docs/development/testing.md` on the changed test file; the added
links; an empty base-relative protected-file diff; review evidence before the
PR is created. The PR targets `ansible`.

The `cosign verify` command cannot run before the tag: no image exists and the
host has no cosign. The PR says so, and D5 owns the check.

## Left to the builder

- The test's name, helpers and regular expressions.
- The sentences outside the statement: pointer lines, the local-build sentence,
  the changelog entry.
- The order of sections in `container.md` once the early build section goes.
