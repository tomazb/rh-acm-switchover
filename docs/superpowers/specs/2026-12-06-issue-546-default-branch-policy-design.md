# Default branch policy for the 2.0 release

Approved by the operator on 2026-12-06.
Governing issue [#546](https://github.com/tomazb/rh-acm-switchover/issues/546).

Decisions taken: all six as recommended in "Decisions for the operator".
`main` follows releases by fast-forward (1), `main` moves before the tag
(2), the release coordinator pushes it after the owner confirms that push
(3), the owner creates a ruleset on `main` (4), the two branch-named
commands become tag-based and the seven plain clones stay (5), and the
commands use the placeholder `VERSION=X.Y.Z` (6). The approval covers the
exact `AGENTS.md` wording below, and the builder's calls listed at the end
stand.

One change at approval, to stay clear of #545, which was approved first:
`docs/development/ci.md:102-118`, including the correction of `:116`, is
changed by #545 and not here.

Amended on 2026-12-06, after review round 1, with the owner's approval
("i agree, make both changes"). Two reviewers read the "Explicit Release
Work" bullets as tag first, while decision 2 is that `main` moves before
the tag. Two changes to the `AGENTS.md` wording, and the blocks below
carry them:

- "Repository Identity and Primary Branch": the release commit is the
  commit "that the release's `vX.Y.Z` tag will point at", not "points
  at", because the tag does not exist yet when `main` moves.
- "Explicit Release Work": the bullet "Run the release gates after all
  release metadata is synchronized, then create and push a matching
  `vX.Y.Z` tag for the exact release commit." and the fast-forward bullet
  become three bullets, in this order: "Run the release gates after all
  release metadata is synchronized.", "Fast-forward `main` to the exact
  release commit as part of publishing, under the `main` rule in
  [Repository Identity and Primary Branch]", and "Then create and push a
  matching `vX.Y.Z` tag for that same commit."

## Scope

`main` is the default branch and still holds 1.6.3. This design decides what
`main` is from 2.0 on. It lists what a pull request changes before the
release, and the publishing-time steps that the owner confirms when they
happen.

Facts were re-checked on 2026-12-06 at `origin/ansible`
`5d47f42fbca2b61c1eb063fec9873777012d405b`, which is also
`origin/release-2.0` (the freeze has not happened). The clean worktree on
`docs/546-default-branch-policy` started at head, base and merge base
`5d47f42f`. The protected-file diff is empty. No option needs a protected
file changed: the runbook and `.claude/skills/**`, including the `/release`
skill, name no branch of this repository.

Confirmed from the issue: `origin/main` is `aca2d296` (2026-05-06), a strict
ancestor of `ansible` and 1,826 commits behind it. Its README says 1.6.3.

Corrections and additions to the issue:

- `git pull origin main` is at `docs/getting-started/install.md:483`, not
  `:482`.
- A push to `main` is itself a publish. `container-build.yml` runs on pushes
  to `main` and on `v*.*.*` tags. The `main` run pushes the `latest` and
  `sha-` image tags, and only that run executes the `test-container` smoke
  job (`:242`).
- A `v2.0.0` tag push also moves `latest`: `docker/metadata-action` adds it
  for `type=semver` tags by default. `docs/development/ci.md:116` says it
  does not.
- All five recorded `container-build.yml` runs failed, including both
  `v1.6.3` tag pushes. The 2.0 runs are the first since the #451 fix.
- Scheduled workflows run on the default branch. The weekly `ci-cd.yml` run
  failed on `main` on each of the last three Mondays (the latest on mypy),
  and the daily security scan scans the 1.6.3 code.
- Closing keywords act only on the default branch. Commit messages in
  `main..ansible` name eight issues with a closing keyword. All eight are
  closed, so the fast-forward closes nothing today.
- No branch has protection or a ruleset. All six open pull requests target
  `ansible`.
- `ci-cd.yml:5,7` names a `develop` branch that does not exist.
- `docs/development/ci.md:91-96` tells the reader to push an empty commit to
  `main` to test publishing, and `:78-87` says that pushing a test branch
  runs the workflow. Only `main`, a version tag and a manual dispatch do.
- `docs/deployment/rbac-deployment.md:668` links `/tree/main/docs`, and five
  documents hold seven plain `git clone` commands. Both are right only when
  `main` is a release.

## Intent and why

This tool changes production hubs. A visitor, and an operator who runs
`git clone`, should get the latest release: not unreleased code, and not
the 1.6.3 tree from May. Development continues on `ansible` without
disturbing the 2.0 freeze. Nothing chosen now should rule out a different
branch layout after 2.0.

## Goals, non-goals, anti-goals

Goals:

- On the day 2.0 is tagged, the front page, a plain clone, the `latest`
  image and the scheduled CI all correspond to the 2.0.0 release commit.
- No operator document names a branch in an install or upgrade command.
- `AGENTS.md` states what `main` is, who moves it and how. CI triggers name
  only branches that the policy names.
- The same steps work at every later release.

Non-goals: changing what `container-build.yml` publishes (#545 owns the
container documents); the tag, the GitHub Release, Galaxy and the `v1.7.x`
backfill (#419); a release-branch procedure for 2.1; renaming `ansible`;
required status checks or review rules.

Anti-goals:

- `main` pointing at unreleased code, or being force-pushed.
- A version literal in the documents that must be bumped at each release.
- A new base for the six open pull requests or for other agents' worktrees
  during the release.

## Constraints

- `AGENTS.md` is policy. Approving this design approves the wording below,
  and the pull request applies exactly that. A later change to it goes back
  to the owner.
- Each tag push and each publish is confirmed with the owner at the time
  (#419). Moving `main` is a publish. The pull request pushes nothing to
  `main`, `ansible` or `release-2.0` and changes no setting.
- GitHub cannot fast-forward through a pull request: every merge method
  creates a new commit. The fast-forward is a direct ref update.
- The repository allows merge, squash and rebase merges. Option 1 depends on
  the release branch being merged back into `ansible` by a merge commit.
- Guardrails already pin this area: `tests/test_ci_guardrails.py:960-965`
  (`container-build.yml` publishes from `main` and `v*.*.*` only) and
  `:968-973` (three `release-2.0` sentences in `AGENTS.md`);
  `tests/test_documentation_guardrails.py:192-199`, `:697-699` and `:739`
  (`ansible` as the development branch, release wording, the start gate).
- #545 and #427 also edit `install.md`, and #427 and #428 edit `ci-cd.yml`.
  The hunks differ; rebase on whichever lands first.

## Approaches

1. **`main` follows releases.** `main` is fast-forwarded to each release
   commit. `ansible` stays the development branch.
2. **Change the default branch**, to `ansible` (2a) or `release-2.0` (2b),
   and freeze or delete `main`.
3. **`main` becomes the development branch again**: fast-forward it to
   `ansible`, retarget the open pull requests, retire `ansible`.

| | 1. `main` follows releases | 2. Change the default | 3. `main` is development |
| --- | --- | --- | --- |
| Front page and plain `git clone` | The latest release | 2a: unreleased code. 2b: the release line, with untagged fixes between patch releases | Unreleased code |
| Open PRs and worktrees | Untouched | Untouched. New PRs default to the new branch, which under 2b is the wrong base | Six PRs retargeted. Every worktree, prompt and start gate that names `origin/ansible` changes |
| CI and settings | Drop `develop`. Optional ruleset | One settings change (2b: one per minor). 2a: the `main` image trigger and the smoke job tied to `refs/heads/main` go dead and must be re-pointed | Triggers, three guardrail tests and 14 current files that name `ansible` as a branch |
| Recurring work | One fast-forward per release | 2a: none. 2b: a default switch per minor | None |
| Effort now | Small | 2a: medium. 2b: small | Large, during the freeze |
| Cannot be undone | The push, short of a force-push, and the `latest` image it publishes | A deleted `main` breaks existing clones and links. A frozen `main` serves 1.6.3 forever | A deleted `ansible`, and the churn |

2a and 3 have real gains: closing keywords in pull requests start to work,
scheduled CI follows development, and `--base ansible` is no longer needed.

**Recommendation: option 1.** It is the only option in which a plain clone
is a release, which is the point of the issue. It changes nothing for open
pull requests, worktrees or the freeze, and it needs no settings change. It
keeps `main` an ancestor of `ansible`, so 2a or 3 stay possible after 2.0.

What option 1 costs: one manual publishing step per release. Closing
keywords in pull requests into `ansible` stay inert, and those in commit
messages fire at the next release. Scheduled CI checks the release;
development is covered by the push and pull request runs on `ansible`. An
existing 1.6.x clone that runs `git pull` gets the 2.0 breaking changes
without warning, so the release notes must say so.

Rejected variant: update `main` with a `release-2.0` to `main` pull
request. The merge commit would exist on `main` only, so `main` would no
longer be the tagged commit and could never fast-forward again.

## Decisions for the operator

Decided on 2026-12-06: each one as recommended.

1. **Which option.** Recommended: 1.
2. **Order of the `main` fast-forward and the `v2.0.0` tag push.**
   Recommended: `main` first. Its `container-build.yml` run rehearses the
   whole image build on the release commit, with the only smoke test,
   before the tag exists. A failure is fixed forward and `main` moves
   again. The tag run then leaves `2.0.0`, `2.0`, `2`, `latest` and `sha-`
   on one digest. Cost: for one workflow run the front page says 2.0.0
   while the newest GitHub Release is 1.6.3. Tag first keeps `main` on a
   tagged commit at every moment, but then the first green container run
   is the tag run, the smoke test runs after the release is public, and
   the second build may give `latest` a different digest from `2.0.0`.
3. **Who pushes `main`.** Recommended: the release coordinator, after the
   owner confirms that push at the time, as #419 does for tags.
   Alternative: the owner only.
4. **A ruleset on `main` that blocks force-pushes and deletion.**
   Recommended: yes. It does not block a fast-forward, and it is the only
   technical guard available, because agents push with the owner's
   credentials. Adding `ansible` and `release-*` is two more patterns in
   the same command. Without it the policy text is the only guard.
5. **How strictly to read "no install or upgrade from a branch head".**
   Recommended: replace the two commands that name a branch (`main.zip`,
   `git pull origin main`) with tag-based ones, say once in `install.md`
   that `main` is the latest release and show how to pin a tag, and keep
   the seven plain clones. Stricter: every clone becomes
   `git clone --branch "v${VERSION}"`, in five documents.
6. **The version in those commands.** Recommended: a placeholder,
   `VERSION=X.Y.Z`, with a link to the Releases page. A copied placeholder
   fails clearly and nothing needs bumping. Alternative: the literal
   current version, which becomes a ninth enforced version surface.

## Changes in detail

This section assumes the recommendations. A different answer to decision 1
means a new design. Decisions 2 to 6 change only the lines that carry their
number.

### The pull request before the release

Base `ansible`, continuing on `docs/546-default-branch-policy`, which
already holds this document.

**`AGENTS.md`, "Repository Identity and Primary Branch".** Replace lines
25-29 with the text below. The `release-2.0` paragraph after it is
unchanged. The second bullet under `main` is decision 3.

```markdown
**`ansible` is the primary development branch.** Until further notice:

- Base every new branch and worktree on the latest `origin/ansible`.
- Open every PR with `--base ansible`; do not target `main`.

**`main` is the default branch and always points at the latest release.** It is what the
repository front page shows and what a plain `git clone` checks out.

- `main` moves only by fast-forward to a release commit: the commit on the release branch
  that the release's `vX.Y.Z` tag will point at. The move is a publishing step of that
  release.
- The release coordinator pushes it, after the owner confirms that push at the time. Nobody
  else pushes to `main`, and no PR targets it.
- `main` follows the newest release line only. A patch release on an older line does not
  move it.
- `main` is never force-pushed, rebased or deleted. A release commit that `main` cannot
  reach by fast-forward is a stop condition: return to the operator.
- A release branch is merged back into `ansible` with a merge commit, never a squash or a
  rebase, so that `main` stays an ancestor of `ansible`.
```

**`AGENTS.md`, "Explicit Release Work".** Replace lines 889-892 with:

```markdown
- Run the release gates after all release metadata is synchronized.
- Fast-forward `main` to the exact release commit as part of publishing, under the `main`
  rule in [Repository Identity and Primary Branch](#repository-identity-and-primary-branch).
- Then create and push a matching `vX.Y.Z` tag for that same commit.
- **A partial metadata bump, a version bump without the matching release tag, or a
  newest-line release that `main` does not point at, is an incomplete release.**
```

**`CONTRIBUTING.md:13`.** "Branch from `ansible`, which is the primary
development branch. `main` is the latest release and takes no pull
requests:"

**`README.md`, Installation, Option 1 (`:145-154`).** After the code block,
one paragraph: a plain clone checks out `main`, which is always the latest
release; development happens on `ansible`; the installation guide shows how
to install a chosen release.

**`docs/getting-started/install.md`** (decisions 5 and 6).

- Under "Installation Methods" (`:61`), before Method 1, the same statement
  and the pinned clone:

  ```bash
  # Pick a release: https://github.com/tomazb/rh-acm-switchover/releases
  VERSION=X.Y.Z   # a released version, without the leading "v"
  git clone --branch "v${VERSION}" https://github.com/tomazb/rh-acm-switchover.git
  ```

- Method 2 (`:82-88`), replacing the `main.zip` download. GitHub drops the
  leading `v` from the directory name; `v1.6.3` unpacks to
  `rh-acm-switchover-1.6.3/`.

  ```bash
  # Pick a release: https://github.com/tomazb/rh-acm-switchover/releases
  VERSION=X.Y.Z   # a released version, without the leading "v"
  curl -fsSLO "https://github.com/tomazb/rh-acm-switchover/archive/refs/tags/v${VERSION}.tar.gz"
  tar -xzf "v${VERSION}.tar.gz"
  cd "rh-acm-switchover-${VERSION}"
  ```

- Upgrade guide (`:481-483`), replacing `git pull origin main`. Add a line
  telling the reader to read the release notes first, because a release
  can contain breaking changes.

  ```bash
  cd rh-acm-switchover
  VERSION=X.Y.Z   # the release you are upgrading to, without the leading "v"
  git fetch --tags origin
  git checkout "v${VERSION}"
  ```

**`docs/development/ci.md`, "Testing the Setup" (`:76-118`).** State the
three triggers of `container-build.yml`. Remove the test-branch recipe and
the empty commit to `main`. Correct `:116`: a version tag also moves
`latest`. Add a "Publishing a release" subsection that holds steps P1 to
P3 below. This file is the publishing authority in the `AGENTS.md` index,
so the recurring procedure lives here.

**`.github/workflows/ci-cd.yml:5,7`.** Both filters become
`[ main, ansible, release-2.0 ]`. `main` stays, so the release commit gets
a recorded run on the default branch.

**Tests.**

- `tests/test_ci_guardrails.py`: every branch in a `branches:` filter of
  the four workflows is named in the `AGENTS.md` branch-policy section.
  Fails today on `develop`.
- `tests/test_ci_guardrails.py`: `AGENTS.md` states the `main` rule,
  written like `test_agents_documents_the_release_branch_exception`.
- `tests/test_documentation_guardrails.py`: `README.md` and the documents
  under `docs/getting-started/`, `docs/operations/` and `docs/deployment/`
  hold no download from `archive/refs/heads/` and no git command that
  names a branch from the policy section. Fails today on `install.md:86`
  and `:483`.

**`CHANGELOG.md`.** One entry under `[Unreleased]`, "Changed".

Not changed: `container-build.yml`, `security.yml`,
`ansible-collection-foundation.yml`, the collection's `compatibility.md`
(`:204` stays true), `galaxy.yml` and the Helm chart (their repository URLs
name no branch), the `Containerfile` labels, `rbac-deployment.md:668`, the
seven plain clones, the runbook and the skills.

### Publishing-time steps

The pull request runs none of these. P1 to P3 repeat at every later
release, before its tag, with that release's branch and version.

Superseded on 2026-12-06 by review round 1: the P1 to P3 commands below
are the approved draft and are not safe to copy. An unset `R` turns the
P2 push into a delete of `main`, and P1 does not stop on a failed command
or an empty run list. Run steps 1 to 3 of "Publishing a Release" in
`docs/development/ci.md` instead. Those blocks run on their own in a
fresh shell and stop on any failure or empty value.

**P0. Ruleset (decision 4; owner, once, before P2; a settings change).**
This command has not been run. Its shape is from the GitHub REST
reference, and the second command reads the result back: it prints
`deletion` and `non_fast_forward`.

```bash
gh api --method POST repos/tomazb/rh-acm-switchover/rulesets --input - <<'EOF'
{"name": "main: no force-push, no deletion", "target": "branch", "enforcement": "active",
 "conditions": {"ref_name": {"include": ["refs/heads/main"], "exclude": []}},
 "rules": [{"type": "deletion"}, {"type": "non_fast_forward"}]}
EOF
gh api repos/tomazb/rh-acm-switchover/rules/branches/main --jq '.[].type'
```

**P1. Preflight (release coordinator, read-only).** Run after the release
pull request is merged into `release-2.0` and its CI is green. Every
command was run on 2026-12-06 against `5d47f42f`. The version check stops
there, as it should before the release pull request exists.

```bash
REPO=tomazb/rh-acm-switchover
RELEASE_BRANCH=release-2.0
VERSION=2.0.0
git fetch origin --prune --tags
R=$(git rev-parse "origin/${RELEASE_BRANCH}")
git merge-base --is-ancestor origin/main "$R" || echo "STOP: not a fast-forward"
git show "$R:lib/__init__.py" | grep -q "__version__ = \"${VERSION}\"" || echo "STOP: not the release commit"
gh run list --repo "$REPO" --commit "$R" --json workflowName,headBranch,conclusion
# Open issues that the push would close. Expected: no output.
git log --format=%B "origin/main..$R" \
  | grep -ioE '\b(close[sd]?|fix(e[sd])?|resolve[sd]?):? +#[0-9]+' | grep -oE '[0-9]+$' | sort -un \
  | while read -r n; do gh issue view "$n" --repo "$REPO" --json number,state,title \
      --jq 'select(.state == "OPEN") | "#\(.number) \(.title)"'; done
```

Any `STOP`, a run that is not `success`, or a listed issue that should
stay open goes back to the owner.

**P2. The push (decisions 2 and 3; release coordinator, after the owner
confirms it).** Never with `--force`. Git refuses anything that is not a
fast-forward.

```bash
git push origin "$R:refs/heads/main"
```

**P3. Verify (release coordinator, read-only).** The second command prints
`**Version 2.0.0**` and the release date.

```bash
git fetch origin && test "$(git rev-parse origin/main)" = "$R" && echo "main is at the release commit"
gh api "repos/$REPO/readme" --jq .content | base64 -d | sed -n 3p
gh run list --repo "$REPO" --branch main --commit "$R" --event push --json workflowName,status,conclusion
```

Wait for the four workflows. `Build and Push Container Image` must
succeed, including its `Test Container Image` job. If it fails there is no
tag: the fix lands on `ansible`, is cherry-picked to `release-2.0`, and P1
to P3 run again on the new commit. `main` is not rewound.

**P4. Tag `v2.0.0` on `$R`.** Owned by #419 and unchanged. This design
only places it after P3.

**P5. Merge `release-2.0` back into `ansible` with a merge commit.**
Existing policy. Then check:

```bash
git fetch origin && git merge-base --is-ancestor origin/main origin/ansible && echo "main is an ancestor of ansible"
```

**P6. Record.** Tick the #546 line in #419, post the P3 output on #546
and close it.

## Testing and verification

- Write the three guardrails first and show each failing on the unchanged
  base, on the lines named above.
- This is a documentation and process change with one CI trigger edit. Run
  `tests/test_ci_guardrails.py` and `tests/test_documentation_guardrails.py`
  through uv, and resolve every changed link. No full-suite run.
- Compare the `AGENTS.md` diff with the approved wording character for
  character. Check that the base-relative protected-file diff is empty.
- Hold the pre-creation review at documentation and process depth, then
  rely on exact-head CI on the pull request.
- Acceptance maps to P3 (the front page shows the 2.0 README), the
  documentation guardrail (no branch-head install) and the two CI
  guardrails (`AGENTS.md` states the policy and the triggers match it).

## Left to the builder

- The prose of the README, `CONTRIBUTING.md`, `install.md` and `ci.md`
  edits, within the content fixed above.
- Guardrail names and mechanics, and the changelog wording.
- The rebase order against #545, #427 and #428.

Calls made here without the operator, to check while reading: `develop` is
removed and `main` stays in the CI triggers; `ci.md` is the home of the
per-release procedure; `curl` and `tar` replace `wget` and `unzip`; the
pinned clone is a full clone, so `git fetch --tags` works for the upgrade;
`rbac-deployment.md:668` keeps its `main` link.
