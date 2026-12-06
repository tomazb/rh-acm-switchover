# GitHub Actions Setup Guide

This guide explains how to configure GitHub repository secrets for automated container image builds and publishing.

## Registry Secrets

GitHub Actions can always publish the container image to GitHub Container Registry (GHCR) using the built-in `GITHUB_TOKEN`. Quay.io publishing is optional and requires repository secrets.

### 1. Quay.io Credentials (Optional)

When `QUAY_USERNAME` and `QUAY_PASSWORD` are configured, tag and `main` builds publish to both GHCR and Quay.io. If those secrets are absent, the workflow skips Quay.io and continues with GHCR only.

#### Create Quay.io Account and Repository

1. Go to [quay.io](https://quay.io) and sign up/login
2. Create a new repository: `acm-switchover`
3. Set repository visibility (public or private)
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
publishes the image tags it generates. To check that the image builds without publishing anything,
build it locally as the [container guide](../getting-started/container.md) describes.

### Publishing a Release

`main` is the default branch and always points at the latest release. The rule is in
[`AGENTS.md`](../../AGENTS.md#repository-identity-and-primary-branch). At each release the release
coordinator fast-forwards `main` to the release commit before the tag is pushed, and only after the
owner confirms that push. The `main` run of `container-build.yml` is the only run with the
`Test Container Image` job, so it rehearses the image build on the release commit before the tag
exists.

1. **Preflight** (read-only). Run after the release pull request is merged into the release branch
   and its CI is green. Set `RELEASE_BRANCH` and `VERSION` to the release being published.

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

   Any `STOP`, a run that is not `success`, or a listed issue that should stay open goes back to the
   owner.

2. **Push**, after the owner confirms it. Never with `--force`. Git refuses anything that is not a
   fast-forward.

   ```bash
   git push origin "$R:refs/heads/main"
   ```

3. **Verify** (read-only). The second command prints the README's version line for the new release.

   ```bash
   git fetch origin && test "$(git rev-parse origin/main)" = "$R" && echo "main is at the release commit"
   gh api "repos/$REPO/readme" --jq .content | base64 -d | sed -n 3p
   gh run list --repo "$REPO" --branch main --commit "$R" --event push --json workflowName,status,conclusion
   ```

   Wait for the four workflows. `Build and Push Container Image` must succeed, including its
   `Test Container Image` job. If it fails there is no tag: the fix lands on `ansible`, is
   cherry-picked to the release branch, and steps 1 to 3 run again on the new commit. `main` is not
   rewound.

The tag push follows. The release branch is then merged back into `ansible` with a merge commit,
never a squash or a rebase, and this check must succeed:

```bash
git fetch origin && git merge-base --is-ancestor origin/main origin/ansible && echo "main is an ancestor of ansible"
```

### Test Full Pipeline (With Publishing)

1. **Fast-forward `main` to a release commit**, as described in
   [Publishing a Release](#publishing-a-release). Never push a test commit to `main`.
   
   This will build and push to `ghcr.io/tomazb/acm-switchover:latest`

   If Quay secrets are configured, it will also push to `quay.io/tomazborstnar/acm-switchover:latest`.

2. **Create a version tag**:
   ```bash
   git tag v1.0.0
   git push origin v1.0.0
   ```
   
   This will always build and push:
   - `ghcr.io/tomazb/acm-switchover:v1.0.0`
   - `ghcr.io/tomazb/acm-switchover:1.0.0`
   - `ghcr.io/tomazb/acm-switchover:1.0`
   - `ghcr.io/tomazb/acm-switchover:1`

   If Quay secrets are configured, it will also push the matching `quay.io/tomazborstnar/acm-switchover:*` tags.

   The `latest` tag is updated by `main` branch builds, not by version-tag builds.

   And create a GitHub Release with SBOM attached.

## Verify Successful Build

### Check GitHub Actions

1. Go to **Actions** tab in your repository
2. Click on the latest workflow run
3. Verify all jobs completed successfully:
   - ✅ build-and-push
   - ✅ test-container
   - ✅ publish-release (for tags only)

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

### Quay Push Is Skipped

**Issue**: Workflow warns that Quay secrets are not configured

**Behavior**:
1. GHCR publishing continues successfully
2. Quay login, publish, and Quay-specific release references are skipped

**Solution**:
1. Add `QUAY_USERNAME` and `QUAY_PASSWORD` if dual publishing is required
2. Otherwise no action is needed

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

To use a different registry (e.g., Docker Hub, GitHub Container Registry):

1. Update workflow file `.github/workflows/container-build.yml`:
   ```yaml
   env:
     REGISTRY: ghcr.io  # or docker.io
     IMAGE_NAME: ${{ github.repository }}
   ```

2. Add corresponding secrets:
   - `DOCKER_USERNAME` and `DOCKER_PASSWORD` (Docker Hub)
   - `GHCR_TOKEN` (GitHub Container Registry)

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
