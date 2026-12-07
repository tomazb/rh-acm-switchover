# Keep tests out of the built collection archive

Approved by the operator on 2026-12-06.
Governing issue [#544](https://github.com/tomazb/rh-acm-switchover/issues/544).

## Scope

Decide what the `tomazb.acm_switchover` archive contains before the first
Galaxy publish (2.0.0), add a check that holds it there, and add the
install-and-syntax-check step from the issue's acceptance list.

Branch `fix/544-collection-build-ignore`. Head, base and merge base are
`5d47f42fbca2b61c1eb063fec9873777012d405b` (`origin/ansible`, fetched
2026-12-06). The tree was clean and the protected-file diff is empty. The
design phase added only this document.

Out of scope: `playbooks/argocd_manage_test.yml` (#564), publishing (#419),
the sanity gate (#426, PR #531) and the release static gates.

## Intent and why

A published Galaxy version cannot be replaced, so 2.0.0 keeps whatever its
archive holds. `galaxy.yml` has no `build_ignore`, so today that is the whole
collection directory. Both lanes (`ansible-core` 2.21.7 and 2.16) build the
same contents from a clean copy:

| Entry | Files | Bytes |
| --- | ---: | ---: |
| `tests/` | 178 | 2,423,631 |
| `plugins/` | 51 | 680,062 |
| `roles/` | 122 | 629,742 |
| `docs/` | 7 | 130,754 |
| `playbooks/` | 8 | 52,851 |
| `examples/` | 2 | 2,437 |
| `meta/` | 1 | 260 |
| `README.md`, `bindep.txt`, `execution-environment.yml`, `requirements.txt`, `requirements.yml` | 5 | 8,901 |
| `MANIFEST.json`, `FILES.json` (generated) | 2 | 93,246 |
| Total (820 KB compressed) | 376 | 4,021,884 |

Tests are 47% of the files and 60% of the bytes, and they cannot run from an
installed collection. Shipping them publishes fixtures and fake API servers
as if they were product. The repository already keeps tests out of its other
two artifacts (`tests/ export-ignore` in `.gitattributes`, `tests/` in
`.containerignore`).

A clean checkout ships nothing else it should not: no dot entries, caches or
bytecode. A used working tree does. `ansible-galaxy` does not read
`.gitignore`, and in a seeded scratch copy it packed `.state/`, `artifacts/`,
`kubeconfigs/`, `.venv/`, `.pytest_cache/` and a stray `notes.orig`. The
first three are the collection's own default output paths, resolved against
`$PWD`, and `kubeconfigs/` holds generated service-account credentials. The
publish is a manual step in #419, so a hand build from such a directory would
publish them.

## Goals, non-goals, anti-goals

Goals:

- The archive is exactly the tracked collection files outside `tests/` plus
  the two generated manifests: 198 files, 339 KB compressed.
- A check fails on a `tests` entry, on a file git does not track, and on a
  tracked file that is missing. It runs on both lanes for every pull request
  and push, and as one command on any archive, including the one about to be
  published.
- Each lane installs the archive and parses every playbook from the installed
  copy, with the checkout off the collections path.

Non-goals: moving `argocd_manage_test.yml` (#564); a publish workflow (#419);
changing the release static gates (PR #531 is editing that file); running
more than a syntax check from the installed copy; decision 5's findings.

Anti-goals: dropping a run-time file (`roles/rbac_bootstrap/files/`, 9 files,
must ship); a check that passes without looking (unmatched glob, empty
listing, a skip when git is missing); a deny-list that grows with every new
kind of local file; a check that fails a contributor's ordinary pytest run
because of an untracked file.

## Constraints

- `build_ignore` (since 2.10) and `manifest` (since 2.14, needs the `distlib`
  package) are mutually exclusive.
- `build_ignore` patterns are `fnmatch` patterns matched against the path
  relative to the collection root, so `tests` matches only the top-level
  directory (`ansible-core` 2.21.7, `_build_files_manifest_walk`).
- `galaxy.yml` is a version surface. The `version` line is not touched.
- Root CI jobs have no `ansible-core`, so the checker and its tests use only
  the standard library and git.
- `tests/test_ci_guardrails.py` and `tests/test_documentation_guardrails.py`
  pin the workflow and `docs/development/testing.md`.
- PR #531 also edits `docs/development/testing.md`. Whichever merges second
  rebases.
- No protected file and no `AGENTS.md` edit is needed. This is
  collection-only packaging: no parity status and no RBAC asset changes.

## Findings, and corrections to the issue

- Nothing at run time reads `tests/`. Plugins, roles, playbooks and examples
  mention it only in comments. Roles read `role_path/../<role>/tasks/` and
  `role_path/files/`.
- "38 files reach outside the collection": I count 37 of 138 Python files (34
  use `parents[k]` above the collection root, 3 reach the repository root
  another way). None imports `lib`, `modules` or the root `tests` directly.
- "Keep ... the requirements files" is incomplete. `README.md` is named in
  `galaxy.yml`, `ansible-builder` 3.2.0 reads `requirements.txt` and
  `bindep.txt` from an installed collection's root, and
  `execution-environment.yml` is the documented build input. All stay.
- The clean install needs `kubernetes.core` on the collections path.
  `argocd_resume.yml` calls `kubernetes.core.k8s_info` in the play and fails
  `--syntax-check` with exit 4 without it. `ansible-galaxy collection install
  <archive> -p <new dir>` does not copy a dependency that is already
  installed elsewhere.
- By the same rule, that command installs nothing when another directory on
  the collections path already holds the same version of
  `tomazb.acm_switchover`. It prints "Nothing to do. All requested collections
  are already installed." and exits 0; the new directory stays empty, so the
  glob of the syntax-check loop matches no playbook. Reproduced offline on
  ansible-core 2.16.20 and 2.21.7. At the owner's request on the pull request
  (2026-12-07), the install carries `--force`. With it the command installs the
  archive also in that case, leaves the other directory as it is, and uses the
  `kubernetes.core` already installed ("already installed, skipping").
- The installed syntax check is weak by itself. Five of eight playbooks load
  roles with `include_role`, which a syntax check does not open (`discovery.yml`,
  `preflight.yml` and `rbac_bootstrap.yml` use a static `roles:` list):
  `switchover.yml` still passes with `roles/activation` deleted. The content
  check is what proves the files are there.
- `ansible-test sanity` is unaffected: it reads the source tree, and PR #531
  stages `git ls-files` output, not a built archive. Nothing runs
  `ansible-test units`.
- PR #541's "matched their packaged copies byte for byte" is not a repository
  check. No test, script or workflow opens a built archive; it was a manual
  comparison, and after this change the archive has no test copies to
  compare. `test_packaged_rbac_manifests_match_repo_assets` compares two
  checkout directories and is unaffected.
- `docs/development/testing.md` says installed-archive testing is not part of
  the lane. This change makes that sentence wrong, so it is corrected.

## Approaches

1. **`build_ignore` in `galaxy.yml` (recommended).** One line removes
   `tests/` on both lanes with no new dependency. It is a deny-list, so a new
   kind of stray file ships unless someone lists it; the content check covers
   that.
2. **`manifest` directives.** An allow-list by file type that also drops dot
   entries. Every build environment needs `distlib`; the lanes do not install
   it, and the build fails without it. The default directives still ship all
   178 test files and drop 12 files this collection needs, among them
   `roles/rbac_bootstrap/files/scripts/generate-sa-kubeconfig.sh`, all seven
   `docs/*.md` and `requirements.yml`. A hand-written directive list is
   required, and a missing line silently drops a run-time file.
3. **Move the tests out of the collection directory.** 178 files move, 23
   files outside the tests refer to the path 192 times, and `ansible-test`
   needs `tests/sanity/` inside the collection (PR #531 adds it), so
   `build_ignore` would still be required.

Approach 1 is the smallest change that works on both lanes. The content
check gives it the allow-list property of approach 2, derived from git
instead of written by hand.

The cost: shipping tests is the common default. `ansible-galaxy` packs them
and the default manifest directives include `tests/**`, so that a hub or a
packager can run `ansible-test` on the archive. That does not work here: the
tests run under pytest from the repository root, and the collection has no
`ansible-test` unit or integration targets. A reader who has only the archive
finds the tests in the repository at the release tag.

## Decisions for the operator

Decided by the operator on 2026-12-06, all five as recommended:

1. All of `tests/` stays out of the archive, including `tests/sanity/` once
   PR #531 adds it.
2. `build_ignore` also lists `.state`, `artifacts` and `kubeconfigs`.
3. The installed-copy syntax check is a standing step in both lanes.
4. #419's publish step names the check. The orchestrator edits #419.
5. The license text, the `galaxy.yml` description and the missing collection
   changelog stay out of this change. The orchestrator files one new 2.0
   issue for the license and the description.

The questions as they were put, with the reasoning:

1. **Does `tests/sanity/` ship once PR #531 adds it?** Recommended: no, all
   of `tests/` stays out. `galaxy-importer` 0.4.45 runs no sanity tests by
   default and logs a warning for every `tests/sanity/ignore-*.txt` it finds.
   In `ansible/galaxy_ng` (`master`, read 2026-12-06) the community profile
   (`profiles/community/galaxy-importer/galaxy-importer.cfg`) turns sanity
   and lint off. The hosted Automation Hub configuration
   (`openshift/clowder/clowd-app.yaml`) turns sanity on, with
   `validate-modules` skipped and `--failure-ok`, so it cannot fail an
   import. Of the 29 entries in PR #531's ignore file, 24 are
   `validate-modules` and 5 are `yamllint`. Leaving the file out costs at
   most five logged findings on a hub that runs sanity. Shipping it means
   listing each `tests/` subdirectory in `build_ignore` and a warning on
   every import. I could not observe what galaxy.ansible.com has deployed;
   the first import log will show it.
2. **Also ignore the three default output directories?** Recommended: yes,
   `.state`, `artifacts` and `kubeconfigs`. Three lines protect a hand build
   even when nobody runs the check. The names follow role defaults and can go
   stale; the check still catches the files then. The alternative is `tests`
   alone.
3. **Installed-copy syntax check: standing lane step, or one-time evidence in
   the PR?** Recommended: a standing step. It took 4 seconds per lane here
   and is the only place anything runs from an installed copy.
4. **Should #419's publish step name the check?** Recommended: yes, because
   the check protects the published file only if it is run on that file.
   Proposed comment for #419, not posted: "Build the collection in a fresh
   checkout of the release tag, where `git status --porcelain --ignored --
   ansible_collections/tomazb/acm_switchover` prints nothing. Run `python
   scripts/release/check_collection_archive.py <archive>` on the result and
   upload that same file."
5. **Three more things are frozen by the first publish and are outside this
   slice.** The archive has no license text (`galaxy.yml` says `license:
   [MIT]`; the text is only at the repository root). The `galaxy.yml`
   description still reads "Ansible Collection foundation for ...". The
   collection has no changelog file, which a default importer reports as a
   warning. Recommended: one new 2.0 issue for the license and the
   description. Not filed.

## Changes in detail

**1. `ansible_collections/tomazb/acm_switchover/galaxy.yml`.** Append after
`repository:`.

```yaml
build_ignore:
  # Tests run from a repository checkout only. They are not part of the
  # published collection.
  - tests
  # Default output directories of the collection's own playbooks when they
  # are run from this directory.
  - .state
  - artifacts
  - kubeconfigs
```

**2. New `scripts/release/check_collection_archive.py ARCHIVE`** (exactly one
path).

- Expected: `git ls-files -- ansible_collections/tomazb/acm_switchover` in
  the repository that holds the script, relative to the collection root,
  without `galaxy.yml` and without anything under `tests/`, plus
  `MANIFEST.json` and `FILES.json`.
- Actual: the archive's member names, read without extracting. As first
  designed, every member that is not a directory counted as a file. Review
  rounds 1 and 2 tightened this: a link, FIFO or device member is a problem and
  never stands in for an expected file, a directory member must hold an
  expected file, names must be canonical and unique, and the tar must end in
  its zero end blocks with nothing after them. The module docstring of
  `scripts/release/check_collection_archive.py` is the current description.
- Exit 1 and print each path when a member's first path component is `tests`
  (files and directories), when a file is unexpected, or when an expected
  file is missing. Exit 0 with one line giving the file count.
- Anything else is a failure, never a skip: no git, an unreadable archive, an
  empty tracked list, a wrong argument count.

It is a script, not a pytest case, so that it can check a given file and so
that an untracked file does not fail a contributor's test run. It is not
inline workflow shell because the comparison needs tests.

**3. `.github/workflows/ansible-collection-foundation.yml`.** Two steps after
"Build collection archive":

```yaml
      - name: Check collection archive contents
        run: |
          python scripts/release/check_collection_archive.py "${RUNNER_TEMP}"/dist/tomazb-acm_switchover-*.tar.gz
      - name: Syntax check playbooks from the installed archive
        run: |
          installed="$(mktemp -d)"
          # The checkout is not on this path. kubernetes.core comes from the
          # lane's dependency install; argocd_resume.yml does not parse without it.
          export ANSIBLE_COLLECTIONS_PATH="${installed}:${HOME}/.ansible/collections"
          ansible-galaxy collection install --force "${RUNNER_TEMP}"/dist/tomazb-acm_switchover-*.tar.gz -p "${installed}"
          cd "${installed}"
          status=0
          for playbook in "${installed}"/ansible_collections/tomazb/acm_switchover/playbooks/*.yml; do
            echo "== ${playbook}"
            ansible-playbook "${playbook}" --syntax-check || status=1
          done
          if [ "${status}" -ne 0 ]; then
            echo "::error::playbook syntax check failed on the installed archive"
            exit 1
          fi
```

**4. Tests.**

- New `tests/test_collection_archive_check.py` (root lane, no Ansible), with
  archives built by `tarfile` in `tmp_path`. A matching archive passes. Each
  of these fails and is named: a file under `tests/`, an empty `tests`
  directory, an untracked file, a missing file under
  `roles/rbac_bootstrap/files/`, `galaxy.yml` in the archive, a missing
  archive. One case reads the real tracked list and asserts it holds
  `meta/runtime.yml` and
  `roles/rbac_bootstrap/files/scripts/generate-sa-kubeconfig.sh` and nothing
  under `tests/`.
- `tests/test_ci_guardrails.py`: the foundation job's executed shell runs the
  checker in a step after the build. It also runs `ansible-galaxy collection
  install ... -p` and then a `--syntax-check` loop over the installed
  playbooks, in a script whose `ANSIBLE_COLLECTIONS_PATH` does not contain
  `GITHUB_WORKSPACE`. The existing loop pattern also matches the installed
  loop, so the checkout loop and the installed loop must each be required.
- `tests/test_documentation_guardrails.py`: add the checker path to
  `COLLECTION_VERIFICATION_TOKENS`.

**5. Documents.**

- `docs/development/testing.md`: surface 7 becomes build, content check and
  installed-copy syntax check, in the table and the command block. Correct
  the installed-archive sentence.
- `ansible_collections/tomazb/acm_switchover/docs/compatibility.md`: the
  "Each lane runs" sentence and step 6 of "Local validation".
- `ansible_collections/tomazb/acm_switchover/docs/distribution.md`: a short
  "Archive contents" section: what ships, that tests and local output do
  not, and how to check an archive.
- `CHANGELOG.md`, `[Unreleased]`, "Changed".

Ten files, two of them new, about 300 lines, a third of it tests.

## Testing and verification

Local, through uv:

```bash
# Everything after the definition of `ac` is one `&&` chain: the first command that fails ends
# the block, and its status is the block's.
# Repeat the block with --python 3.11 and 'ansible-core==2.16.*' in `ac` and in the last command.
ac() { uv run --no-project --python 3.12 --with 'ansible-core==2.21.*' "$@"; }
dist="$(mktemp -d)" && installed="$(mktemp -d)" &&

# Root lane: checker tests and guardrails (the guardrails need requirements-dev.txt)
uv run --no-project --with-requirements requirements.txt \
  --with-requirements requirements-dev.txt python -m pytest \
  tests/test_collection_archive_check.py tests/test_ci_guardrails.py \
  tests/test_documentation_guardrails.py -q &&

# Collection lane: build outside the repository, check, install, syntax check.
ac ansible-galaxy collection install -r ansible_collections/tomazb/acm_switchover/requirements.yml &&
(cd ansible_collections/tomazb/acm_switchover && ac ansible-galaxy collection build --output-path "$dist") &&
python3 scripts/release/check_collection_archive.py "$dist"/tomazb-acm_switchover-*.tar.gz &&
(export ANSIBLE_COLLECTIONS_PATH="$installed:$HOME/.ansible/collections" &&
 ac ansible-galaxy collection install --force "$dist"/tomazb-acm_switchover-*.tar.gz -p "$installed" || exit
 cd "$installed" && for p in ansible_collections/tomazb/acm_switchover/playbooks/*.yml; do
   ac ansible-playbook "$p" --syntax-check || exit; done) &&

# Collection tests that read galaxy.yml, the workflow and compatibility.md
ANSIBLE_COLLECTIONS_PATH="$PWD:$HOME/.ansible/collections" PYTHONPATH=. \
  uv run --no-project --python 3.12 --with 'ansible-core==2.21.*' --with pytest --with pyyaml \
  --with 'kubernetes>=28.0.0' python -m pytest \
  ansible_collections/tomazb/acm_switchover/tests/unit/test_collection_metadata.py \
  ansible_collections/tomazb/acm_switchover/tests/unit/test_compatibility_contract.py -q
```

Show that the check can fail. In a copy outside the repository, build three
times and record the checker's output in the PR: with the `tests` line
removed (178 files named), with `roles/rbac_bootstrap/files` added to
`build_ignore` (9 files missing), and with an untracked `.venv/x` present
(named as unexpected). A throwaway prototype of the comparison gave these
results while this design was written. At the base commit the two guardrail
files pass (150 tests) and the two collection files pass (21 tests).

The whole collection unit, integration and scenario lanes and the root suite
come from exact-head CI on the PR. The change edits no role, plugin, playbook
or test input, and the integration lane takes about 40 minutes on a shared
host. Formatting gates run on the edited Python files. The base-relative
protected-file diff must be empty, and the PR needs the pre-creation review
that `AGENTS.md` requires.

Acceptance, mapped. No `tests/` entries, kept that way: the content step on
both lanes, which #419 requires green on the release commit. Install and
syntax check from the installed copy: the second step. `ansible-test sanity`
unaffected: it reads the source tree; if PR #531 has merged, run its gate
once to confirm.

## Left to the builder

- The checker's internal structure and messages, and how the tests load it
  (`scripts/release/run_static_gates.py` is the nearest precedent).
- The exact shape of the guardrail assertions, within the properties above.
- The wording of the document and changelog edits.
