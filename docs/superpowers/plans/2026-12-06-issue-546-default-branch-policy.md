# Default branch policy implementation plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans
> to implement this plan task by task. Steps use checkbox (`- [ ]`) syntax.

**Goal:** State in policy, documents and CI that `main` follows releases, so
that the pre-release pull request for #546 is ready for review.

**Architecture:** Three guardrail tests hold the three acceptance points:
CI filters name only policy branches, `AGENTS.md` states the `main` rule,
and operator documents install from a release. The policy text, the
operator documents and the per-release procedure in `ci.md` are then
changed until the guardrails pass. Nothing is pushed and no publishing-time
step (P0 to P6) is run.

**Tech stack:** Markdown, one GitHub Actions trigger, pytest through uv.

**Spec:**
[Approved design](../specs/2026-12-06-issue-546-default-branch-policy-design.md).
"The spec" below means this file. Where a step says "verbatim", copy the
named block from it.

## Global Constraints

- Base and merge base `5d47f42fbca2b61c1eb063fec9873777012d405b`. Branch
  `docs/546-default-branch-policy`. Execution is Native, in this checkout.
- `AGENTS.md` receives exactly the two approved blocks and no other change.
- `docs/development/ci.md:102-118` is not touched (#545 owns it). New
  `ci.md` text contains no image reference.
- No edit to `container-build.yml`, `security.yml`,
  `ansible-collection-foundation.yml`, `rbac-deployment.md`, the seven
  plain clones, or any protected file (`docs/ACM_SWITCHOVER_RUNBOOK.md`,
  `.claude/skills/**`, `completions/`, `get-pip.py`, `*.lock`).
- No version literal in the operator documents: the placeholder is
  `VERSION=X.Y.Z`.
- No push, no pull request, no GitHub write, no subagent, no `-n auto`.
- Tests run as
  `PYTEST="$HOME/.local/bin/uv run --quiet --with-requirements requirements.txt --with-requirements requirements-dev.txt pytest -n 0 -p no:cacheprovider"`.
- Commits carry the repository's noreply identity, passed per command with
  `git -c user.name=... -c user.email=...`. No git config is written.
- New tests are inserted in the middle of their files, not at the end, to
  stay clear of sibling branches that append.

## Review Focus

1. A branch-named command written as inline code in a sentence
   (`` `git pull origin main` ``) must be flagged. Pinned by the first
   sample test in Task 1, step 2.
2. A sentence that explains `git clone` and names `main` must not be
   flagged. Pinned by the second sample test.
3. A tag pin (`git checkout "v${VERSION}"`) and a plain clone must not be
   flagged. Pinned by the second sample test.
4. An unknown branch that appears only in a `pull_request` filter must be
   reported with its event. The filter test collects every workflow and
   event before it asserts.
5. `AGENTS.md` differing from the approved wording by one character.
   Checked by the comparison in Task 1, step 5.

---

## Task 1. Branch policy in `AGENTS.md`, `CONTRIBUTING.md` and the CI triggers

**Files:**

- Modify: `tests/test_ci_guardrails.py`, between
  `test_container_build_publishes_only_from_main_and_version_tags` and
  `test_agents_documents_the_release_branch_exception`.
- Modify: `tests/test_documentation_guardrails.py`, after
  `test_contributing_names_primary_branch_and_start_gate`. Written here,
  committed in Task 2.
- Modify: `AGENTS.md:25-29` and `:889-892`, `CONTRIBUTING.md:13`,
  `.github/workflows/ci-cd.yml:5,7`.

**Interfaces:** produces, for Task 2,
`_branch_install_offenders(name: str, markdown: str, branches: set) -> list`
and `test_operator_docs_do_not_install_or_upgrade_from_a_branch` in
`tests/test_documentation_guardrails.py`.

- [ ] **Step 1: Write the two CI guardrails.**

```python
BRANCH_POLICY_HEADING = "## Repository Identity and Primary Branch"


def _branches_named_by_policy() -> set:
    """Ref-shaped names the AGENTS.md branch policy section puts in backticks."""
    section = AGENT_INSTRUCTIONS.read_text().split(BRANCH_POLICY_HEADING, 1)[1].split("\n## ", 1)[0]
    return {name for name in re.findall(r"`([^`\n]+)`", section) if re.fullmatch(r"[a-z][a-z0-9.-]*", name)}


def test_workflow_branch_filters_name_only_policy_branches():
    """CI triggers match the branch policy: no filter names a branch AGENTS.md does not (#546)."""
    named = _branches_named_by_policy()
    filters = {
        f"{path.name} {event}": set(_branch_filter(path, event))
        for path in (CI_WORKFLOW, COLLECTION_WORKFLOW, SECURITY_WORKFLOW, CONTAINER_WORKFLOW)
        for event in ("push", "pull_request")
    }
    assert any(filters.values()), "no workflow branch filter was found, so nothing was checked"

    unknown = {where: sorted(branches - named) for where, branches in filters.items() if branches - named}
    assert not unknown, f"workflow branch filters name branches the AGENTS.md branch policy does not: {unknown}"


def test_agents_documents_the_main_branch_rule():
    text = AGENT_INSTRUCTIONS.read_text()

    assert "`main` is the default branch and always points at the latest release" in text
    assert "`main` moves only by fast-forward to a release commit" in text
    assert "`main` is never force-pushed, rebased or deleted" in text
    assert "merged back into `ansible` with a merge commit" in text
    assert "Fast-forward `main` to that same commit as part of publishing" in text
```

- [ ] **Step 2: Write the documentation guardrail, its helpers and two
  sample tests.**

```python
OPERATOR_DOC_DIRS = ("docs/getting-started", "docs/operations", "docs/deployment")
_GIT_COMMAND = re.compile(r"\bgit\s+[a-z]")


def _operator_docs() -> list:
    return ["README.md"] + sorted(
        str(path.relative_to(REPO_ROOT)) for directory in OPERATOR_DOC_DIRS for path in (REPO_ROOT / directory).glob("*.md")
    )


def _policy_branch_names() -> set:
    """Ref-shaped names the AGENTS.md branch policy section puts in backticks."""
    names = re.findall(r"`([^`\n]+)`", _agents_section(r"repository identity"))
    return {name for name in names if re.fullmatch(r"[a-z][a-z0-9.-]*", name)}


def _command_texts(markdown: str):
    """Yield (line number, text) for fenced code lines and for inline code spans."""


def _branch_install_offenders(name: str, markdown: str, branches: set) -> list:
    """Lines that download a branch ref, and git commands that name a policy branch."""


def test_branch_install_guardrail_flags_fenced_and_inline_commands():
    sample = "\n".join(
        [
            "```bash",
            "wget https://github.com/tomazb/rh-acm-switchover/archive/refs/heads/main.zip",
            "git pull origin main",
            "```",
            "Then run `git checkout ansible` to follow development.",
        ]
    )

    offenders = _branch_install_offenders("sample.md", sample, {"main", "ansible"})

    assert [entry.split(" ", 1)[0] for entry in offenders] == ["sample.md:2", "sample.md:3", "sample.md:5"]


def test_branch_install_guardrail_accepts_tag_pins_and_prose():
    sample = "\n".join(
        [
            "A plain `git clone` checks out `main`, the latest release. Development is on `ansible`.",
            "```bash",
            "git clone https://github.com/tomazb/rh-acm-switchover.git",
            'git clone --branch "v${VERSION}" https://github.com/tomazb/rh-acm-switchover.git',
            "git fetch --tags origin",
            'git checkout "v${VERSION}"',
            "```",
        ]
    )

    assert _branch_install_offenders("sample.md", sample, {"main", "ansible"}) == []


def test_operator_docs_do_not_install_or_upgrade_from_a_branch():
    """Operators install a release: no branch archive, no git command that names a policy branch (#546)."""
    branches = _policy_branch_names()
    docs = _operator_docs()
    assert branches and INSTALL_DOC in docs, "the guardrail found no policy branch or no install guide to check"

    offenders = [entry for path in docs for entry in _branch_install_offenders(path, _read(path), branches)]
    assert not offenders, "\n".join(offenders)
```

  `_command_texts` toggles on lines whose stripped text starts with three
  backticks, yields fenced lines whole and, outside a fence, each
  `` `...` `` span. `_branch_install_offenders` returns one
  `"<name>:<line> <reason>: <text>"` entry per finding: any line of the
  document that contains `refs/heads/`, and any command text that matches
  `_GIT_COMMAND` and, split on whitespace, `/`, `:`, quotes and backticks,
  has a token in `branches`.

- [ ] **Step 3: Run the three guardrails on the unchanged base and keep
  the output.**

Run:

```bash
git diff --name-only origin/ansible -- . ':!tests' ':!docs/superpowers'
$PYTEST tests/test_ci_guardrails.py tests/test_documentation_guardrails.py -q \
  -k "branch_filters_name_only or main_branch_rule or branch_install or install_or_upgrade_from_a_branch"
```

Expected: the first command prints nothing. Three tests fail and the two
sample tests pass. The filter test names `ci-cd.yml push` and
`ci-cd.yml pull_request` with `['develop']`. The `main` rule test fails on
its first sentence. The documentation test names
`docs/getting-started/install.md:86` and `:483` and no other line.

- [ ] **Step 4: Apply the approved wording to `AGENTS.md`.** Replace lines
  25-29 with the first `markdown` block of the spec and lines 889-892 with
  the second, verbatim.

- [ ] **Step 5: Compare `AGENTS.md` with the approved wording.**

Run a short Python check that reads the two `markdown` fenced blocks from
the spec and the base `AGENTS.md` from `git show origin/ansible:AGENTS.md`,
replaces base lines 25-29 and 889-892 with the blocks, and compares the
result with the working `AGENTS.md`.

Expected: `AGENTS.md equals base with the two approved blocks: True`.

- [ ] **Step 6: `CONTRIBUTING.md:13`** becomes: "3. Branch from `ansible`,
  which is the primary development branch. `main` is the latest release and
  takes no pull requests:"

- [ ] **Step 7: `.github/workflows/ci-cd.yml:5,7`** both become
  `    branches: [ main, ansible, release-2.0 ]`.

- [ ] **Step 8: Run the CI guardrails.**

Run: `$PYTEST tests/test_ci_guardrails.py -q`
Expected: all pass, including the two new tests.

- [ ] **Step 9: Commit** `tests/test_ci_guardrails.py`, `AGENTS.md`,
  `CONTRIBUTING.md` and `.github/workflows/ci-cd.yml` as
  `docs(process): state that main follows releases (#546)`.

## Task 2. Operator documents install from a release

**Files:**

- Modify: `README.md:154-156`,
  `docs/getting-started/install.md:61-63`, `:85-88`, `:478-483`.
- Test: `tests/test_documentation_guardrails.py` (from Task 1).

**Interfaces:** consumes the guardrail and helpers from Task 1.

- [ ] **Step 1: `README.md`.** After the code block of "Option 1: From
  Source", add: "A plain clone checks out `main`, which is always the
  latest release. Development happens on the `ansible` branch; do not run
  a switchover from it. To install a chosen release, see the
  `[installation guide](docs/getting-started/install.md#installation-methods)`."

- [ ] **Step 2: `install.md`, under "Installation Methods".** Before
  Method 1, add: "`main` is the default branch and always points at the
  latest release, so a plain `git clone` installs the latest release.
  Development happens on the `ansible` branch; do not install from it. To
  install a chosen release, pick its version on the
  [Releases page](https://github.com/tomazb/rh-acm-switchover/releases) and
  clone its tag:" followed by the spec's pinned-clone block, verbatim.

- [ ] **Step 3: `install.md`, Method 2.** Replace lines 85-88 with the
  spec's Method 2 block, verbatim. The dependency lines stay.

- [ ] **Step 4: `install.md`, upgrade guide.** Before the code block add:
  "Read the [release notes](https://github.com/tomazb/rh-acm-switchover/releases)
  first. A release can contain breaking changes. If you installed from a
  release archive, download the new archive as in Method 2." Replace lines
  481-483 with the spec's upgrade block, verbatim. The dependency and
  verify lines stay.

- [ ] **Step 5: Run the documentation guardrails.**

Run: `$PYTEST tests/test_documentation_guardrails.py -q`
Expected: all pass, including the three new tests.

- [ ] **Step 6: Check the commands against the real repository.**

Run:

```bash
git ls-remote --exit-code --tags origin refs/tags/vX.Y.Z; echo "placeholder exit: $?"
git ls-remote --exit-code --tags origin refs/tags/v1.6.3 >/dev/null; echo "real tag exit: $?"
curl -fsSL https://github.com/tomazb/rh-acm-switchover/archive/refs/tags/v1.6.3.tar.gz | tar -tz | sed -n 1p
```

Expected: `placeholder exit: 2`, `real tag exit: 0`,
`rh-acm-switchover-1.6.3/`.

- [ ] **Step 7: Commit** `README.md`, `docs/getting-started/install.md` and
  `tests/test_documentation_guardrails.py` as
  `docs(install): install and upgrade from a release tag (#546)`.

## Task 3. Publishing procedure, changelog and final verification

**Files:**

- Modify: `docs/development/ci.md:76-96`, `CHANGELOG.md` (`[Unreleased]`,
  top of "Changed").

- [ ] **Step 1: `ci.md`, "Testing the Setup".** Replace lines 77-96:
  - An opening paragraph: `container-build.yml` runs on three triggers only
    (a push to `main`, a push of a `v*.*.*` tag, a manual run); no other
    branch push and no pull request runs it; every run publishes the tags
    it generates; to build without publishing, build locally as the
    `[container guide](../getting-started/container.md)` describes.
  - A subsection "### Publishing a Release": `main` always points at the
    latest release (link
    `../../AGENTS.md#repository-identity-and-primary-branch`); the release
    coordinator fast-forwards it before the tag, after the owner confirms
    the push; the `main` run is the only one with the `Test Container
    Image` job. Then three numbered steps holding the spec's P1, P2 and P3
    command blocks verbatim, with `RELEASE_BRANCH` and `VERSION` marked as
    the values of the release being published, and the spec's sentences on
    what stops the procedure and on a failed container run. A closing
    paragraph: the tag follows; the release branch is then merged back into
    `ansible` with a merge commit, and the spec's P5 check must succeed.
  - Superseded on 2026-12-06: review rounds 1 and 2 replaced the spec's
    draft P1, P2, P3 and P5 commands with the blocks now in `ci.md`, which
    is where they live. The spec no longer holds them, and they repeat
    only at releases on the newest release line.
  - Reconciled on 2026-12-24 during rebase onto `b9e92d43`: after `#545`,
    `#573`, and `#664`, `Test Container Image` runs on `main`, `v*.*.*`
    tags, and `workflow_dispatch` (not only `main`). `ci.md` reflects that
    current workflow behavior while keeping all `#545`/`#573`/`#664`
    publishing updates intact.
  - "### Test Full Pipeline (With Publishing)" keeps its heading. Item 1
    becomes "**Fast-forward `main` to a release commit**, as described in
    `[Publishing a Release](#publishing-a-release)`. Never push a test commit
    to `main`." Its code block is removed. Lines 97-118 stay as they are.

- [ ] **Step 2: Check that #545's lines are untouched.**

Run: `git diff -U0 origin/ansible -- docs/development/ci.md | grep '^@@'`
Expected: every old-side range lies within lines 77-96.

- [ ] **Step 3: `CHANGELOG.md`.** First entry under `[Unreleased]`,
  "Changed": `main` is now defined in `AGENTS.md` as the default branch that
  always points at the latest release and moves only by fast-forward at a
  release; `ansible` stays the development branch; `install.md` installs
  and upgrades from a release tag; `ci.md` holds the per-release procedure
  and no longer says to push a test commit to `main`; `ci-cd.yml` no longer
  names `develop`; three guardrails hold this. Ends with
  `Refs [#546](https://github.com/tomazb/rh-acm-switchover/issues/546).`

- [ ] **Step 4: Resolve every changed link.**

Run:

```bash
git diff origin/ansible -- README.md CONTRIBUTING.md CHANGELOG.md docs/getting-started/install.md docs/development/ci.md \
  | grep '^+' | grep -oE '\]\([^)]+\)' | sort -u
```

Expected: each relative target exists as a file, and each `#anchor` matches
a heading of its target. Check them one by one and record the result.

- [ ] **Step 5: Run the full verification.**

Run:

```bash
$PYTEST tests/test_ci_guardrails.py tests/test_documentation_guardrails.py -q
UVX="$HOME/.local/bin/uv run --quiet --with-requirements requirements-dev.txt"
$UVX black --check --line-length 120 tests/test_ci_guardrails.py tests/test_documentation_guardrails.py
$UVX isort --check-only --profile black --line-length 120 tests/test_ci_guardrails.py tests/test_documentation_guardrails.py
$UVX flake8 --select=E9,F63,F7,F82 tests/test_ci_guardrails.py tests/test_documentation_guardrails.py
git diff --check origin/ansible
git diff --name-only origin/ansible -- docs/ACM_SWITCHOVER_RUNBOOK.md .claude/skills completions get-pip.py container-bootstrap/get-pip.py ':(glob)**/*.lock'
```

Expected: all tests pass; black and isort report no change; flake8, the
whitespace check and the protected-file diff print nothing.

- [ ] **Step 6: Commit** `docs/development/ci.md` and `CHANGELOG.md` as
  `docs(ci): document the release fast-forward of main (#546)`.

- [ ] **Step 7: Stay current.** `git fetch origin`. If `origin/ansible`
  moved, rebase onto it and repeat step 5. Record the head SHA. Stop here:
  the review of the branch head is arranged by the orchestrator.
