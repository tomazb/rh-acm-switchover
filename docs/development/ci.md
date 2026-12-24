# GitHub Actions Setup Guide

This guide explains how to configure GitHub repository secrets for automated container image builds and publishing.

## Registry Secrets

GitHub Actions can always publish the container image to GitHub Container Registry (GHCR) using the built-in `GITHUB_TOKEN`. Quay.io publishing requires repository secrets. A release tag needs them; a `main` or manual run does not.

### 1. Quay.io Credentials (Required for a Release)

When `QUAY_USERNAME` and `QUAY_PASSWORD` are configured, tag, `main` and manual builds publish to both GHCR and Quay.io. If either secret is missing, a release tag run fails before it publishes anything, because the operator documents name the Quay.io image. A `main` or manual run prints a warning and publishes to GHCR only.

#### Create Quay.io Account and Repository

1. Go to [quay.io](https://quay.io) and sign up/login
2. Create a new repository: `acm-switchover`
3. Set repository visibility to public: operators and the workflow's image test pull without credentials
4. Create a robot account or use your personal credentials

#### Generate Quay.io Token

**Option A: Robot Account (Recommended)**

1. Go to your Quay.io account settings
2. Navigate to "Robot Accounts"
3. Click "Create Robot Account"
4. Name it: `acm_switchover_publisher`
5. Grant it "Write" permissions to your `acm-switchover` repository
6. Download the credentials (username and token)

**Option B: Personal Account**

1. Go to Account Settings → CLI Password
2. Generate encrypted password
3. Use your username and encrypted password

#### Add Secrets to GitHub

1. Go to your GitHub repository
2. Navigate to **Settings → Secrets and variables → Actions**
3. Click "New repository secret"
4. Add the following secrets:

**QUAY_USERNAME**

```text
Value: <your-quay-username>
# Example: tomazborstnar+acm_switchover_publisher (for robot account)
# Or: tomazborstnar (for personal account)
```

**QUAY_PASSWORD**

```text
Value: <your-quay-token>
# Example: ABC123XYZ... (the encrypted password or robot token)
```

### 2. GitHub Token (Built In)

GitHub automatically provides `GITHUB_TOKEN` for workflows. No additional configuration needed for:
- Creating releases
- Uploading artifacts
- Uploading security scans

## Workflow Permissions

Ensure the GitHub Actions workflow has required permissions:

1. Go to **Settings → Actions → General**
2. Under "Workflow permissions":
   - Select "Read and write permissions"
   - Check "Allow GitHub Actions to create and approve pull requests"
3. Click "Save"

## Testing the Setup

`container-build.yml` runs on three triggers only: a push to `main`, a push of a `v*.*.*` tag, and a
manual run (`workflow_dispatch`). No other branch push and no pull request runs it, and every run
publishes the image tags it generates and runs `Test Container Image` against the published image
(Quay.io when Quay secrets are configured, otherwise GHCR). To check that the image builds without
publishing anything, build it locally as the [container guide](../getting-started/container.md)
describes.

### Publishing a Release

`main` is the default branch and always points at the latest release. The rule is in
[`AGENTS.md`](../../AGENTS.md#repository-identity-and-primary-branch). At each release on the newest
release line, the release coordinator fast-forwards `main` to the release commit before the tag is
pushed, and only after the owner confirms that push. A patch release on an older line skips steps 1
to 3. `Test Container Image` runs on `main`, release tags, and manual (`workflow_dispatch`) runs
(pulling and testing the published multi-arch image by digest — from Quay.io when Quay secrets are
configured, or from GHCR otherwise), so the `main` run rehearses the full image build and smoke test
on the release commit before the tag exists.

Each block runs on its own, in a fresh bash shell, from a clone whose `origin` is this repository on
GitHub. It sets the values it uses, runs in a subshell that exits at the first failed command, and
stops when a value is empty. Steps 2 and 3 start with an empty `R=`: fill in the full SHA from the
`PREFLIGHT PASSED` line of step 1. Where a block cannot decide, it stops and the owner decides. What
the blocks do not check is listed after them.

1. **Preflight** (release coordinator; read-only). Run it once the release pull request is merged
   into the release branch and the push runs on the release branch have finished. Set
   `RELEASE_BRANCH` and `VERSION` to the release being published. The block checks that the fetched
   refs still match `origin`; that the head of the release branch declares `VERSION` and is a
   fast-forward from `main`; that its push runs passed; and that the push would close no open issue.
   `CI/CD Pipeline` and `ansible-collection-foundation` must have run, and every push run on that
   commit that the query returns (at most 50) must have succeeded. A push to the release branch does
   not run `container-build.yml`; a manual run of it there is possible, and the block does not read
   it. `Security Scan` has a `paths` filter, so GitHub's rules for path filters decide whether a push
   runs it. When it did not run, the block prints `NO SECURITY SCAN` after `PREFLIGHT PASSED`, and
   the owner decides from those rules, before confirming step 2, whether its absence is expected.
   The block prints `PREFLIGHT PASSED` and the full SHA only when every check passed.

   ```bash
   (
     set -euo pipefail
     REPO=tomazb/rh-acm-switchover
     RELEASE_BRANCH=release-2.0
     VERSION=2.0.0
     stop() { echo "STOP: $*" >&2; exit 1; }
     live() { git ls-remote --exit-code origin "refs/heads/$1" | awk -F'\t' -v ref="refs/heads/$1" '$2 == ref { print $1; f = 1 } END { exit !f }'; }
     : "${REPO:?}" "${RELEASE_BRANCH:?}" "${VERSION:?}"
     git fetch --no-prune origin
     R=$(git rev-parse --verify "refs/remotes/origin/${RELEASE_BRANCH}^{commit}")
     main_sha=$(git rev-parse --verify "refs/remotes/origin/main^{commit}")
     release_live=$(live "$RELEASE_BRANCH") || stop "cannot read ${RELEASE_BRANCH} on origin, or the branch is gone"
     main_live=$(live main) || stop "cannot read main on origin"
     [ "$release_live" = "$R" ] && [ "$main_live" = "$main_sha" ] \
       || stop "the fetched ${RELEASE_BRANCH} or main differs from origin"
     init_py=$(git show "${R}:lib/__init__.py")
     grep -qxF "__version__ = \"${VERSION}\"" <<<"$init_py" || stop "$R is not version ${VERSION}"
     [ "$main_sha" != "$R" ] || stop "origin/main is already $R: step 2 is done, go to step 3"
     git merge-base --is-ancestor "$main_sha" "$R" || stop "$R is not a fast-forward from origin/main"
     runs=$(gh run list --repo "$REPO" --branch "$RELEASE_BRANCH" --commit "$R" --event push --limit 50 \
       --json workflowName,status,conclusion --jq '.[] | [.workflowName, .status, .conclusion] | @tsv')
     has_run() { awk -F'\t' -v wf="$1" '$1 == wf { f = 1 } END { exit !f }' <<<"$runs"; }
     for wf in "CI/CD Pipeline" ansible-collection-foundation; do
       has_run "$wf" || stop "no ${wf} run for $R"
     done
     unfinished=$(awk -F'\t' 'NF && $2 != "completed"' <<<"$runs")
     [ -z "$unfinished" ] || stop "runs still running, run step 1 again when they finish:"$'\n'"$unfinished"
     failed=$(awk -F'\t' 'NF && $3 != "success"' <<<"$runs")
     [ -z "$failed" ] || stop "runs that did not succeed:"$'\n'"$failed"
     # Open issues that the push would close, by a closing keyword in a commit message.
     keyword="\\b(close[sd]?|fix(e[sd])?|resolve[sd]?):?[[:space:]]+(${REPO}#|https://github\\.com/${REPO}/issues/|#)[0-9]+"
     log=$(git log --format=%B "${main_sha}..${R}")
     rc=0; refs=$(grep -ioE "$keyword" <<<"$log") || rc=$?
     [ "$rc" -le 1 ] || stop "the closing-keyword scan failed (grep exit $rc)"
     numbers=$(sed -E 's/.*[^0-9]([0-9]+)$/\1/' <<<"$refs" | sort -un) || stop "the issue-number extraction failed"
     open=$(for n in $numbers; do
       gh api "repos/${REPO}/issues/${n}" --jq 'select(.state == "open" and .pull_request == null) | "#\(.number) \(.title)"' || exit 1
     done)
     [ -z "$open" ] || stop "pushing $R would close these open issues:"$'\n'"$open"
     echo "PREFLIGHT PASSED: R=$R"
     has_run "Security Scan" || echo "NO SECURITY SCAN: no Security Scan run on ${RELEASE_BRANCH} for $R"
   )
   ```

   Every `STOP`, and any other non-zero exit, goes back to the owner, with two exceptions.
   `origin/main is already ...` means step 2 already ran for this commit, so go on to step 3.
   `runs still running` means wait until they finish and run step 1 again. For open issues that the
   push would close, the owner decides whether each one may close. A failed issue lookup also goes
   to the owner: a closing keyword that names a number with no issue, such as `Closes #99999`, ends
   the block with `gh`'s own `Not Found (HTTP 404)` and no `STOP` line.

2. **Push** (release coordinator, after the owner confirms this push of `R` at the time). Set
   `RELEASE_BRANCH` as in step 1, and `R` to the full SHA from its `PREFLIGHT PASSED` line. Before
   this step, read back the active `main` ruleset (P0 in #419):
   `gh api repos/tomazb/rh-acm-switchover/rules/branches/main --jq '.[].type'` must print `deletion`
   and `non_fast_forward`. Never push with `--force`: without it, git refuses to move `main` to a
   commit that is not a fast-forward. Git does not refuse a delete; on the server, the ruleset does.
   The block does not repeat step 1's version, run and issue checks. It checks, against `origin`
   itself, that `R` names exactly that commit in this clone, that it is the live head of the release
   branch, and that live `main` is an ancestor of it. Every fetch and push URL of `origin` must be
   this repository on GitHub, because `git push` writes to every push URL. The block pushes
   `${R}^{commit}`, so a local branch or tag named like the SHA cannot stand in for the commit, and
   `--no-follow-tags` keeps a `push.followTags` setting from pushing local tags.

   ```bash
   (
     set -euo pipefail
     REPO=tomazb/rh-acm-switchover
     RELEASE_BRANCH=release-2.0
     R=                    # the full SHA from the PREFLIGHT PASSED line of step 1
     stop() { echo "STOP: $*" >&2; exit 1; }
     live() { git ls-remote --exit-code origin "refs/heads/$1" | awk -F'\t' -v ref="refs/heads/$1" '$2 == ref { print $1; f = 1 } END { exit !f }'; }
     : "${REPO:?}" "${RELEASE_BRANCH:?}" "${R:?set R to the full SHA that step 1 printed}"
     [[ "$R" =~ ^[0-9a-f]{40}$ ]] || stop "R is not a full 40-character SHA: $R"
     [ "$(git rev-parse --verify "${R}^{commit}")" = "$R" ] || stop "$R does not name that commit in this clone"
     urls=$(git remote get-url --all origin && git remote get-url --all --push origin) || stop "cannot read the URLs of origin"
     while IFS= read -r url; do
       [[ "$url" =~ ^(https://github\.com/|git@github\.com:|ssh://git@github\.com/)${REPO}(\.git)?$ ]] \
         || stop "origin is not ${REPO} on GitHub: $url"
     done <<<"$urls"
     release_live=$(live "$RELEASE_BRANCH") || stop "cannot read ${RELEASE_BRANCH} on origin"
     [ "$release_live" = "$R" ] || stop "$R is not the live head of ${RELEASE_BRANCH}"
     main_sha=$(live main) || stop "cannot read main on origin"
     [ "$main_sha" != "$R" ] || stop "main is already $R: go to step 3"
     git merge-base --is-ancestor "$main_sha" "$R" || stop "live main is not an ancestor of $R"
     git push --no-follow-tags origin "${R}^{commit}:refs/heads/main"
   )
   ```

   On `main is already ...`, go to step 3. Every other `STOP`, and any other non-zero exit, goes
   back to the owner.

3. **Verify** (release coordinator; read-only). Set `VERSION` as in step 1 and `R` as in step 2.
   The block checks that `main` on GitHub is `R` and that line 3 of the README at `R` names
   `VERSION`, then checks the push runs on `main` for `R`. `CI/CD Pipeline`,
   `ansible-collection-foundation`, `Build and Push Container Image` and `Security Scan` must run and
   succeed, and the container run must include a successful `Test Container Image` job. The block
   ends with `VERIFIED`, `NOT YET` or a `STOP`.

   ```bash
   (
     set -euo pipefail
     REPO=tomazb/rh-acm-switchover
     VERSION=2.0.0
     R=                    # the full SHA from the PREFLIGHT PASSED line of step 1
     stop() { echo "STOP: $*" >&2; exit 1; }
     live() { git ls-remote --exit-code origin "refs/heads/$1" | awk -F'\t' -v ref="refs/heads/$1" '$2 == ref { print $1; f = 1 } END { exit !f }'; }
     : "${REPO:?}" "${VERSION:?}" "${R:?set R to the full SHA that step 1 printed}"
     [[ "$R" =~ ^[0-9a-f]{40}$ ]] || stop "R is not a full 40-character SHA: $R"
     main_sha=$(live main) || stop "cannot read main on origin"
     [ "$main_sha" = "$R" ] || stop "main on origin is ${main_sha}, not $R"
     readme=$(gh api "repos/${REPO}/readme?ref=${R}" --jq .content | base64 -d | sed -n 3p)
     grep -qF "**Version ${VERSION}**" <<<"$readme" || stop "line 3 of the README at $R is not Version ${VERSION}: $readme"
     runs=$(gh run list --repo "$REPO" --branch main --commit "$R" --event push --limit 50 \
       --json workflowName,status,conclusion,databaseId \
       --jq '.[] | [.workflowName, .status, .conclusion, .databaseId] | @tsv')
     failed=$(awk -F'\t' '$2 == "completed" && $3 != "success"' <<<"$runs")
     [ -z "$failed" ] || stop "failed runs:"$'\n'"$failed"
     nl=$'\n'
     todo=$(awk -F'\t' 'NF && $2 != "completed" { print $1 ": " $2 }' <<<"$runs")
     for wf in "CI/CD Pipeline" ansible-collection-foundation "Build and Push Container Image" "Security Scan"; do
       awk -F'\t' -v wf="$wf" '$1 == wf { f = 1 } END { exit !f }' <<<"$runs" \
         || todo="${todo}${todo:+$nl}${wf}: not started"
     done
     if [ -n "$todo" ]; then echo "NOT YET:${nl}${todo}"; exit 1; fi
     id=$(awk -F'\t' '$1 == "Build and Push Container Image" { print $4; exit }' <<<"$runs")
     job=$(gh run view "$id" --repo "$REPO" --json jobs \
       --jq '.jobs[] | select(.name == "Test Container Image") | .conclusion')
     [ "$job" = success ] || stop "Test Container Image in run ${id}: ${job:-missing}"
     echo "VERIFIED: main is at $R, the README says Version ${VERSION}, and its push runs passed"
   )
   ```

   On `NOT YET`, run the block again a few minutes later. A required run that has not started ten
   minutes after the push is a `STOP` for the owner. That includes `Security Scan`: whether it may
   stay away is the owner's decision under GitHub's rules for path filters, which run a path-filtered
   workflow anyway for a push of more than 1,000 commits or when GitHub cannot compute the diff. The
   block does not evaluate that, and it never prints `VERIFIED` without the scan.
   Pushing a commit that `main` already has starts no runs (git prints `Everything up-to-date`), so
   repeating step 2 retries nothing. If a run failed for a reason outside the commit, such as a
   registry outage, re-run it with `gh run rerun <run-id> --failed --repo tomazb/rh-acm-switchover`
   after the owner confirms, because a `main` run publishes images. If the failure is in the commit
   there is no tag: the fix lands on `ansible`, is cherry-picked to the release branch, and steps 1
   to 3 run again on the new commit. `main` is not rewound. Every other `STOP`, and a command that
   fails with its own error text, goes back to the owner.

The tag push follows, on the same commit `$R`, as the release tracker's tag step. Once the release
branch is merged back into `ansible` with a merge commit, never a squash or a rebase, the release
coordinator runs this read-only check, which must succeed:

```bash
git fetch --no-prune origin \
  refs/heads/main:refs/remotes/origin/main \
  refs/heads/ansible:refs/remotes/origin/ansible &&
git merge-base --is-ancestor refs/remotes/origin/main refs/remotes/origin/ansible &&
echo "main is an ancestor of ansible"
```

The blocks do not check:

- the release content beyond line 3 of the README and the version line of `lib/__init__.py`; the
  release gates cover the other version surfaces;
- whether `Security Scan` was due: step 1 prints its absence, and step 3 stops without it;
- issues closed by anything other than a closing keyword in a commit message, or whether a keyword
  stands inside quoted text (step 1 stops on it either way);
- in step 2, the version, runs and issues of `R`: step 2 does not repeat those checks of step 1, so
  it pushes any `R` that passes its own checks, even one step 1 would stop on;
- the URLs of `origin` in steps 1 and 3: they read through its first fetch URL, and only step 2
  checks every URL, before the push;
- a push to `main` or to the release branch by someone else between the checks of step 2 and its
  push;
- the `main` ruleset itself: step 2 asks for the read-back, and the block does not query it;
- runs other than the four named, or runs started by an event other than `push`, beyond requiring
  that every push run the query returns (at most 50) succeeded.

### Test Full Pipeline (With Publishing)

1. **Fast-forward `main` to a release commit**, as described in
   [Publishing a Release](#publishing-a-release). Never push a test commit to `main`.

   This will build and push to `ghcr.io/tomazb/acm-switchover:latest`

   If Quay secrets are configured, it will also push to `quay.io/tomazborstnar/acm-switchover:latest`.

2. **Version tags are not a test**:

   A version tag is pushed only by the release coordinator, as a publishing step of a release, on the release
   commit, after the owner confirms it. Never push a version tag to test the pipeline.

   A `vX.Y.Z` tag push, for example `v2.0.0`, builds and pushes:
   - `ghcr.io/tomazb/acm-switchover:2.0.0`
   - `ghcr.io/tomazb/acm-switchover:2.0`
   - `ghcr.io/tomazb/acm-switchover:2`
   - `ghcr.io/tomazb/acm-switchover:sha-<short commit>`
   - `ghcr.io/tomazb/acm-switchover:latest`

   It also pushes the matching `quay.io/tomazborstnar/acm-switchover:*` tags. Without the Quay
   secrets the run fails before it pushes anything.

   The `latest` tag is updated by `main` branch builds and by version-tag builds, except pre-release tags.

   When the image test passes, it also creates a GitHub Release that names the image digest, with the SBOM
   attached.

## Verify Successful Build

### Check GitHub Actions

1. Go to **Actions** tab in your repository
2. Click on the latest workflow run
3. Verify all jobs completed successfully:
   - ✅ build-and-push
   - ✅ test-container (for `main`, tags and manual runs; runs the published image by digest on amd64 and arm64)
   - ✅ publish-release (for tags only, after both other jobs passed)

A manual run on a branch other than `main` pushes the image under its `sha-<commit>` tag only, tests that
image and creates no GitHub Release.

### Verify GHCR

1. Go to your package page on GitHub
2. Verify new image tags are listed
3. Confirm the package digest matches the workflow output

### Verify Quay.io (Optional)

1. Go to [quay.io/repository/tomazborstnar/acm-switchover](https://quay.io/repository/tomazborstnar/acm-switchover)
2. Check "Tags" tab
3. Verify new images are listed
4. Check image metadata (labels, architecture support)

### Verify Image Locally

```bash
# Pull the image
podman pull ghcr.io/tomazb/acm-switchover:latest

# Run basic test
podman run --rm ghcr.io/tomazb/acm-switchover:latest --help

# Verify prerequisites
podman run --rm --entrypoint sh ghcr.io/tomazb/acm-switchover:latest -c "oc version --client && jq --version"
```

## Security Configuration

### Enable Image Scanning on Quay.io

1. Go to your Quay.io repository settings
2. Enable "Security Scanning"
3. Quay will automatically scan for vulnerabilities

### Review GitHub Security Alerts

1. Go to **Security** tab in GitHub
2. Check "Code scanning alerts" for Trivy results
3. Review and address any critical/high vulnerabilities

## Troubleshooting

### Build Fails: "denied: access forbidden"

**Issue**: Incorrect Quay.io credentials

**Solution**:
1. Verify `QUAY_USERNAME` and `QUAY_PASSWORD` are correct
2. Check robot account has "Write" permissions
3. Ensure repository name matches: `tomazborstnar/acm-switchover`

### Quay Secrets Are Missing

**Issue**: Workflow reports that `QUAY_USERNAME`/`QUAY_PASSWORD` are not set

**Behavior**:
1. A release tag run fails before it publishes an image, and creates no GitHub Release
2. A `main` or manual run warns, skips Quay.io and publishes to GHCR only

**Solution**:
1. Add both secrets before a release tag is pushed
2. After a failed tag run, add the secrets and re-run the failed run; do not push the tag again

### Build Fails: "manifest unknown"

**Issue**: First push to a new repository

**Solution**:
1. Ensure repository exists on Quay.io
2. Make it public or grant robot account access

### Multi-Arch Build Issues

**Issue**: ARM64 build fails

**Solution**:
1. Check if base image supports ARM64
2. Review QEMU setup in workflow
3. Verify architecture-specific binaries (oc, jq) download correctly

### Cosign Signing Fails

**Issue**: "COSIGN_EXPERIMENTAL required"

**Solution**: Already configured in workflow. If issues persist:
1. Check cosign version
2. Verify GitHub OIDC permissions
3. Review workflow logs

## Advanced Configuration

### Custom Image Registry

The registries and image names are set in the `env` block of `.github/workflows/container-build.yml`:

| Setting | Value | Login |
| --- | --- | --- |
| `QUAY_REGISTRY`, `QUAY_IMAGE_NAME` | `quay.io`, `tomazborstnar/acm-switchover` | Secrets `QUAY_USERNAME` and `QUAY_PASSWORD` |
| `GHCR_REGISTRY`, `GHCR_IMAGE_NAME` | `ghcr.io`, the repository owner's `acm-switchover` | Built-in `GITHUB_TOKEN` |

The operator documents and the generated release notes name these images, so change them together.

### Build on Schedule

Add scheduled builds to workflow:

```yaml
on:
  schedule:
    - cron: '0 2 * * 0'  # Weekly on Sunday at 2 AM
```

### Matrix Builds

Build for additional platforms:

```yaml
platforms: linux/amd64,linux/arm64,linux/ppc64le,linux/s390x
```

Note: Ensure base image and binaries support these architectures.

## Maintenance

### Regular Updates

1. **Weekly**: Review security scan results
2. **Monthly**: Update base image version
3. **Quarterly**: Review and update OC CLI version
4. **As needed**: Update Python dependencies

### Rotating Credentials

1. Generate new Quay.io robot account token
2. Update `QUAY_PASSWORD` secret in GitHub
3. Delete old robot account (after verifying new one works)

## Support

For issues with:
- **Quay.io**: https://access.redhat.com/support
- **GitHub Actions**: https://docs.github.com/en/actions
- **This project**: Create an issue at https://github.com/tomazb/rh-acm-switchover/issues

## Checklist

Before enabling automatic builds:

- [ ] Quay.io account created
- [ ] Repository `acm-switchover` created on Quay.io
- [ ] Robot account created (or credentials ready)
- [ ] `QUAY_USERNAME` secret added to GitHub
- [ ] `QUAY_PASSWORD` secret added to GitHub
- [ ] Workflow permissions set to "Read and write"
- [ ] Test build triggered and successful
- [ ] Image verified on Quay.io
- [ ] Image tested locally
- [ ] Security scanning enabled
- [ ] Documentation updated with correct image paths
