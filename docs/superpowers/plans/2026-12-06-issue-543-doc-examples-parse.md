# Operator documentation examples that parse: implementation plan

> For agentic workers. Use Superpowers executing-plans to build the approved
> design task by task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal**
Every `acm_switchover.py` example in `README.md`, `docs/getting-started/` and
`docs/operations/` parses, and a documentation guardrail keeps it so.

**Architecture**
`--decommission` joins the modes that do not require `--method` and
`--old-hub-action` (design D1, approach A). Twelve other examples gain the
flags they miss. A new guard in `tests/test_documentation_guardrails.py`
extracts every CLI command from fenced blocks and calls
`acm_switchover.parse_args()` on it, nothing else.

**Tech stack**
Python 3.11+, argparse, pytest (`monkeypatch`, `capsys`), `shlex`, Markdown.

**Spec**
[Approved design](../specs/2026-12-06-issue-543-doc-examples-parse-design.md).

## Constraints

- Base and merge base `5d47f42fbca2b61c1eb063fec9873777012d405b`.
- Protected files are not edited: `docs/ACM_SWITCHOVER_RUNBOOK.md`,
  `.claude/skills/**`, `completions/`, `get-pip.py`, `*.lock`. No `AGENTS.md`
  edit.
- `--primary-context` stays required for `--decommission`. `--method` and
  `--old-hub-action` stay accepted with it.
- No test pins the mutual exclusion of `--dry-run` and `--decommission`; a
  later change lifts it.
- The guard calls the parser only: no `InputValidator`, kubeconfig or cluster.
  Its file list is one tuple, so D2 later adds two entries.
- Each addition to `tests/test_documentation_guardrails.py` is one contiguous
  block after `test_container_docs_state_dirs_and_cli_examples_are_valid`.
  The container test is not changed.
- Changelog entries go under `## [Unreleased]`, at the top of `### Changed` and
  `### Fixed`. No version surface changes.
- Run Python through `uv run --quiet --no-project --with-requirements
  requirements.txt --with-requirements requirements-dev.txt python` (below:
  `$PY`). Never `pytest -n auto`. Commit with
  `git -c user.name="Tomaž Borštnar" -c user.email="1279460+tomazb@users.noreply.github.com"`.

## Review focus

1. A placeholder such as `<run ID from the error>` must not split into several
   arguments: the guard reads it as one word.
2. A fence inside a list item (`install.md:539`) is still read.
3. `$NAME` resolves only from an assignment in the same fenced block; an
   assignment whose value holds `$` or a backtick is left unresolved.
4. Lines that mention the script but do not run it (`sudo cp
   acm_switchover.py …`, `python3 -m py_compile acm_switchover.py …`,
   `alias acm-switchover=…`, `podman run --entrypoint …`) are not parsed.
5. The help-text assertion must survive argparse wrapping at any terminal
   width (`--argocd-resume- only`, `--argocd- resume-only`).

Tasks 1 and 2 carry a test for each line.

## Task 1. Guard and extractor, red on the unchanged base

**Files:** Modify `tests/test_documentation_guardrails.py` (new block after
the container test, end of file).

**Interfaces.** Produces, for Task 3:

- `CLI_EXAMPLE_DOCS: tuple[str, ...] = ("README.md", "docs/getting-started/*.md", "docs/operations/*.md")`,
  globs relative to `REPO_ROOT`, expanded with `sorted(REPO_ROOT.glob(...))`.
- `_extract_cli_examples(content: str) -> list[tuple[int, str, list[str] | None]]`:
  one tuple per recognised command: the 1-based line where the command starts,
  the normalised command text, and its argv for the parser. argv is `None`
  when `shlex` cannot split the line.
- `test_operator_doc_cli_examples_parse(monkeypatch, capsys)`.

- [ ] **Step 1: Write the extractor test first.**
  `test_cli_example_extractor_normalises_documented_shapes` feeds a synthetic
  Markdown string and asserts the whole returned list of `(line, argv)` pairs
  as literals. The string covers:
  a `bash` fence whose command spans three continuation lines (line number is
  the first line); a fence indented three spaces inside a list item; a
  `<run ID from the error>` value, expected as `run-ID-from-the-error`; a
  `...` argument, expected as `--primary-context primary-hub
  --secondary-context secondary-hub --method passive --old-hub-action
  secondary`; `METHOD="passive"` then `--method "$METHOD"`, expected as
  `passive`; `STATE="x-$(date +%s)"` then `--state-file "$STATE"`, expected as
  `$STATE`; a second block that uses `$METHOD` without assigning it, expected
  as `$METHOD`; a line with an unbalanced quote, expected with argv `None`;
  a trailing `# comment`; a `$ python3 acm_switchover.py --help`
  prompt; `acm-switchover --help`; `podman run --rm -v a:/b acm-switchover:latest
  --help` (parsed); `podman run --entrypoint /bin/bash acm-switchover:latest`,
  `sudo cp acm_switchover.py /usr/local/bin/acm-switchover`,
  `python3 -m py_compile acm_switchover.py` and `alias acm-switchover='podman run'`
  (all absent from the result); and a line outside any fence (absent).
- [ ] **Step 2: Run it.**
  `$PY -m pytest -q tests/test_documentation_guardrails.py -k cli_example_extractor`.
  Expected: FAIL with `NameError` for `_extract_cli_examples`.
- [ ] **Step 3: Implement the helpers.**
  A line scanner for fences: an opener is `^[ \t]*(`{3,}|~{3,})`, the closer
  uses the same character, at least as many, and nothing after it. Fold
  backslash continuations. Keep only logical lines that contain
  `acm_switchover.py` or `acm-switchover`. Per block, collect
  `NAME=value` assignments whose value holds no `$` or backtick (strip quotes
  with `shlex`). Per line: replace `<…>` placeholders
  (`<[A-Za-z][^<>\n]*>`) with their words joined by `-`; replace `$NAME` and
  `${NAME}` from the block's assignments; `shlex.split(line, comments=True)`;
  drop a leading `$` token. Recognise `[python|python3] [./]acm_switchover.py`,
  `acm-switchover`, and `podman|docker run` through the existing
  `_extract_container_run_invocation`, skipping `has_entrypoint`. Expand each
  `...` token into the five base switchover arguments above.
- [ ] **Step 4: Run the extractor test.** Same command. Expected: PASS.
- [ ] **Step 5: Write the guard.** `test_operator_doc_cli_examples_parse`
  iterates `CLI_EXAMPLE_DOCS`, sets `sys.argv` with `monkeypatch`, calls
  `acm_switchover.parse_args()`, and drains `capsys` after each call. A return
  or `SystemExit(0)` passes. Any other exit, or argv `None`, appends
  `"{path}:{line}: {command}\n    {argparse error line}"`. One assertion lists
  every failure; a second asserts `parsed >= 80` (85 today; the #545 branch
  keeps 85).
- [ ] **Step 6: Record red on the unchanged base.**
  `$PY -m pytest -q tests/test_documentation_guardrails.py -k operator_doc_cli_examples`.
  Expected: FAIL listing exactly the 17 lines of the design's Findings:
  `README.md` 163, 246; `install.md` 286, 539; `quickref.md` 36, 106, 111,
  155, 243; `usage.md` 10, 1214, 1398, 1478, 1607, 1703, 1714, 1727. Save the
  output in the plan workspace as `red-guard-base.txt`. Do not commit yet.

## Task 2. Parser: decommission needs only the primary context

**Files:** Modify `acm_switchover.py:87-106` (`_missing_parse_required_args`),
`:131-132` (epilog), `:195-201` and `:330-340` (help); `tests/test_main.py`
(`TestArgParsing`); `docs/reference/validation-rules.md` (Cross-Argument Rules
near line 179); `CHANGELOG.md` (`### Changed`).

- [ ] **Step 1: Write the parser tests.**
  Replace `test_required_args_still_apply_to_decommission` with
  `test_decommission_does_not_require_method_or_old_hub_action`: argv
  `--decommission --primary-context old-hub` parses; `decommission is True`,
  `primary_context == "old-hub"`, `method is None`, `old_hub_action is None`.
  Add `test_decommission_still_requires_primary_context`: argv `--decommission`
  exits with code 2 and the last stderr line ends with
  `error: the following arguments are required: --primary-context`.
  Add `test_decommission_still_accepts_method_and_old_hub_action`: the long
  form with `--method passive --old-hub-action none` parses to `passive` and
  `none`. In `test_help_marks_conditionally_required_args`, assert
  `(required unless --decommission/--setup/--restore-only/--argocd-resume-only)`
  for `--method`, and the same text followed by `:` for `--old-hub-action`.
  Replace the single `.replace("--restore- only", ...)` with a rule that joins
  any wrap after a hyphen between letters.
- [ ] **Step 2: Run them on the unchanged parser.**
  `$PY -m pytest -q tests/test_main.py -k "decommission or help_marks"`.
  Expected: three FAIL (`does_not_require`, `still_requires_primary_context`
  with three missing flags listed, `help_marks`); `still_accepts` PASSES, as it
  pins existing behaviour that approach A keeps. Save as `red-parser-base.txt`.
- [ ] **Step 3: Implement.** In `_missing_parse_required_args`, add
  `decommission` to `standalone_mode_requested` only; the primary-context rule
  is unchanged. Help strings as in Step 1. Epilog line:
  `%(prog)s --decommission --primary-context old-hub`.
- [ ] **Step 4: Run.** Same command, then the help test under
  `COLUMNS=80`, `100` and `200`. Expected: PASS each time.
- [ ] **Step 5: Document the rule.** Add the design's bullet to
  `docs/reference/validation-rules.md` and the design's `### Changed` entry to
  `CHANGELOG.md`.
- [ ] **Step 6: Re-run the guard.** Expected: FAIL listing the 12
  non-decommission lines only.
- [ ] **Step 7: Commit** `acm_switchover.py`, `tests/test_main.py`,
  `docs/reference/validation-rules.md`, `CHANGELOG.md` only:
  `fix(cli): --decommission no longer requires --method and --old-hub-action (#543)`.

## Task 3. Fix the examples and commit the guard

**Files:** Modify `README.md`, `docs/getting-started/install.md`,
`docs/getting-started/container.md`, `docs/operations/quickref.md`,
`docs/operations/usage.md`, `CHANGELOG.md` (`### Fixed`); commit
`tests/test_documentation_guardrails.py` from Task 1.

**Interfaces.** Consumes the Task 1 guard and the Task 2 parser.

- [ ] **Step 1: Edit the examples** exactly as the design's table:
  `--method passive --old-hub-action secondary` on `README.md:163`,
  `install.md:286`, `:539`, `quickref.md:36`, `:155`, `:243`,
  `usage.md:1478`, `:1607`; `--old-hub-action secondary` on `usage.md:10`. In
  the production script (`usage.md:1686-1732`) add
  `METHOD="passive"  # Options: passive, full` after `SECONDARY`, `--method
  "$METHOD"` to all three commands, `--old-hub-action "$OLD_HUB_ACTION"` to
  the validation step, and `echo "Method: $METHOD"` beside both
  `Old hub action` echoes. In `container.md:164-170` delete the
  `--method passive` and `--old-hub-action none` lines only. Keep each
  example's existing line-continuation style.
- [ ] **Step 2: Run the guard.**
  `$PY -m pytest -q tests/test_documentation_guardrails.py -k "operator_doc_cli_examples or cli_example_extractor or container_docs"`.
  Expected: PASS.
- [ ] **Step 3: Add the design's `### Fixed` entry** to `CHANGELOG.md`.
- [ ] **Step 4: Commit** the guard, the five documents and `CHANGELOG.md`:
  `docs: make every operator CLI example parse and guard it (#543)`.

## Task 4. Verify and hand over

- [ ] Run the design's "Testing and verification" commands: the guardrail lane,
  the Python CLI lane, `black`, `isort`, `mypy`, `bandit`. Expected: pass; save
  each tail.
- [ ] Root lane with a fixed worker count:
  `$PY -m pytest tests/ --ignore=tests/release --ignore=tests/ansible_engine -m "not e2e" -q -n 4`.
  Expected: pass, or record each failure by name with its cause.
- [ ] Mutation checks, each proven applied with `git diff` and restored after:
  M1 drop `--old-hub-action secondary` from `README.md:163` (the guard names
  `README.md:163`); M2 remove `decommission` from the exemption (the
  `does_not_require` test fails and the guard names the five decommission
  lines); M3 exempt `--decommission` from `--primary-context` too (the
  `still_requires_primary_context` test fails); M4 set `CLI_EXAMPLE_DOCS = ()`
  (the floor assertion fails).
- [ ] D2 dry run: apply the approved one-line diff to scratch copies of the
  runbook and the skill, and run `_extract_cli_examples` plus the parser on
  them. Expected: every example parses, so D2 adds exactly two entries to
  `CLI_EXAMPLE_DOCS`.
- [ ] Base-relative protected-file diff empty; `git diff --check` clean.
  `git fetch origin`; rebase on a moved `origin/ansible` and re-run the
  focused tests. Write the draft PR body in the plan workspace. No push.
