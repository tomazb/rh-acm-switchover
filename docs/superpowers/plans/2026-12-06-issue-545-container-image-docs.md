# Container image documentation implementation plan

> For agentic workers. Use Superpowers executing-plans to build the approved
> design task by task. Execution method: Native, in the design's thread.

**Goal**
Make the operator documents state where the 2.0 image is published, in one
identical statement, and tie every image reference to the release workflow
with a guardrail test.

**Architecture**
One "Published image" section, copied verbatim into three documents. Examples
use the fully qualified Quay name with the moving tag `2`; local builds use
`localhost/acm-switchover:<tag>`. One documentation guardrail reads the image
names and tag patterns from `container-build.yml` and reports every violation
in a single failure.

**Tech stack**
Markdown, pytest, PyYAML.

**Spec**
[Approved design](../specs/2026-12-06-issue-545-container-image-docs-design.md).
The statement is the fenced block under "Changes in detail"; copy it verbatim.

## Constraints

- Base and merge base `5d47f42fbca2b61c1eb063fec9873777012d405b`. The PR
  targets `ansible` and says `Refs #545`, not `Fixes`.
- No edit to the protected runbook, `.claude/skills/**`, `completions/`,
  `get-pip.py`, `*.lock`, `AGENTS.md`, the workflow or the Containerfile.
- No registry is contacted. `cosign verify` is not run; the PR says so.
- Canonical image: `quay.io/tomazborstnar/acm-switchover:2`. Second registry:
  `ghcr.io/tomazb/acm-switchover`. Local builds:
  `localhost/acm-switchover:<tag>`.
- `test_container_docs_state_dirs_and_cli_examples_are_valid` keeps passing
  (12 CLI and 6 `--entrypoint` examples at least). `container.md` keeps citing
  `kubernetes>=29.0.0`.
- In `docs/development/ci.md` only the "Create a version tag" step changes:
  the example tag, the tag list and the `latest` sentence. #546 will rewrite
  the surrounding lines.
- Focused tests only, through uv, without `-n auto`:
  `uv run --quiet --no-project --with-requirements requirements.txt --with-requirements requirements-dev.txt python -m pytest <files> -q -p no:cacheprovider`.

## Review focus

1. `cosign verify` has never run against an image. Flag names and the
   identity are proven only by the post-tag check in the design's D5.
2. An example that names a published image with no tag pulls `latest`
   silently. Task 1 pins this: an untagged published name outside the
   statement is a violation.
3. Image references in documents the guard does not scan (`README.md`, the
   collection documents, later changelog entries) stay unguarded.
4. "Most recently published" for `2` and `2.0` describes registry behaviour no
   test can observe.
5. A workflow change to `env` or the semver patterns must fail the guard, not
   pass with a stale allowlist. Task 1 asserts both before using them.

## Task 1. Guardrail test, then the documents

Files: `tests/test_documentation_guardrails.py` (append),
`docs/getting-started/container.md`, `docs/getting-started/install.md`,
`docs/operations/quickref.md`, `deploy/helm/acm-switchover-rbac/README.md`,
`docs/development/ci.md`, `CHANGELOG.md`.

- [ ] Append the test. Names and values:

  ```python
  CONTAINER_BUILD_WORKFLOW = ".github/workflows/container-build.yml"
  UPSTREAM_REPOSITORY_OWNER = "tomazb"
  PUBLISHED_IMAGE_STATEMENT_DOCS = (
      "docs/getting-started/container.md",
      "docs/getting-started/install.md",
      "docs/operations/quickref.md",
  )
  OPERATOR_IMAGE_DOCS = (*PUBLISHED_IMAGE_STATEMENT_DOCS, "deploy/helm/acm-switchover-rbac/README.md")
  CI_SETUP_DOC = "docs/development/ci.md"
  LOCAL_IMAGE_NAME = "localhost/acm-switchover"
  SIGNING_ISSUER = "https://token.actions.githubusercontent.com"
  _PUBLISHED_IMAGE_HEADING = re.compile(r"^#{2,4} Published image\n", re.MULTILINE)
  _IMAGE_REFERENCE = re.compile(r"(?<![\w./:-])((?:[\w.-]+/)*acm-switchover):(\w[\w.-]*)")
  _RELEASE_TAG = re.compile(r"(?:[2-9]|[1-9]\d+)(?:\.\d+){0,2}")

  def _published_image_names() -> tuple[str, ...]: ...
  def _published_image_statement(path: str, problems: list[str]) -> str: ...
  def _cosign_verify_commands(text: str) -> list[str]: ...
  def test_container_image_references_match_release_workflow(): ...
  ```

  - `_published_image_names` parses the workflow. It asserts
    `env["GHCR_IMAGE_NAME"] == "${{ github.repository_owner }}/acm-switchover"`
    and that the `meta` step's `tags` holds the exact lines
    `type=semver,pattern={{version}}`, `type=semver,pattern={{major}}.{{minor}}`
    and `type=semver,pattern={{major}}`. It returns the Quay name from
    `QUAY_REGISTRY` and `QUAY_IMAGE_NAME`, then the GHCR name from
    `GHCR_REGISTRY`, the owner constant and `acm-switchover`.
  - `_published_image_statement` returns the stripped text between the one
    `Published image` heading and the next heading (`_ANY_HEADING`). A missing
    or repeated heading appends a problem and returns `""`.
  - `_cosign_verify_commands` returns the `cosign verify` commands found in
    `_BASH_FENCE` blocks, with `_LINE_CONTINUATION` joined.
  - The test collects problems as `path:line: message` strings and ends with
    one `assert not problems`. Rules:
    1. The three statements are equal to the one in `container.md`. Each
       contains every published name. Each has exactly one `cosign verify`
       command, which contains `--certificate-identity`,
       `--certificate-oidc-issuer` followed by `SIGNING_ISSUER`, `@refs/tags/v`
       and, with backslashes removed,
       `.github/workflows/container-build.yml`.
    2. In `OPERATOR_IMAGE_DOCS`, every `_IMAGE_REFERENCE` match is a published
       name whose tag fully matches `_RELEASE_TAG`, or has the name
       `LOCAL_IMAGE_NAME`. Anything else, a bare `acm-switchover:<tag>`
       included, is a problem.
    3. In `OPERATOR_IMAGE_DOCS`, a published name that is not followed by
       `:` and a tag is a problem unless it lies inside the statement.
    4. In `CI_SETUP_DOC`, rule 2 applies, and the tags `latest` and `sha-…`
       are also allowed on a published name.
    5. In all five documents, every `cosign verify` command contains
       `--certificate-identity`, and `cosign download sbom` is absent.

- [ ] Run the new test on the unchanged documents and keep the output.
  Expected: FAIL, naming the three missing `Published image` headings, the
  bare `acm-switchover:latest` references, `acm-switchover:v1.0.0`, the Quay
  `:latest` references, the two bare `cosign` commands and, in `ci.md`,
  `:v1.0.0` and the `1.x` tags. No `system:serviceaccount:` or
  `/var/lib/acm-switchover:Z` line appears.
- [ ] `container.md`: replace "Overview" with `## Published image` and the
  statement. Remove "Building the Image". Replace every run and manifest
  `acm-switchover:latest` with the canonical image. In "Using Specific
  Version" use the canonical name with `2.0.0` and with `2.0`. Replace the
  "Image Verification" commands with one line linking to
  `#published-image`. Name the four local builds
  `localhost/acm-switchover:<tag>` and add one sentence on using that name in
  the examples. Best practice 1 becomes "Pin an exact release tag (`X.Y.Z`)
  or the image digest in production". Delete "Version History" and add links
  to `../../CHANGELOG.md` and the Releases page under "Related Documentation".
- [ ] `install.md`: add `### Published image` with the statement before "Quick
  Container Run"; make the run example and the Job `image:` canonical.
- [ ] `quickref.md`: replace "Pull Image" with `### Published image` and the
  statement; make the ten other references canonical.
- [ ] Helm chart README: make the Pod `image:` canonical.
- [ ] `ci.md`, step "Create a version tag" only: example tag `v2.0.0`; list
  `2.0.0`, `2.0`, `2`, `sha-<short commit>` and `latest` on the GHCR name; the
  sentence says `main` builds and version-tag builds both move `latest`.
- [ ] `CHANGELOG.md`: one entry at the top of `[Unreleased]` `### Fixed`.
- [ ] Run the new test. Expected: PASS.
- [ ] Run the three guardrail files
  (`tests/test_documentation_guardrails.py`, `tests/test_ci_guardrails.py`,
  `tests/test_container_supply_chain.py`). Expected: all pass.
- [ ] Commit: `docs(container): state where the image is published and guard it (#545)`.

## Task 2. Evidence and gates

- [ ] Mutation checks, one at a time on the committed tree. For each: apply,
  prove with `grep` that it is on disk, run the new test, keep the failure
  line, restore with `git checkout -- <file>`, confirm a clean tree.
  1. `quickref.md`: one example tag `:2` becomes `:latest`. Expected: rule 2
     names the line.
  2. `container.md`: `:2.0.0` becomes `:v2.0.0`. Expected: rule 2 names it.
  3. `install.md`: one word of the statement changes. Expected: rule 1
     reports the unequal statement, and nothing else.
  4. All three statements: the `--certificate-identity-regexp` line is
     removed. Expected: rule 1 and rule 5 report the missing identity; the
     statements are still equal.
- [ ] Formatting on the changed test file, with the flags from
  `docs/development/testing.md`: `black --check --line-length 120 --diff` and
  `isort --check-only --profile black --line-length 120`. Expected: no change.
  `flake8 --select=E9,F63,F7,F82` on the file. Expected: 0.
- [ ] Added links: `../../CHANGELOG.md` resolves from `container.md`; the
  `#published-image` anchor exists; `gh release list` shows the Releases page
  has entries.
- [ ] `git diff --name-only origin/ansible...HEAD` lists only the files above
  plus the spec and this plan; the same command restricted to the protected
  paths prints nothing; `git diff --check` is clean.
- [ ] `git fetch origin`. If `origin/ansible` moved, rebase and rerun the three
  guardrail files.
- [ ] Simplification review of the new test, recorded for the PR body.
- [ ] Draft the PR body and the text for "Publishing" in #419. Stop before any
  push; the orchestrator arranges the pre-creation review.
