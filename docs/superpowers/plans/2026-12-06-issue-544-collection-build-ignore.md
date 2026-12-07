# Collection archive contents implementation plan

> For agentic workers. Use Superpowers executing-plans to build the approved
> design task by task. Execution method: Native, in the design's thread.

**Goal**
Keep `tests/` and local output out of the built `tomazb.acm_switchover`
archive, and hold that with a content check and an installed-copy syntax
check in both collection lanes.

**Architecture**
`build_ignore` in `galaxy.yml` removes the paths. A standalone checker
compares an archive's member names with `git ls-files` and is called by a
new lane step. A second lane step installs the archive into a new directory
and parses every playbook from there, with the checkout off the collections
path.

**Tech stack**
`ansible-galaxy` (`ansible-core` 2.16 and 2.21), Python standard library
(`argparse`, `subprocess`, `tarfile`), git, pytest, GitHub Actions.

**Spec**
[Approved design](../specs/2026-12-06-issue-544-collection-build-ignore-design.md)

## Global constraints

- Base and merge base `5d47f42fbca2b61c1eb063fec9873777012d405b`.
- No edit to protected files or `AGENTS.md`. In `galaxy.yml` only the
  `build_ignore` block is added: `version` and `description` stay, and no
  license file is added.
- The checker and its tests use the standard library and git only. They run
  in the root lane, which has no `ansible-core`.
- Built archives and installed copies live in `mktemp -d` directories outside
  the repository and are never committed. Nothing is published or uploaded.
- Additions to `tests/test_ci_guardrails.py` and
  `tests/test_documentation_guardrails.py` are one contiguous block each. The
  `docs/development/testing.md` edit touches only surface 7 and the
  installed-archive sentence.
- Tests run through uv, one command at a time, never `-n auto`. Commits carry
  the repository's noreply identity, passed per command.
- No push, no pull request, no GitHub write.

Commands used below:

```bash
root()  { uv run --no-project --with-requirements requirements.txt \
            --with-requirements requirements-dev.txt "$@"; }
cur()   { uv run --no-project --python 3.12 --with 'ansible-core==2.21.*' "$@"; }
floor() { uv run --no-project --python 3.11 --with 'ansible-core==2.16.*' "$@"; }
```

## Review focus

Each line has its test in Task 1.

1. The archive argument is missing, or a glob matched several files: the
   checker exits non-zero and checks nothing.
2. The path is not a readable tar archive: exit 2 with one `error:` line, no
   traceback.
3. Member names carry a `./` prefix: they do not match and the check fails.
4. A symbolic link or other non-regular member: as first planned it counted as
   a file. After review it is a problem and never stands in for an expected
   file; see the checker's module docstring.
5. The checker is run from another directory, as at publish time: it still
   compares with the repository that holds the script.

## Task 1. Archive content checker

**Files**
- Create `scripts/release/check_collection_archive.py`
- Create `tests/test_collection_archive_check.py`

**Interfaces** (produced; Task 2's lane step and Task 4 consume the command)
- `COLLECTION_PATH = "ansible_collections/tomazb/acm_switchover"`
- `class ArchiveCheckError(Exception)`
- `expected_files(repo_root: Path) -> set[str]`: `git ls-files -z --
  COLLECTION_PATH` in `repo_root`, relative to the collection root, without
  `galaxy.yml` and anything under `tests/`, plus `MANIFEST.json` and
  `FILES.json`. Raises `ArchiveCheckError` when git fails or lists nothing.
- `archive_entries(archive: Path) -> list[tuple[str, bool]]`: member name and
  whether it is a directory, read without extracting. Raises
  `ArchiveCheckError` when the file is missing or not a tar archive.
- `find_problems(entries, expected: set[str]) -> list[str]`: lines `tests
  entry: PATH` (first path component `tests`, files and directories), then
  `unexpected: PATH`, then `missing: PATH`, each group sorted. A `tests`
  member is reported once, as a tests entry.
- `main(argv: list[str] | None = None) -> int`: exactly one positional
  `archive`. `0` and `collection archive ok: N files`; `1` with every
  problem line and `collection archive check failed: N problems`; `2` with
  `error: MESSAGE` on stderr for an `ArchiveCheckError`. The repository is
  `Path(__file__).resolve().parents[2]`, never the working directory.
- Command: `python scripts/release/check_collection_archive.py ARCHIVE`

Steps

- [ ] Write the tests. Archives are written with `tarfile` in `tmp_path`,
  named from `expected_files(REPO_ROOT)`. Import with `from scripts.release
  import check_collection_archive`.
  - `test_archive_with_exactly_the_tracked_files_passes`: no problems.
  - `test_file_under_tests_is_reported_as_a_tests_entry`: adding
    `tests/unit/test_x.py` gives exactly `["tests entry: tests/unit/test_x.py"]`.
  - `test_empty_tests_directory_is_reported`: a directory member `tests`
    gives `["tests entry: tests"]`.
  - `test_untracked_file_is_reported_as_unexpected`: `.venv/x`.
  - `test_missing_rbac_bootstrap_file_is_reported`: dropping
    `roles/rbac_bootstrap/files/scripts/generate-sa-kubeconfig.sh` gives
    `["missing: roles/rbac_bootstrap/files/scripts/generate-sa-kubeconfig.sh"]`.
  - `test_galaxy_yml_in_the_archive_is_unexpected`.
  - `test_nested_tests_directory_is_judged_by_the_tracked_list_only`:
    `find_problems([("roles/x/tests/a.yml", False)], {"roles/x/tests/a.yml"})`
    is empty.
  - `test_symlink_member_counts_as_a_file`: a symlink `plugins/link` is
    `unexpected`. Superseded after review: a link is never a file. The test
    is now `test_symbolic_link_at_an_unexpected_path_is_reported`, which
    expects `not a regular file: plugins/link (symbolic link)`.
  - `test_dot_slash_member_names_do_not_match`: every name prefixed `./`
    yields problems.
  - `test_expected_files_hold_runtime_assets_and_nothing_under_tests`:
    contains `meta/runtime.yml`, `README.md`, `MANIFEST.json`, `FILES.json`
    and `roles/rbac_bootstrap/files/scripts/generate-sa-kubeconfig.sh`; no
    `galaxy.yml`; nothing starting with `tests/`.
  - `test_expected_files_fail_outside_a_git_repository` and
    `test_expected_files_fail_when_nothing_is_tracked` (`git init` in
    `tmp_path`): both raise `ArchiveCheckError`.
  - `test_main_passes_for_an_archive_of_the_tracked_files`: returns `0`,
    stdout is `collection archive ok: N files` with `N == len(expected)`.
  - `test_main_names_every_problem_and_exits_1`: one tests file, one extra,
    one missing; all three lines and the count `3` are printed.
  - `test_main_fails_for_a_missing_archive` and
    `test_main_fails_for_a_file_that_is_not_an_archive`: return `2`, stderr
    starts with `error:`.
  - `test_main_requires_exactly_one_archive`: no path and two paths both
    raise `SystemExit` with code `2`.
  - `test_script_runs_from_another_directory`: `subprocess.run([sys.executable,
    SCRIPT, archive], cwd=tmp_path)` returns `0`.
- [ ] Run `root python -m pytest tests/test_collection_archive_check.py -q -p
  no:cacheprovider`. Expected: collection error, `cannot import name
  'check_collection_archive'`.
- [ ] Write the checker to the interfaces above.
- [ ] Run the same command. Expected: `18 passed`.
- [ ] Run `root black --check --line-length 120`, `root isort --check-only
  --profile black --line-length 120` and `root flake8 --max-line-length=120`
  on both files. Expected: no output from flake8, "would be left unchanged".
- [ ] Commit: `feat(release): check a collection archive against the tracked
  file list (#544)`.

## Task 2. `build_ignore` and the two lane steps

**Files**
- Modify `ansible_collections/tomazb/acm_switchover/galaxy.yml`
- Modify `.github/workflows/ansible-collection-foundation.yml`
- Modify `tests/test_ci_guardrails.py`, one block after
  `test_collection_ci_covers_every_shipped_playbook_and_runtime_tests`

**Interfaces**
- Consumes: Task 1's command.
- Produces, in `tests/test_ci_guardrails.py`, over the list returned by
  `_foundation_run_scripts()`:
  - `_archive_check_follows_build(scripts: list) -> bool`: a script executes
    `ansible-galaxy collection build`, and the same or a later script
    executes `python scripts/release/check_collection_archive.py` on a
    `tomazb-acm_switchover-*.tar.gz` path.
  - `_syntax_check_loop_roots(script: str) -> set`: for every loop over
    `<root>ansible_collections/tomazb/acm_switchover/playbooks/*.yml` whose
    body runs `ansible-playbook "$var" ... --syntax-check`, the text of
    `<root>`. The checkout loop has the root `""`.
  - `_installed_archive_syntax_check(scripts: list) -> bool`: one script,
    after the build, runs `ansible-galaxy collection install` of the archive
    with `-p "${VAR}"`, exports `ANSIBLE_COLLECTIONS_PATH` starting with
    `${VAR}:` and naming neither `GITHUB_WORKSPACE` nor `PWD`, and then
    loops with the root `"${VAR}"/`.

Steps

- [ ] Add the three helpers and four tests:
  - `test_archive_step_detection_ignores_non_executed_text`: synthetic
    scripts. Not accepted: the checker echoed or commented; the checker in a
    step before the build; the install commented out; a collections path
    containing `${GITHUB_WORKSPACE}`; an installed loop without the install;
    a script with only the installed loop has no `""` root. Accepted: the
    design's two steps verbatim.
  - `test_collection_ci_checks_the_built_archive_contents`
  - `test_collection_ci_syntax_checks_playbooks_from_the_installed_archive`
  - `test_collection_ci_still_syntax_checks_playbooks_in_the_checkout`: some
    script has the root `""`.
- [ ] Run `root python -m pytest tests/test_ci_guardrails.py -q -p
  no:cacheprovider`. Expected: the second and third test fail. The first and
  fourth pass: the checkout loop exists at the base, and the first test is
  what shows the fourth's detector can fail.
- [ ] Build from the unchanged `galaxy.yml` and run the checker:
  `dist="$(mktemp -d)"; (cd ansible_collections/tomazb/acm_switchover && cur
  ansible-galaxy collection build --output-path "$dist"); python3
  scripts/release/check_collection_archive.py "$dist"/tomazb-acm_switchover-*.tar.gz`.
  Expected: exit `1`, 200 `tests entry:` lines (178 files, 22 directories).
- [ ] Append the design's `build_ignore` block to `galaxy.yml` and its two
  steps to the workflow, both verbatim from "Changes in detail".
- [ ] Run the guardrail command again. Expected: all pass.
- [ ] Repeat the build and check in a new `dist`. Expected: exit `0`,
  `collection archive ok: 198 files`.
- [ ] Commit: `build(collection): keep tests and local output out of the
  archive (#544)`.

## Task 3. Documents and the documentation guardrail

**Files**
- Modify `tests/test_documentation_guardrails.py`: add
  `"scripts/release/check_collection_archive.py"` to
  `COLLECTION_VERIFICATION_TOKENS`
- Modify `docs/development/testing.md`
- Modify `ansible_collections/tomazb/acm_switchover/docs/compatibility.md`
- Modify `ansible_collections/tomazb/acm_switchover/docs/distribution.md`
- Modify `CHANGELOG.md`

Steps

- [ ] Add the token. Run `root python -m pytest
  tests/test_documentation_guardrails.py -q -p no:cacheprovider`. Expected:
  `test_testing_guide_covers_every_collection_verification_surface` fails.
- [ ] `docs/development/testing.md`: the surface 7 table row and the `# 7.`
  command block become build, content check and installed-copy syntax
  check; the block keeps `ansible-galaxy collection build` and builds into
  `mktemp -d`. The sentence that says installed-archive testing is not part
  of the workflow now says what is: a syntax check from an installed copy,
  nothing executed.
- [ ] `docs/compatibility.md`: add both checks to the "Each lane runs"
  sentence and to step 6 of "Local validation".
- [ ] `docs/distribution.md`: new "Archive contents" section. What ships;
  that `tests/` and the three default output directories do not; that the
  archive is compared with git's tracked list; the check command; build from
  a clean checkout.
- [ ] `CHANGELOG.md`, `[Unreleased]`, "Changed": one entry.
- [ ] Run the documentation guardrail command, then `root python -m pytest
  tests/test_ci_guardrails.py -q -p no:cacheprovider`, then the collection
  files with the current lane: `ANSIBLE_COLLECTIONS_PATH="$PWD:$HOME/.ansible/collections"
  PYTHONPATH=. cur --with pytest --with pyyaml --with 'kubernetes>=28.0.0'
  python -m pytest
  ansible_collections/tomazb/acm_switchover/tests/unit/test_collection_metadata.py
  ansible_collections/tomazb/acm_switchover/tests/unit/test_compatibility_contract.py
  -q -p no:cacheprovider`. Expected: all pass (21 in the collection files).
- [ ] Commit: `docs(collection): describe the archive contents and its
  checks (#544)`.

## Task 4. Verify the candidate

- [ ] Root lane: `root python -m pytest tests/test_collection_archive_check.py
  tests/test_ci_guardrails.py tests/test_documentation_guardrails.py
  tests/test_ci_hardening_guardrails.py -q -p no:cacheprovider`. Expected:
  all pass.
- [ ] Current lane, then floor lane, one after the other: dependency install
  from `requirements.yml`, build into a new directory, checker (`198
  files`), install with `ANSIBLE_COLLECTIONS_PATH="$installed:$HOME/.ansible/collections"`,
  syntax check of all eight installed playbooks from inside `$installed`
  (eight exit codes of `0`), and the two collection test files.
- [ ] In a copy of the tracked collection outside the repository, three
  builds, each checked against this repository: `tests` line removed (exit
  `1`, 200 tests entries); `roles/rbac_bootstrap/files` added to
  `build_ignore` (exit `1`, 9 `missing:` lines); an untracked `.venv/x`
  (exit `1`, `unexpected: .venv/x`).
- [ ] Formatting gates on the four changed Python files, as in Task 1.
- [ ] `git diff origin/ansible -- docs/ACM_SWITCHOVER_RUNBOOK.md
  .claude/skills completions get-pip.py AGENTS.md '*.lock'` prints nothing;
  `git diff --check origin/ansible` prints nothing.
- [ ] `git fetch origin`. If `origin/ansible` moved, rebase and re-run the
  root-lane command and the build and check. If PR #531 has merged, run its
  sanity gate once.
- [ ] Builder simplification review of the diff. Stop before any push; the
  orchestrator arranges the pre-creation review.
