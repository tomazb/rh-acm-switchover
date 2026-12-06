# Operator documentation examples the CLI parser rejects

Approved by the operator on 2026-12-06.
Governing issue [#543](https://github.com/tomazb/rh-acm-switchover/issues/543).

## Scope

`README.md`, `docs/getting-started/` and `docs/operations/` show Python CLI
commands that `acm_switchover.py` rejects in its argument parser, before it
reads a kubeconfig. This slice fixes those examples, settles whether
`--decommission` needs `--method` and `--old-hub-action`, and adds a guardrail
test that runs every documented example through the parser.

Branch `fix/543-doc-examples-parse` starts at head, base and merge base
`5d47f42fbca2b61c1eb063fec9873777012d405b` (`origin/ansible`, fetched
2026-12-06) from a clean tree. `docs/ACM_SWITCHOVER_RUNBOOK.md`,
`.claude/skills/**`, `completions/`, `get-pip.py` and `*.lock` are read and
never edited; their base-relative diff stays empty.

## Findings at the base commit

Every fenced example in the five in-scope files was run through
`acm_switchover.parse_args()` and nothing else. Numbers are the line where the
command starts.

| File | Pass | Fail |
| --- | --- | --- |
| `README.md` | 168, 175, 185, 197, 218, 232, 263, 267, 271 | 163, 246 |
| `docs/getting-started/install.md` | 79, 111, 255, 473, 490; container 377 | 286, 539 |
| `docs/getting-started/container.md` | 259; container 47, 50, 94, 107, 121, 134, 149, 164, 178, 203, 221, 236, 242, 377, 401, 413, 439 | none |
| `docs/operations/quickref.md` | 42, 63, 71, 85, 93, 129, 135, 141, 161, 246†, 249, 482; container 386, 392, 405, 419, 434, 488 | 36, 106, 111, 155, 243 |
| `docs/operations/usage.md` | 66, 94, 189, 300, 312, 625, 688†, 956†, 1036, 1059, 1087, 1150, 1173, 1179, 1185, 1486, 1581 | 10, 1214, 1398, 1478, 1607, 1703, 1714, 1727 |

† Abbreviated with `...`; passes once `...` is read as the base switchover
arguments.

85 examples reach the parser: 59 direct (`python acm_switchover.py`), 2 through
the installed alias `acm-switchover`, 24 through `podman run … acm-switchover`.
68 pass and 17 fail; all 17 are direct. Seven more container lines override
`--entrypoint` and carry no CLI arguments (`container.md` 251, 266, 359, 428;
`quickref.md` 500, 507, 516). Three YAML manifests carry `args:`
(`container.md:286`, `:330`; `install.md:400`) and pass in the existing test.

| Failing example | Lines | Parser reports missing |
| --- | --- | --- |
| `--validate-only` | `README.md:163`; `install.md:286`, `:539`; `quickref.md:36`, `:243`; `usage.md:1478`, `:1703` | `--method`, `--old-hub-action` |
| `--validate-only --method passive` | `usage.md:10` | `--old-hub-action` |
| switchover with `--state-file` | `quickref.md:155`; `usage.md:1607` | both |
| production script, dry-run and execute | `usage.md:1714`, `:1727` | `--method`, once `$OLD_HUB_ACTION` is read as its assigned value |
| `--decommission` | `README.md:246`; `quickref.md:106`, `:111`; `usage.md:1214`, `:1398` | both |

Corrections to the issue:

- Eight failing examples are not in its table: `quickref.md:155`, `:243` and
  `usage.md:1398`, `:1478`, `:1607`, `:1703`, `:1714`, `:1727`. The last three
  are one script that stops at its first command.
- Of the rows marked "to check", `quickref.md:107` and `:112` fail;
  `container.md:167` passes because it already carries both flags.
- So "every document shows `--decommission --primary-context <hub>`" is wrong.
  `container.md:164` and the parser's own `--help` epilog
  (`acm_switchover.py:131-132`) add `--method passive --old-hub-action none`.
- The decommission rule is also pinned by a test,
  `tests/test_main.py::TestArgParsing::test_required_args_still_apply_to_decommission`.
- Container examples are guarded already by
  `test_container_docs_state_dirs_and_cli_examples_are_valid` (#469, #470).
  Nothing guards the direct form.

Protected files, read only: the failing `--validate-only` line is also at
`docs/ACM_SWITCHOVER_RUNBOOK.md:292` and
`.claude/skills/operations/preflight-validation.skill.md:128`. Neither file
shows `--decommission` as a CLI command. `completions/acm_switchover.py` is a
flat option list with no per-mode required logic.

What the two flags do in a `--decommission` run:

- Nothing. `run_decommission` (`acm_switchover.py:1127-1177`) reads
  `skip_rbac_validation`, `non_interactive` and `dry_run`. The only other
  reader is the report writer, which copies both values into `operation` in
  `decommission-report.json` (`lib/report_artifacts.py:140-141`).
- Both flags became required for every invocation on 2025-11-27 (`508df661`,
  `09aa786d`), to make the operator choose what happens to the old hub "after
  switchover". `--argocd-resume-only`, `--setup` and `--restore-only` were
  exempted later (`9c8b9628`, `31d8a03e`, `de7dbd8b`). `bd70a6c0` (PR43 item
  R2-L4) moved the check into `_missing_parse_required_args` as a
  behaviour-preserving refactor and added the test that pins it. No commit,
  specification or issue records a decision that decommission needs the flags.
- The rest of the tool treats decommission as standalone:
  `lib/validation.py:511-514` and `:540-544`, and the message a completed
  switchover prints, "Optionally decommission old hub with: --decommission"
  (`lib/constants.py:37`).
- The collection's `playbooks/decommission.yml` requires the primary kubeconfig
  and context plus `acm_switchover_decommission.confirmed` (or `dry_run`). It
  reads neither `acm_switchover_operation.method` nor `old_hub_action`.

For `--validate-only` both flags matter: they select the passive-sync and RBAC
checks (`acm_switchover.py:737-746`). Those examples are wrong, not the parser.

## Intent and why

These are the first commands a new 2.0 operator copies, and the first one in
the README ends in a usage error. Every example in the three scopes must be
copyable, and a test must keep it so.

## Goals, non-goals, anti-goals

Goals: every CLI example in the three scopes parses; a guardrail test fails
when one stops parsing and names the file, line, command and parser message;
standalone decommission is spelled one way in the parser help and the docs.

Non-goals:

- Redesigning the required-argument rules (#562).
- The protected runbook and skills (D2), and documents outside the three scopes
  (D3).
- Checking examples beyond the parser: no `InputValidator`, no kubeconfig, no
  cluster. Checked once by hand: no in-scope example fails
  `validate_all_cli_args` except through a placeholder value.
- Inline code spans (`usage.md:167`, `:1540`); both name a flag and are not
  full commands.
- Option tables that say "(required)" (`README.md:283`, `:288`;
  `quickref.md:292-293`, `:459-463`). They already ignore the other exempt
  modes.
- `--decommission --dry-run`. The parser's mode group rejects it, so the Python
  CLI has no decommission preview while the collection has `mode: dry_run`. I
  found no issue for it; it deserves its own.

Anti-goals: a guard that passes while it checks nothing; a guard that needs a
cluster, a kubeconfig or the network; rejecting a command line that parses
today; editing a protected file or weakening the existing container guard.

## Constraints

- Protected files as listed under Scope. No `AGENTS.md` edit is needed.
- `completions/` needs no change under either approach: no flag is added or
  removed.
- Root tests must not import `ansible`. The guard imports only
  `acm_switchover`, which the test module does already.
- Changelog entries go under `## [Unreleased]`. No version surface changes.
- Shared host: never `pytest -n auto`.

## Approaches

**A. The parser joins the documents (recommended).** `--decommission` stops
requiring `--method` and `--old-hub-action`. Both stay accepted, so
`container.md`, the release adapter and operator scripts keep working, and
`--primary-context` stays required. The 12 other failing examples gain their
flags; the five decommission examples are already right. Cost: about ten lines
in `acm_switchover.py`, four tests in `tests/test_main.py` and a changelog
entry. Risk: `decommission-report.json` records `null` for a flag that was not
given. A moves the Python CLI toward the collection, so it is not an
intentional parity change and needs no parity-matrix edit.

**B. The documents join the parser.** No product code changes. All 17 examples
gain flags; the decommission ones get `--method passive --old-hub-action none`.
No behaviour risk in the 2.0 window. It teaches operators to type two flags
that do nothing on a destructive command, and leaves `lib/constants.py:37`
advertising a command that does not parse.

**C. Dropped: reject the two flags with `--decommission`.** The cleanest
contract, but it breaks command lines that parse today. That belongs to #562.

I recommend A. The flags never meant anything for decommission, no decision
asked for them there, and the collection does not ask for them. A only widens
what the parser accepts.

The guard is the same under A and B: extract and parse. A text-pattern check
like `OBSOLETE_CLI_PATTERNS` cannot know which flags a mode requires, and
generating the examples from one source adds a build step for five files.

Calls I made, for the operator to overrule:

1. The guard runs the parser only, as the issue says. `InputValidator` would
   reject placeholder values such as `<run ID from the error>`.
2. One extractor reads all three invocation forms and reuses
   `_extract_container_run_invocation`. The existing container test is not
   changed, so the 24 container examples are parsed twice.
3. No allow-list ships: no in-scope example is intentionally invalid.
4. Under A, `container.md:164-170` and the parser epilog drop the two flags, so
   one spelling remains.
5. Fixed `--validate-only` examples use
   `--method passive --old-hub-action secondary`, as the README's first
   switchover does.

## Decisions taken

The operator decided on 2026-12-06:

- **D1: A.** The parser follows the documents. `--decommission` stops
  requiring `--method` and `--old-hub-action`; both stay accepted;
  `--primary-context` stays required.
- **D2: (a), in a later change.** The one-line diff to
  `docs/ACM_SWITCHOVER_RUNBOOK.md:292` and
  `.claude/skills/operations/preflight-validation.skill.md:128` is approved as
  its own pull request after this one. Neither file is edited here. The guard
  keeps its file list in one place so that adding the two files later is a
  one-line change.
- **D3: (a).** The seven examples outside the three scopes are not fixed here;
  the orchestrator files the follow-up issue.
- The five builder calls under Approaches stand.
- A later, separate change lets `--dry-run` combine with `--decommission`. This
  change adds no test that pins the exclusivity of those two flags.

## Decisions for the operator

**D1. Does `--decommission` require `--method` and `--old-hub-action`?**
A or B above. Recommendation: A.

**D2. The protected runbook and skill carry the same failing line.** The issue
puts them out of scope, and protection rules 3 and 5 ask for a separate change
that touches both together. Options: (a) approve the diff below as its own
protected-files-only pull request after this one, then add both files to the
guard's file list; (b) leave them. Recommendation: (a). The runbook is the
authority, and its only Python validation command fails.

```diff
 # docs/ACM_SWITCHOVER_RUNBOOK.md:292
 # .claude/skills/operations/preflight-validation.skill.md:128
-python acm_switchover.py --validate-only --primary-context <primary> --secondary-context <secondary>
+python acm_switchover.py --validate-only --primary-context <primary> --secondary-context <secondary> --method passive --old-hub-action secondary
```

**D3. Seven examples outside the three scopes fail the same way:**
`docs/deployment/rbac-deployment.md:103`, `docs/development/e2e-testing.md:392`
and `docs/project/summary.md:241`, `:245`, `:249`, `:256`, `:276`. Options:
(a) a follow-up issue that adds those directories to the guard's file list;
(b) fix them here. Recommendation: (a). The governing issue names three scopes,
and `e2e-testing.md:227` pipes into `tee`, which the guard does not handle.

## Changes in detail

Approach A; differences for B are marked.

`acm_switchover.py` (A only):

- `_missing_parse_required_args`: `--method` and `--old-hub-action` are required
  unless `--decommission`, `--setup`, `--restore-only` or `--argocd-resume-only`
  is set. The `--primary-context` rule is unchanged.
- Help text for both flags: "(required unless
  --decommission/--setup/--restore-only/--argocd-resume-only)".
- Epilog: `%(prog)s --decommission --primary-context old-hub`.

`tests/test_main.py`, `TestArgParsing` (A only):

- Replace `test_required_args_still_apply_to_decommission` with a test that
  `--decommission --primary-context old-hub` parses with `method` and
  `old_hub_action` both `None`.
- Add: `--decommission` without `--primary-context` exits 2.
- Add: the long form with `--method passive --old-hub-action none` still parses.
- Update the `--method` string in `test_help_marks_conditionally_required_args`.
  argparse may wrap the longer text at a different hyphen; the test's
  whitespace normalisation must follow.

Operator documents:

| Example | Edit |
| --- | --- |
| `README.md:163`; `install.md:286`, `:539`; `quickref.md:36`, `:155`, `:243`; `usage.md:1478`, `:1607` | add `--method passive --old-hub-action secondary` |
| `usage.md:10` | add `--old-hub-action secondary` |
| `usage.md:1686-1732` (script) | add `METHOD="passive"  # Options: passive, full` beside `OLD_HUB_ACTION`; add `--method "$METHOD"` to all three commands and `--old-hub-action "$OLD_HUB_ACTION"` to the validation step |
| `container.md:164-170` (A only) | remove `--method passive` and `--old-hub-action none` |
| `README.md:246`; `quickref.md:106`, `:111`; `usage.md:1214`, `:1398` (B only) | add `--method passive --old-hub-action none` |

`docs/reference/validation-rules.md` (A only), one bullet under "Cross-Argument
Rules" near line 179:

> - `--method` and `--old-hub-action` are required unless `--decommission`,
>   `--setup`, `--restore-only` or `--argocd-resume-only` is set

`CHANGELOG.md`, `## [Unreleased]`. Under B there is no "Changed" entry and the
"Fixed" entry says seventeen.

> ### Changed
>
> - `--decommission` no longer requires `--method` and `--old-hub-action`. A
>   standalone decommission never read either value. Both are still accepted,
>   and `decommission-report.json` records `null` for a value that was not
>   given. `--primary-context` stays required (#543).
>
> ### Fixed
>
> - Twelve command examples in `README.md`, `docs/getting-started/install.md`,
>   `docs/operations/quickref.md` and `docs/operations/usage.md` were missing
>   `--method` or `--old-hub-action` and were rejected by the argument parser.
>   A documentation guardrail now runs every CLI example in `README.md`,
>   `docs/getting-started/` and `docs/operations/` through the parser (#543).

`tests/test_documentation_guardrails.py`: one new guard after the container
test, and one test of its extractor on a short synthetic Markdown string, as
the Argo CD guardrail helpers have. The guard:

1. Reads `README.md`, `docs/getting-started/*.md` and `docs/operations/*.md`,
   globbed at run time.
2. Takes every fenced block, whatever its info string or indentation
   (`install.md:539` is in a fence inside a list item), and folds backslash
   continuations, keeping the first line's number.
3. Looks only at lines that contain `acm_switchover.py` or `acm-switchover`. It
   replaces each `<placeholder>` with one word (`usage.md:961` has
   `<run ID from the error>`). It replaces `$NAME` or `${NAME}` with the value
   when the same block assigns `NAME` a value with no `$` or backtick in it
   (`usage.md:1691-1693`); other variables stay as written.
4. Splits with `shlex.split(line, comments=True)` and drops a leading `$`
   prompt (`container.md:259`). A line that cannot be split fails the test.
5. Recognises three forms: `[python|python3] [./]acm_switchover.py ARGS`;
   `acm-switchover ARGS`; and `podman|docker run … IMAGE ARGS` without
   `--entrypoint`. It ignores everything else, such as
   `sudo cp acm_switchover.py …`, `python3 -m py_compile acm_switchover.py …`
   and `alias acm-switchover=…`.
6. Reads an argument `...` as `--primary-context primary-hub
   --secondary-context secondary-hub --method passive --old-hub-action
   secondary`.
7. Sets `sys.argv` with `monkeypatch` and calls `acm_switchover.parse_args()`.
   A return, or `SystemExit(0)` from `--help`, passes. Any other `SystemExit`
   is recorded with path, line, command and argparse's message.
8. Asserts once over all failures, and asserts a floor on the number of
   examples parsed (85 today) so that it cannot pass empty.

If an intentionally invalid example is ever documented, the rule is a dict in
the test keyed by path and command with a reason, whose entries must still fail
to parse. It is not built now.

## Testing and verification

```bash
PY="uv run --quiet --no-project --with-requirements requirements.txt \
  --with-requirements requirements-dev.txt python"
SRC="acm_switchover.py lib modules ansible_collections/tomazb/acm_switchover/plugins \
  ansible_collections/tomazb/acm_switchover/tests tests"

# Documentation and CI guardrail lane
$PY -m pytest -q tests/test_documentation_guardrails.py tests/test_ci_guardrails.py \
  tests/test_ci_hardening_guardrails.py

# Python CLI lane, targeted (A only)
$PY -m pytest -q tests/test_main.py tests/test_validation.py tests/test_cli_outcomes.py \
  tests/test_completions.py tests/release/adapters/test_python_cli.py

# Formatting, imports, types, security: CI's commands
$PY -m black --check --line-length 120 --diff $SRC
$PY -m isort --check-only --profile black --line-length 120 $SRC
$PY -m mypy --explicit-package-bases acm_switchover.py lib/ modules/ \
  ansible_collections/tomazb/acm_switchover/plugins \
  ansible_collections/tomazb/acm_switchover/tests --ignore-missing-imports --no-strict-optional
$PY -m bandit --ini .bandit -f txt
```

- Write the guard first and run it on the unfixed documents. It must list
  exactly the 17 lines in Findings. Under A, 12 remain after the parser change.
- Acceptance evidence for the pull request: remove
  `--old-hub-action secondary` from the fixed `README.md:163` example, show the
  reverted line with `git diff`, run the guard, record its failure naming that
  line, restore the file.
- Under A the root lane also applies:
  `python -m pytest tests/ --ignore=tests/release --ignore=tests/ansible_engine -m "not e2e"`
  with a fixed worker count such as `-n 4`, or hosted CI on the pull request
  head if the host has no headroom. No collection file changes, so the
  collection lanes are not invalidated.
- Check that the base-relative protected-file diff is empty, and record the
  review that the Pull Request Creation Gate requires.

## Left to the builder

- Names and layout of the guard's helpers and regular expressions, and the
  exact floor in step 8.
- The cases of the synthetic extractor test. They should cover an indented
  fence, a continuation, a placeholder with spaces, `...`, a resolved variable,
  a trailing comment and a skipped `--entrypoint` line.
- Where the changelog entries sit within their sections, and whether the
  production script's `echo` lines also print the method.
- The order of commits. The failing guard should be shown before the fixes.
