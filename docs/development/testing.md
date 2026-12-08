# ACM Switchover Automation - Testing Guide

## Overview

This document describes the testing strategy, test structure, and how to run tests for the ACM Switchover Automation project.

This document is the gate inventory for the repository. It defines every maintained
verification surface, the exact command that runs it, and — as importantly — what each surface
does not prove.

`AGENTS.md` owns the policy for which gates a change must run; see its
[Verification Matrix by Changed Surface](../../AGENTS.md#verification-matrix-by-changed-surface).
This document owns the commands.

### The nine verification surfaces

| # | Surface | Nature | What it does not prove |
| --- | --- | --- | --- |
| 1 | Root Python and Bash tests | Local, fake-backed | Nothing about live clusters. Of the collection it proves only the root parity contracts (`tests/test_*parity*.py`, plus the engine-dependent files under `tests/ansible_engine/`, which run in their own [Ansible-engine parity lane](#root-lane-without-ansible-and-the-ansible-engine-parity-lane)). Some compare declared values across the two runtimes — shared constants (`tests/test_constants_parity.py`), Argo CD `ACM_KINDS`/`ACM_NAMESPACES` (`tests/test_argocd_constants_parity.py`), cross-phase state key names (`tests/test_checkpoint_state_parity.py`), and RBAC expansion (`tests/test_rbac_collection_parity.py`). Others call collection `module_utils` and module functions in-process over shared vectors or identical fake hubs — for example the R4-04 migration-evidence model and transactions (`tests/test_migration_evidence_parity.py`, `tests/test_activation_transaction_parity.py`, `tests/test_post_activation_transaction_parity.py`, `tests/test_restore_cleanup_transaction_parity.py`, `tests/ansible_engine/test_restore_guarded_mutation_parity.py`) — or render one role task file's expressions with Ansible's templar (`tests/ansible_engine/test_managed_cluster_expectation_parity.py`, `tests/ansible_engine/test_preflight_observability_secret_parity.py`). The root job executes no collection playbook; the engine lane also runs preflight against a loopback spoke (#433) |
| 2 | Release-framework helpers | Local and fake-backed **only when no release profile is supplied** | Not certification evidence. Non-live only while neither `--release-profile` (including one injected through `PYTEST_ADDOPTS`) nor `ACM_RELEASE_PROFILE` resolves a profile |
| 3 | Collection unit tests | Local, static and fake-backed | Nothing about live cluster behaviour. Playbook and cross-role wiring is checked statically against the YAML, not by executing it |
| 4 | Collection integration tests | Local, fake-backed | Nothing about real cluster responses |
| 5 | Collection scenario tests | Local, fixture-backed | Nothing about live timing or live partial failure. Interruption and resume are exercised, but only against checked-in fixtures |
| 6 | Playbook syntax check | Local | Only that playbooks parse and resolve — no behaviour at all |
| 7 | Collection archive build, content check and installed-copy syntax check | Local | Only that the archive holds exactly the collection files that git tracks outside `tests/`, without `galaxy.yml`, plus the `MANIFEST.json` and `FILES.json` that the build generates, and that its playbooks parse from an installed copy — nothing from the archive is executed |
| 8 | On-demand E2E | Live, real hubs | Not certification evidence. Running it under a release profile does not promote its results to certification evidence |
| 9 | Profile-driven live release certification | Live, certification-eligible | Bounded by the supplied profile. Driven by the profile-based release orchestrator, not gated by the lab controller |

Surfaces 1 and 3 through 7 are entirely local and fake-backed, fixture-backed, or static. None
of them is live evidence. Fake, dry-run, static-fixture, and local-harness results never
substitute for live certification evidence — see the
[Release-Validation and Lab-Controller Authority Boundary](../../AGENTS.md#release-validation-and-lab-controller-authority-boundary).

Surface 2 is local **conditionally** for direct pytest invocations. `tests/release/conftest.py`
resolves the release profile from `--release-profile` *or* the `ACM_RELEASE_PROFILE` environment
variable, and skips release-marked items only when neither supplies one. Pytest can populate the
`--release-profile` option from inherited `PYTEST_ADDOPTS` before the conftest reads it. A direct
`python -m pytest tests/release -q` therefore stops being a helper-only lane whenever the option
or `ACM_RELEASE_PROFILE` resolves a profile, and then runs
`tests/release/test_release_certification.py` against real infrastructure through live discovery
and the stream adapters. `./run_tests.sh` is deliberately different: it overrides inherited
`ACM_RELEASE_PROFILE` and `PYTEST_ADDOPTS` with empty values for its release-helper subprocess,
so the default convenience runner remains non-live. Invoke the profile-driven pytest entrypoint
directly for live certification.

Surface 9 is the profile-based release orchestrator invoked directly from pytest. It is not
gated by the lab role controller. The controller-owned read-only live-discovery path is a
separate authority whose artifacts are explicitly stamped `certification_eligible=false` and
`live_certification_evidence=false`, so it cannot establish certification either — see
[Release validation framework](release-validation-framework.md) and
[Lab role controller spec](lab-role-controller-spec.md).

### Commands by surface

Surfaces 3 through 7 take their commands from
`.github/workflows/ansible-collection-foundation.yml`, which is ground truth. Each collection
pytest command keeps the `PYTHONPATH=.` prefix to match that CI invocation exactly. Running from
the repository root also works without it, because `setup.cfg` sets `pythonpath = .` for pytest,
but the documented form is CI's.

```bash
# 1. Root Python and Bash tests
# CI (.github/workflows/ci-cd.yml, "Run root tests with coverage") runs this same selection with
# coverage and JUnit reporting added: --cov=. --cov-report=xml --cov-report=html
# --cov-report=term --junitxml=pytest-results-<python-version>.xml. The selection of tests is
# identical; only the reporting artifacts differ. Use the coverage form below when you need
# the report. The root lane runs without Ansible: CI first proves the engine is absent, and the
# engine-dependent parity files are excluded here and run in their own lane below.
python -m pytest tests/ --ignore=tests/release --ignore=tests/ansible_engine -v -m "not e2e" -n auto --dist worksteal

# Surface 1, continued: Ansible-engine parity lane (CI job `ansible-engine-parity`). Run it in a separate environment
# with the root requirements.txt, pytest, and one foundation lane's ansible-core (the lanes are
# defined by the compatibility authority). Install the Galaxy dependency for the playbook
# parity test, which also uses openssl for a temporary loopback certificate.
ansible-galaxy collection install -r ansible_collections/tomazb/acm_switchover/requirements.yml
python -m pytest tests/ansible_engine -q -rs

# 2. Release-framework helper tests
# Non-live only when no profile is resolved. Inspect ACM_RELEASE_PROFILE and PYTEST_ADDOPTS first.
python -m pytest tests/release -q

# 2b. Non-live release static gates (no cluster, no kubeconfig, never certification evidence)
# Writes static-gates.json and summary.json (non_live, certification_eligible=false) under --output-dir.
# Exits non-zero when a required gate fails. See the Release Validation Framework document.
python scripts/release/run_static_gates.py --output-dir "$ARTIFACT_ROOT"

# 3. Collection unit tests
# CI precedes this with a separate compatibility-contract step under an exported
# ANSIBLE_COLLECTIONS_PATH — see "Folded into surface 3" below.
PYTHONPATH=. python -m pytest ansible_collections/tomazb/acm_switchover/tests/unit/ -q -n auto --dist worksteal

# 4. Collection integration tests
# CI exports ANSIBLE_COLLECTIONS_PATH before this step; `$(pwd)` is the local equivalent of
# ${GITHUB_WORKSPACE}. Surface 3 above deliberately has no export, matching CI.
export ANSIBLE_COLLECTIONS_PATH="$(pwd):${HOME}/.ansible/collections"
PYTHONPATH=. python -m pytest ansible_collections/tomazb/acm_switchover/tests/integration/ -q -n auto --dist worksteal

# 5. Collection scenario tests
export ANSIBLE_COLLECTIONS_PATH="$(pwd):${HOME}/.ansible/collections"
PYTHONPATH=. python -m pytest ansible_collections/tomazb/acm_switchover/tests/scenario/ -q

# 6. Playbook syntax check
# Two things here are load-bearing and are NOT optional polish. A bare loop exits with the
# status of the *last* playbook, so an early failure followed by a later success returns 0 —
# a silent false pass. And a resolved collection that does not support this lane's
# ansible-core must fail the lane, not warn inside a passing run. `set -o pipefail` is what
# makes `|| status=1` observe ansible-playbook rather than tee.
set -o pipefail
export ANSIBLE_COLLECTIONS_PATH="$(pwd):${HOME}/.ansible/collections"
log="$(mktemp)"
status=0
for playbook in ansible_collections/tomazb/acm_switchover/playbooks/*.yml; do
  echo "== ${playbook}"
  ansible-playbook "${playbook}" --syntax-check 2>&1 | tee -a "${log}" || status=1
done
if [ "${status}" -ne 0 ]; then
  echo "playbook syntax check failed"
  exit 1
fi
if grep -qE "does not support Ansible version" "${log}"; then
  echo "a collection reported an unsupported ansible-core version for this lane"
  grep -nE "does not support Ansible version" "${log}"
  exit 1
fi

# 7. Collection archive build, content check and installed-copy syntax check
# The check fails unless the archive is one complete gzip tar that holds exactly the collection
# files git tracks outside tests/, without galaxy.yml, plus the two manifests the build generates;
# the collection's docs/distribution.md lists every problem it reports. The syntax check keeps the
# checkout off the collections path; kubernetes.core comes from the dependency install, which
# argocd_resume.yml needs to parse. The install runs only after the check passes, and the syntax
# checks only after the install succeeds; without `&&` and `|| exit 1` a failure would not stop it.
# The install carries `--force` because without it ansible-galaxy installs nothing, and exits 0,
# when another directory on the collections path, such as ~/.ansible/collections, holds the same version.
dist="$(mktemp -d)"; installed="$(mktemp -d)"
ansible-galaxy collection build --output-path "${dist}" \
  ansible_collections/tomazb/acm_switchover
python scripts/release/check_collection_archive.py "${dist}"/tomazb-acm_switchover-*.tar.gz &&
(
  export ANSIBLE_COLLECTIONS_PATH="${installed}:${HOME}/.ansible/collections"
  ansible-galaxy collection install --force "${dist}"/tomazb-acm_switchover-*.tar.gz -p "${installed}" || exit 1
  cd "${installed}"
  status=0
  for playbook in ansible_collections/tomazb/acm_switchover/playbooks/*.yml; do
    ansible-playbook "${playbook}" --syntax-check || status=1
  done
  if [ "${status}" -ne 0 ]; then
    echo "playbook syntax check failed on the installed archive"
    exit 1
  fi
)
```

#### Collection sanity in the release gates

The Ansible release stream requires `ansible-test sanity --docker default -v`. The verified release
toolchain uses Python 3.12 and Ansible Core 2.21 from the collection's
[current compatibility lane](../../ansible_collections/tomazb/acm_switchover/docs/compatibility.md),
with a working Docker or Podman runtime. Install the
declared dependency before running the gate from the repository root:

```bash
ansible-galaxy collection install -r ansible_collections/tomazb/acm_switchover/requirements.yml
python scripts/release/run_static_gates.py --stream ansible --gate collection-ansible-test-sanity --output-dir "$ARTIFACT_ROOT"
```

The gate stages the collection's current tracked and nonignored files in a private
temporary directory. It places the installed `kubernetes.core` alongside them for
the container, searching the repository first and then `~/.ansible/collections`.
Sanity stdout, stderr and the exit code go to the release artifacts. The temporary
collection and its `tests/output/` are removed after the command exits or times out.

#### Folded into surface 3: the resolved-dependency compatibility check

`ansible-collection-foundation.yml` runs one further collection-pytest step, "Verify resolved
dependency compatibility", *before* the unit sweep. It is not a tenth surface: it re-runs a
single file that surface 3 already covers,
`ansible_collections/tomazb/acm_switchover/tests/unit/test_compatibility_contract.py`. What
makes it worth naming is the environment. It runs immediately after
`ansible-galaxy collection install` and **with `ANSIBLE_COLLECTIONS_PATH` exported**, so the
contract is checked against the dependencies the lane actually resolved. Surface 3's own
invocation deliberately carries no export, which is why the same file is run twice:

```bash
export ANSIBLE_COLLECTIONS_PATH="$(pwd):${HOME}/.ansible/collections"
PYTHONPATH=. python -m pytest \
  ansible_collections/tomazb/acm_switchover/tests/unit/test_compatibility_contract.py -q
```

If you reproduce surface 3 without first running this step, a lane-specific dependency
resolution failure is exactly what you will miss.

#### Parallel execution with pytest-xdist

Surfaces 1, 3, and 4 run under `pytest-xdist` with `-n auto --dist worksteal`, in CI and in the
commands above. `pytest-xdist` is declared in `requirements-dev.txt`, and
`ansible-collection-foundation.yml` installs it explicitly because that workflow does not install
`requirements-dev.txt`. `worksteal` is used because test durations are very uneven: many
collection tests each drive a full `ansible-playbook` run, and pinning whole files to one worker
(`--dist loadfile`) leaves those files as the long pole. The coverage and JUnit reports in
surface 1 are combined across workers by `pytest-cov` and pytest, so the reporting form is
unchanged.

The `kubernetes` floor jobs in `ci-cd.yml` (#358) re-run two of these lanes on the declared
minimum client: `kubernetes-min-client-cli` runs surface 1 on kubernetes 29.0.0 with the
complete root requirements, and `kubernetes-min-client-collection` runs the collection unit
directory on kubernetes 28.1.0 with only the collection requirements. Both use the same
`-n auto --dist worksteal` flags.

Every other pytest lane stays serial, and must not be given `-n` or `--dist`
(`tests/test_ci_guardrails.py` enforces both directions against the workflows, `run_tests.sh`,
and `setup.cfg`):

- **Surface 2, release-framework helpers, and surface 9, live certification.** They share one
  entrypoint, and supplying a profile turns the helper lane into certification. Helpers and
  certification, especially live scenarios, are not designed or validated for concurrent or
  distributed execution, and a distributed run can start live work the operator did not intend.
  An artifact collision is not the safeguard: under ordinary scheduling only the worker that
  receives the certification item creates an artifact directory, while `--dist each` duplicates
  that item on every worker, so the copies either collide on the one-second run ID or get
  distinct run IDs and run live scenarios twice. `tests/release/conftest.py` therefore fails
  every selected `tests/release` item, helper or certification, that runs inside an xdist
  worker, before pytest's own setup and before the profile skip. No fixture, profile load,
  artifact directory, or scenario runs, however the tests were selected (`tests/release`, the
  `tests/` parent, testpaths, `-k`/`-m`, `PYTEST_ADDOPTS`). Serial runs, `-n 0`,
  `--collect-only`, and the root lane, which ignores `tests/release`, are unaffected.
- **Surface 5, collection scenario tests,** and the dedicated resolved-dependency compatibility
  step. Issue #312 keeps them serial as a scoping choice, not because of a known collision: the
  scenario lane was not part of the parallel-safety audit. The compatibility step names a single
  file. That file is also collected by surface 3's directory run, so it does execute under
  xdist there and must stay safe to run in parallel.
- **Surface 8, E2E.** Its phases are chained through class-level state, so tests split across
  workers would silently skip later phases, and it mutates live clusters. Because an inherited
  `-n` is accepted once pytest-xdist is installed, `tests/e2e/conftest.py` fails every
  selected `e2e`-marked test that runs inside an xdist worker, before pytest's own setup. No
  fixture, cluster client, or test body runs, however the tests were selected (`tests/e2e`,
  `-m e2e`, `PYTEST_ADDOPTS`). Serial runs, `-n 0`, `--collect-only`, and the unmarked helper
  tests in the parallel root lane are unaffected. This is the runtime protection; the static
  guardrail above is defense in depth.

Parallelism is not global: `setup.cfg` adds no `-n` to `addopts`, so targeted developer
invocations run serially unless you pass the flags. Running a lane in parallel changes only its
wall time. It does not change what the lane proves, and it never turns a local, fake-backed, or
fixture-backed result into live certification evidence.

Surfaces 8 and 9 are covered under [E2E Tests](#e2e-tests-on-demand) and
[Release Validation Framework](#release-validation-framework) below.

CI runs surfaces 3 through 7 across two `ansible-core` lanes: the declared floor and the newest
tested series. The supported versions are defined by
[the compatibility authority](../../ansible_collections/tomazb/acm_switchover/docs/compatibility.md)
and are deliberately not restated here.

### Three levels of confidence

1. **Targeted development loop** — the single test or module you are changing. Fast, and proves
   only what it covers.
2. **Complete relevant gate set** — every surface your change invalidates, per the `AGENTS.md`
   verification matrix. Complete this before terminal validation, so the frozen head is
   validated once.
3. **Exact-head hosted CI** — mandatory for merge readiness regardless of local results.

For what a result proves about a claim, see
[Verification evidence validity](../../AGENTS.md#verification-evidence-validity) in `AGENTS.md`.

### Root lane without Ansible, and the Ansible-engine parity lane

`AGENTS.md` requires root jobs to run without installing `ansible-core`. Neither
`requirements.txt` nor `requirements-dev.txt` declares it
(`tests/test_dependency_security_constraints.py` enforces that), and the root jobs in
`.github/workflows/ci-cd.yml` and `./run_tests.sh` run a separate probe after installing and
before pytest that fails if `ansible` is importable.

Engine parity files compare the form factors through Ansible's templar, a real
`AnsibleModule`, or the shipped preflight playbook against a loopback API. They
live in `tests/ansible_engine/`, which the root lane excludes with
`--ignore=tests/ansible_engine`. The `ansible-engine-parity` job in `ci-cd.yml` runs exactly that
directory on the same `min`, `current` and `newest-python` lanes as `ansible-collection-foundation.yml`, with the
root `requirements.txt` plus that lane's `ansible-core` and the Collection's Galaxy
dependency. `tests/test_ci_guardrails.py` pins the matrix, the command and the root jobs' probe. `tests/ansible_engine/conftest.py` raises an error
when Ansible cannot be imported, so the directory cannot pass with nothing run. It never skips.

Root test files that load collection modules importing `ansible` without the engine use
in-test stubs. Each such loader must remove its stubs again after the import: a fake `ansible`
left in `sys.modules` would let a later file's module-scope `import ansible` collect in the
no-Ansible lane and hide a hard engine dependency.

### Helm in the root lane

The Helm render tests in `tests/test_rbac_integration.py` run `helm template` against
`deploy/helm/acm-switchover-rbac/`. In hosted CI, both jobs that run the root suite in
`.github/workflows/ci-cd.yml` install Helm `v4.3.2` in an `install-helm` step before the tests:
the step downloads that release from `https://get.helm.sh/`, checks its SHA-256 against the value
written in the workflow, puts it first on `PATH`, and prints `helm version`. The version matches
the Helm that the `ubuntu-latest` runner image documents, so CI renders the chart with the same
release whether or not the image changes. A failed download or checksum fails the job.

The root test steps also set `ACM_SWITCHOVER_REQUIRE_HELM=1`; with that variable set a missing
`helm` binary fails the render tests instead of skipping them. Locally the variable is normally
unset: without `helm` on `PATH` the render tests skip with the reason `helm binary not available`,
and the rest of the file still runs. Set the variable yourself to make a local run fail the same
way CI would. `tests/test_ci_guardrails.py` fails if a root test step loses the variable, if a
job loses the pinned and checksum-checked install step, if a `run:` script in those jobs sets the
variable itself, or if the tests stop honouring it.

Missing committed RBAC manifests are a different case: the chart, its templates, and
`deploy/rbac/` files that the tests read fail the test whether or not Helm is present. The only
skip allowed in `tests/test_rbac_integration.py` is the local no-`helm` skip in `_helm_binary()`;
a guardrail in `tests/test_ci_guardrails.py` parses the file and fails on any other `pytest.skip`,
`skipif`, `importorskip` or `xfail`.

## Test Structure

| Location | Maintained test surface |
| --- | --- |
| `tests/test_*.py` | CLI, workflow/state, Kubernetes helpers, shell/tool regressions, parity, documentation, and CI guardrails |
| `tests/properties/` | Seven Hypothesis suites plus shared strategies and profile configuration; included in the root selection |
| `tests/release/` | Release-framework and lab-controller helpers; profile-driven certification uses the separate live entrypoint |
| `tests/e2e/` | On-demand `e2e`-marked tests and unmarked helpers selected by the root lane |
| `ansible_collections/tomazb/acm_switchover/tests/unit/` | Plugin/module logic and static or in-process role contracts |
| `ansible_collections/tomazb/acm_switchover/tests/integration/` | Real Ansible execution with local fixtures and fake APIs |
| `ansible_collections/tomazb/acm_switchover/tests/scenario/` | Local multi-phase report, checkpoint/resume, and composition scenarios |

## Running Tests

### Quick Test Run

```bash
./run_tests.sh
```

By default, this runs the root test lane, then the release-framework helper tests under
`tests/release/`, and excludes long-running E2E tests (marked `@pytest.mark.e2e`). For the release
helper subprocess the runner overrides inherited `ACM_RELEASE_PROFILE` and `PYTEST_ADDOPTS` with
empty values, so neither a shell profile nor pytest option injection can silently promote the
default convenience run into live certification. `./run_tests.sh` is not a live-certification
entrypoint; invoke certification directly with an explicit release profile instead.

`./run_tests.sh` covers surfaces 1 and 2, and adds surface 8 only when you export `RUN_E2E=1`.
It runs surface 1 in parallel with `-n auto --dist worksteal`; the release-helper and E2E
subprocesses stay serial.
No invocation of it runs the collection unit, integration, scenario, syntax, or build gates —
surfaces 3 through 7 have no code path in the runner at all. In particular, `./run_tests.sh`
is not a complete verification surface for any change that touches `ansible_collections/`.

CI-equivalent quality gates (`black`, `isort`, `mypy`, and `bandit`) fail by default.
For a local advisory-only quality pass, run `STRICT_QUALITY=0 ./run_tests.sh`.

The root and release-helper lanes limit temporary artifact retention to one
recent pytest session in an ACM-only directory. Pytest's `failed` policy keeps
artifacts from failed test calls. Setup and teardown errors can lose their
artifacts. To inspect one of those errors, rerun the affected test directly
with `python -m pytest -o tmp_path_retention_policy=all <test-id>`. The E2E lane
uses a separate temporary directory and pytest's default retention so successful
run results survive subsequent root and release-helper runs. An explicit
`E2E_OUTPUT_DIR` still selects the output location for E2E artifacts.

Before each retention root is used, the runner checks both the root and
pytest's per-user directory beneath it. This applies to the shared root for
unit and release-helper tests and to the separate E2E root. The per-user name
comes from the installed pytest's login lookup (`pytest-of-unknown` when it
returns no name). The runner stops if the name contains a path separator or
the selected directory cannot be prepared. Each checked entry must be a real
directory owned by the invoking user. The runner rejects symlinks, including
dangling links, and sets accepted directories to mode `0700` before handing
them to pytest. These checks assume a trusted temporary parent and stable
paths during the run. Pytest manages numbered sessions within that boundary.

To include E2E tests on demand:

```bash
RUN_E2E=1 ./run_tests.sh
```

#### Virtual Environment Usage

- Prefer activating an existing virtual environment before running tooling.
- The test runner (`run_tests.sh`) detects an active `$VIRTUAL_ENV`; otherwise it will try `.venv/` first, then `venv/`, and create `.venv/` if none exist.
- That environment must not contain Ansible: the runner stops before the root lane if `ansible` is importable. Use a separate environment for collection lanes and for `tests/ansible_engine/`.
- Recommended setup:
    - Create `.venv` once: `python3 -m venv .venv`
    - Activate: `source .venv/bin/activate`
    - Then run: `./run_tests.sh`

This script will:
1. Set up a virtual environment (if needed)
2. Install dependencies
3. Run unit tests with coverage (excluding E2E by default)
4. Run code quality checks (flake8, pylint, black, isort, mypy)
5. Run security scans (bandit, pip-audit)
6. Validate Python syntax

### Manual Test Execution

#### Install Test Dependencies

```bash
pip install -r requirements-dev.txt
```

#### Run Root Tests (matches the default local runner)

```bash
python -m pytest tests/ --ignore=tests/release --ignore=tests/ansible_engine -v -m "not e2e" -n auto --dist worksteal
```

#### Run Specific Test File

```bash
python -m pytest tests/test_utils.py -v
```

#### Run Specific Test Case

```bash
python -m pytest tests/test_utils.py::TestStateManager::test_initial_state -v
```

#### Run with Coverage

```bash
python -m pytest tests/ --ignore=tests/release --ignore=tests/ansible_engine -v -m "not e2e" -n auto --dist worksteal \
  --cov=. --cov-report=html --cov-report=term
```

View HTML coverage report:
```bash
open htmlcov/index.html  # macOS
xdg-open htmlcov/index.html  # Linux
```

### Property-Based Tests

The default root selection includes `tests/properties/`. It can also run separately:

```bash
python -m pytest tests/properties/ -q
```

The [PBT guide](../testing/property-based-testing.md#running-the-existing-suites) lists the
suite files and profile commands. `tests/properties/conftest.py` selects `dev` unless
`HYPOTHESIS_PROFILE` overrides it. The workflows and `run_tests.sh` do not set that variable,
so ordinary hosted root CI currently selects the development example budget, not the named
`ci` profile. Profile enforcement is pending work under R3-09b in the
[Thermos tracker](../../thermos-resolution-plan.md).

### E2E Tests (On Demand)

E2E tests are marked with `@pytest.mark.e2e` and are intended to run only on demand.
They may require real cluster contexts and take significantly longer.

```bash
python -m pytest tests/e2e/ -v -m e2e
```

See `tests/e2e/README.md` for details.

### Release Validation Framework

Framework helper tests are part of the default `./run_tests.sh` flow and should
also be runnable directly when you need a tighter release-framework loop:

```bash
python -m pytest tests/release -q
```

That direct command is a helper-only lane only while no profile is resolved.
`tests/release/conftest.py` takes the profile from `--release-profile` *or*
`ACM_RELEASE_PROFILE`; inherited `PYTEST_ADDOPTS` can also populate the `--release-profile`
option. `./run_tests.sh` deliberately overrides both environment variables with empty values for
its internal release-helper subprocess. Use the direct profile-driven entrypoint below when live
certification is intended.

Live certification requires an explicit profile, supplied by flag or by environment:

```bash
python -m pytest tests/release/test_release_certification.py \
  --release-profile /path/to/release-profile.yaml \
  --release-mode certification
```

Focused reruns are filter-based and use `--release-scenario` / `--release-stream`.
The current harness does not support resuming or rerunning from a previous
artifact directory. Dirty checkouts fail certification-mode runs unless
`--allow-dirty` is supplied; even then, the run remains not certification
eligible.

When a profile defines `release.metadata_files`, the harness validates those
files against `release.expected_version` and records the metadata status/hash in
`manifest.json`. See `docs/development/release-validation-framework.md` for the
full contract.

### Full Real E2E (On Demand)

These commands use live hubs. Each test creates a private directory under the requested artifact root. Add `--log-cli-level INFO` to see the run directory.

Single-cycle real switchover (passive -> secondary):

```bash
python -m pytest tests/e2e/test_e2e_switchover.py::TestE2ESwitchover::test_single_switchover_cycle -v -m e2e \
  --primary-context mgmt1 \
  --secondary-context mgmt2 \
  --e2e-method passive \
  --e2e-old-hub-action secondary \
  --e2e-cycles 1 \
  --e2e-output-dir ./e2e-results
```

Multi-cycle soak with limits:

```bash
python -m pytest tests/e2e/test_e2e_switchover.py::TestE2ESwitchover::test_multi_cycle_switchover -v -m e2e \
  --primary-context mgmt1 \
  --secondary-context mgmt2 \
  --e2e-method passive \
  --e2e-old-hub-action secondary \
  --e2e-cycles 5 \
  --e2e-run-hours 2 \
  --e2e-max-failures 2 \
  --e2e-output-dir ./e2e-results
```

The multicycle test requires one metrics file per requested cycle, so a time limit can end a run before it meets the test's acceptance criteria. Live pytest switchover tests require a fresh run. They reject `--e2e-resume` before connecting to either hub. [Issue #538](https://github.com/tomazb/rh-acm-switchover/issues/538) tracks checkpoint reuse and early-stop reporting.

The method/action matrix selects the row matching the requested method and old-hub action. The secondary rows verify a ready passive Restore and the absence of an active BackupSchedule on the old hub.

For a decommission case, obtain the lab owner’s approval for that run and prepare a disposable hub pair. Select the single matrix row explicitly, for example `TestE2ESwitchover::test_switchover_method_and_action_combinations[full-decommission]` in the same module, and pass `--e2e-method full --e2e-old-hub-action decommission`. Quote the full pytest node ID in the shell. Start fresh for each case. Pytest rejects bulk decommission selections and resumed decommission runs before fixtures execute.

### Historical observations

The following is a recorded observation from a specific lab on a specific date. It is
**not** current support evidence, not a compatibility claim, and not a guarantee about any
other environment. Current supported versions are defined by
[the compatibility authority](../../ansible_collections/tomazb/acm_switchover/docs/compatibility.md).

Example real-cluster validation using the discovery and preflight scripts:

```bash
./scripts/discover-hub.sh --auto --run
```

Observed on 2026-01-28:
- Hubs detected: `mgmt1` (primary) and `mgmt2` (secondary)
- ACM: 2.14.1 on both hubs
- OCP: 4.19.21 on both hubs
- Preflight: **38 checks passed, 0 warnings**

## Test Coverage

### Current Coverage

- **lib/utils.py**: StateManager, Phase enum, helper functions
- **lib/kube_client.py**: KubeClient initialization, CRUD operations, dry-run mode
- **modules/preflight/**: the validator package — `base_validator.py`, `backup_validators.py`,
  `cluster_validators.py`, `import_secret_read.py`, `managed_cluster_rbac.py`, `namespace_validators.py`,
  `version_validators.py`, and `reporter.py`.
  There is no `modules/preflight.py`; the coordinator that drives the package is
  `modules/preflight_coordinator.py`

### Coverage Goals

- **Target**: 80%+ line coverage
- **Critical paths**: 100% coverage for data protection logic
- **Current status**: See coverage report for details

These are goals, not measured results or enforced coverage thresholds. The root CI and
default runner collect line coverage without `--cov-branch` or `--cov-fail-under`; the
repository declares no coverage failure threshold in `setup.cfg`. Collection foundation
lanes do not collect a separate coverage report, and root coverage of imported Collection
helpers does not measure all Ansible task execution. R3-09b in the
[Thermos tracker](../../thermos-resolution-plan.md) owns the reviewed profile/coverage policy.

### Mutation Testing (On Demand)

`requirements-dev.txt` includes `mutmut`, and `setup.cfg` configures the current on-demand
target and test selection. Mutation runs remain manual: neither `./run_tests.sh` nor the
required CI workflows execute them. See [Mutation Testing Notes](mutation-testing-plan.md)
for current usage, the original design handoff, and revision-bound historical baselines.
Recorded survivor counts are not fresh evidence for the current branch.

## Code Quality Tools

Every command in this section is copied from the invocation that actually runs it — the `lint`
and `security` jobs in `.github/workflows/ci-cd.yml`, or `run_tests.sh` where the tool is
local-only. A scoped command that merely looks plausible fails differently from CI, which is
worse than no command at all.

### Flake8 (Style)

CI runs flake8 **twice**, and only the first invocation can fail the build:

```bash
# Blocking: syntax errors and undefined names only.
flake8 . --count --select=E9,F63,F7,F82 --show-source --statistics
# Advisory: --exit-zero means this pass reports style findings and always returns 0.
flake8 . --count --exit-zero --max-complexity=15 --max-line-length=120 --statistics
```

So flake8 proves only that the tree has no syntax errors and no undefined names. The
120-character maximum and the complexity ceiling of 15 are reported, never enforced.

`setup.cfg` also declares `max-line-length = 120` and `max-complexity = 15`, but it is **not**
the governing authority for those numbers and must not be cited as one. CI passes both on the
command line, to the `--exit-zero` invocation, so neither can fail a build via flake8. The value
that can break a build over line length is the one handed to `black --line-length` and
`isort --line-length` below — the same authority [`CONTRIBUTING.md`](../../CONTRIBUTING.md)
names.

That is a statement about those two numbers, not about the file. CI does read `setup.cfg`:
flake8 runs from the repository root and discovers it there, so the `[flake8]` section's
`ignore = E203,E501,W503` and its `exclude` list are both in force. An explicit flag overrides
the one value it names for that invocation; it does not disable config discovery.

Because `setup.cfg:13-29` already excludes `.git`, `__pycache__`, `.venv`, `venv`,
`.worktrees`, `.claude/worktrees`, the `*_cache` directories, `build`, `dist`, `completions`,
`.eggs`, `graphify-out`, `htmlcov`, and `review`, the repository-root `flake8 .` above does not
walk your virtualenv or the other generated trees. That exclusion is flake8's alone: black and
isort get no such list, which is why the commands below name paths explicitly instead of
targeting the root — and why repo-wide formatting stays prohibited on the authority of
[`AGENTS.md`](../../AGENTS.md), independently of what any exclude list happens to cover.

### Pylint (Analysis)

```bash
pylint acm_switchover.py lib/ modules/ --exit-zero --max-line-length=120 \
  --disable=C0103,C0114,C0115,C0116
```

`--exit-zero` again: pylint cannot fail CI. `run_tests.sh` runs the identical command through
its advisory helper, so it cannot fail the local runner either.

### Black (Formatting)

Reproduce CI exactly. The path list below is copied from the `lint` job in
`.github/workflows/ci-cd.yml`. Do not substitute `.`, and do not rely on an editor auto-format
hook, which only touches files edited in your session.

Substituting `.` is prohibited by [`AGENTS.md`](../../AGENTS.md), which is the authority here.
The mechanical reason is narrower than it is sometimes stated: black's built-in default excludes
already cover `.venv/`, `venv/`, `build/`, `dist/`, and the `*_cache` directories, and
`setup.cfg`'s `[isort] skip` covers a similar set for isort. What neither excludes is this
repository's other generated and vendored trees — `completions/` (a protected path),
`.claude/worktrees/` (entire nested checkouts), `graphify-out/`, `htmlcov/`, and `review/`.
Those are what a repo-root run reformats, and `completions/` alone is reason enough.

Check formatting:
```bash
black --check --line-length 120 --diff acm_switchover.py lib modules \
  ansible_collections/tomazb/acm_switchover/plugins \
  ansible_collections/tomazb/acm_switchover/tests tests
```

Auto-format (same paths, without `--check --diff`):
```bash
black --line-length 120 acm_switchover.py lib modules \
  ansible_collections/tomazb/acm_switchover/plugins \
  ansible_collections/tomazb/acm_switchover/tests tests
```

### isort (Import Sorting)

Check imports:
```bash
isort --check-only --profile black --line-length 120 acm_switchover.py lib modules \
  ansible_collections/tomazb/acm_switchover/plugins \
  ansible_collections/tomazb/acm_switchover/tests tests
```

Auto-sort (same paths, without `--check-only`):
```bash
isort --profile black --line-length 120 acm_switchover.py lib modules \
  ansible_collections/tomazb/acm_switchover/plugins \
  ansible_collections/tomazb/acm_switchover/tests tests
```

CI does not currently format `check_rbac.py` or `show_state.py`. This documents what CI does,
not an idealised superset: a scoped command that merely looks plausible fails differently from
CI, which is worse than no command at all.

### MyPy (Type Checking)

Copied from the `lint` job. The collection plugins and collection tests are part of the checked
set, and `--explicit-package-bases` and `--no-strict-optional` are both load-bearing — dropping
either changes what mypy reports:

```bash
mypy --explicit-package-bases acm_switchover.py lib/ modules/ \
  ansible_collections/tomazb/acm_switchover/plugins \
  ansible_collections/tomazb/acm_switchover/tests \
  --ignore-missing-imports --no-strict-optional
```

Root `tests/` is deliberately absent: CI does not type-check it.

## Security Testing

### Bandit (Static Security Analysis)

```bash
bandit --ini .bandit -f json -o bandit-report.json || true
bandit --ini .bandit -f txt
```

The second invocation is the gate; the first only produces the uploaded JSON report and is
neutralised with `|| true`.

Do **not** substitute `bandit --ini .bandit -ll`, which this guide previously documented. `-ll`
filters the report to medium-and-above severity, so it is *weaker* than the CI gate: a
low-severity finding passes locally and then fails CI. Run the unfiltered `-f txt` form above.

### Safety

Safety is not a maintained repository verification gate. The GitHub workflows no longer invoke
`safety scan`, and `safety` remains absent from the repository dependency files. Dependency
vulnerability reporting uses the declared `pip-audit` dependency instead. Reintroducing Safety
would require an explicit CI design, including its installation and authentication contract,
rather than relying on an undeclared executable whose failure can be masked as success.

### Pip-Audit (Supply Chain)

```bash
pip-audit
```

`pip-audit` is declared in `requirements-dev.txt`, so it installs with the maintained development
dependencies. It runs in two places, and neither can fail the overall verification flow:

- **Locally**, `run_tests.sh` invokes bare `pip-audit` through `run_advisory_check`, which prints
  findings and returns 0 regardless.
- **In CI**, the `dependency-check` job of `.github/workflows/security.yml` runs it twice:
  `pip-audit --desc --format json --output pip-audit-report.json || true` produces the uploaded
  artifact, then a bare `pip-audit --desc` produces the log. The second invocation can exit
  non-zero, but the step carries `continue-on-error: true`, so findings remain advisory.

So pip-audit is reported in CI and enforced nowhere. Read the job log or the
`pip-audit-report.json` artifact; a passing job proves nothing about findings.

## CI/CD Integration

### GitHub Actions Workflows

#### CI/CD Pipeline (`.github/workflows/ci-cd.yml`)

Runs on every push and pull request:
- ✅ Unit tests (Python 3.11-3.14)
- ✅ Code quality checks
- ✅ Security scanning
- ✅ Syntax validation
- ✅ Documentation checks
- ✅ `integration-test` job — smoke checks only, despite the job's "Integration Tests (Dry-Run)"
  display name. It captures the flag-only top-level CLI `--help` output and asserts representative
  supported flags are present, prints the version imported from `lib`, and asserts that a freshly
  saved state file contains its expected top-level keys. No dry-run switchover is executed and no
  cluster is contacted, so it proves only that the CLI help surface starts with the expected flags
  and that the state file has the right shape — nothing about switchover behaviour
- ✅ Container build test

#### Security Workflow (`.github/workflows/security.yml`)

Runs daily and on security-related changes:
- 🔒 Dependency vulnerability scanning
- 🔒 Static code security analysis
- 🔒 Secrets detection
- 🔒 Container image scanning
- 🔒 SBOM generation
- 🔒 License compliance

### Viewing CI/CD Results

1. Go to repository on GitHub
2. Click "Actions" tab
3. Select workflow run
4. View job results and artifacts

### Downloading Artifacts

- Coverage reports
- Security scan results
- SBOM files
- License reports

## Test Development Guidelines

### Writing New Tests

1. **Create test file**: `tests/test_<module>.py`
2. **Import dependencies**:
   ```python
   import unittest
   from unittest.mock import MagicMock, patch
   ```
3. **Create test class**:
   ```python
   class TestMyModule(unittest.TestCase):
       def setUp(self):
           # Set up fixtures
       
       def test_feature(self):
           # Test implementation
   ```

### Test Naming Conventions

- Test files: `test_<module>.py`
- Test classes: `Test<ClassName>`
- Test methods: `test_<feature>_<scenario>`

Examples:
- `test_state_manager_initial_state`
- `test_kube_client_dry_run_mode`
- `test_preflight_namespace_missing`

### Mocking Guidelines

Use mocks for external dependencies:
- Kubernetes API calls
- File system operations
- Network requests

Example:
```python
@patch('lib.kube_client.client.CoreV1Api')
def test_namespace_exists(self, mock_api):
    mock_instance = mock_api.return_value
    mock_instance.read_namespace.return_value = MagicMock()
    
    client = KubeClient()
    result = client.namespace_exists("test-ns")
    
    self.assertTrue(result)
```

### Test Data

Use fixtures for test data:
```python
def setUp(self):
    self.mock_mch = {
        "status": {"currentVersion": "2.12.0"}
    }
```

### Collection test-only variables (not operator inputs)

The collection R4-04 integration and scenario tests shorten waits and pre-seed reads through
the variables below. They are test seams, not part of the operator variable surface in
[`variable-reference.md`](../../ansible_collections/tomazb/acm_switchover/docs/variable-reference.md):
do not set them in an operator run.

| Variable | Used by | Default when unset |
| --- | --- | --- |
| `_acm_restore_poll_delays` | `roles/activation/tasks/wait_for_restore.yml`, `activate_restore.yml` (completion and deletion polls) | `[0] + [10] * 12 + [30] * 56` |
| `_acm_mc_reconcile_pause_seconds` | `roles/post_activation/tasks/verify_managed_clusters.yml` (pause before readiness reconciliation) | `30` |
| `_acm_mc_readiness_poll_delays` | `roles/post_activation/tasks/verify_managed_clusters.yml` (bounded readiness wait) | `[0] + [30] * 20` |
| `_acm_cleanup_poll_delays` | `roles/finalization/tasks/cleanup_journaled_restore.yml` (absence poll waits) | the shared `cleanup_schedule` poll delays |
| `_acm_cleanup_poll_timeout` | `roles/finalization/tasks/cleanup_journaled_restore.yml` (elapsed absence-poll deadline) | the shared `cleanup_schedule` poll timeout (300 seconds) |
| `acm_switchover_test_overrides.migration_reads` | `roles/activation/tasks/strict_read.yml` and `read_frozen_backups.yml` (pre-seeded strict-read results keyed by read; preflight's primary ManagedCluster read uses key `primary_managedclusters`, its `thanos-object-storage` Secret read `secondary_observability_object_storage_secret`) | none; honoured only in `dry_run` and `validate`, so an executing run always reads the live hub |
| Legacy `acm_primary_*_info` and `acm_secondary_*_info` preflight inventories | `roles/preflight/tasks/discover_resources.yml` | API read. Fixtures apply only to explicit `dry_run` or `validate`. |

Preflight execution fixtures serve the required Kubernetes API discovery and resource
LISTs on loopback. Native check mode with execution mode `execute` uses the same reads.

## Manual Integration Testing

### Dry-Run Testing

Test against real clusters without making changes. The CLI is flag-only — there is no
`switchover` subcommand:

```bash
python acm_switchover.py \
  --primary-context prod-hub \
  --secondary-context dr-hub \
  --method passive \
  --old-hub-action secondary \
  --dry-run
```

### Validate-Only Mode

Run pre-flight checks only:

```bash
python acm_switchover.py \
  --primary-context prod-hub \
  --secondary-context dr-hub \
  --method passive \
  --old-hub-action secondary \
  --validate-only
```

Both modes prove that inputs validate. Both also do real work when you give them real contexts:
`lib/runtime_bootstrap.initialize_clients` builds actual `KubeClient` instances, hub identities
are read from the live clusters, and the preflight coordinator performs live discovery —
namespace probes, RBAC permission checks, and ACM/OADP version detection. So neither mode is
purely offline.

What they do not prove differs:

- `--validate-only` returns as soon as preflight finishes
  (`lib/operation_runners.py` dispatches to `run_validate_only_preflight` in `lib/workflow.py`).
  It therefore proves nothing about whether the later planned actions resolve — those phases are
  never entered.
- `--dry-run` walks the phase flow but routes every mutation through `KubeClient`'s synthetic
  returns, and still logs a simulated completion message on success.

Neither mode is certification evidence, and neither substitutes for surface 8 or 9.

### Test Clusters

Use non-production clusters for testing:
- Development clusters
- Lab environments
- Kind/Minikube clusters

## Troubleshooting Tests

### Import Errors

Ensure parent directory in path:
```python
import sys
import os
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..')))
```

### Mock Issues

Verify mock paths match actual imports:
```python
# If code imports: from lib.kube_client import KubeClient
# Mock as: @patch('lib.kube_client.config')
```

### Coverage Gaps

Identify uncovered code:
```bash
coverage report -m
coverage html
open htmlcov/index.html
```

## Future Testing Enhancements

### Planned Improvements

- Test-selection, missing-file skips, and stale inventories: [#268](https://github.com/tomazb/rh-acm-switchover/issues/268).
- Hypothesis CI profile enforcement and coverage policy: R3-09b in the [Thermos tracker](../../thermos-resolution-plan.md).
- Stateful, crash-consistency, differential parity, race, and later controller-owned live resilience/soak testing: the [TST program #225](https://github.com/tomazb/rh-acm-switchover/issues/225) and [foundation](../testing/tst-00-advanced-safety-testing-foundation.md).
- Release certification sequencing and remaining framework work: [#121](https://github.com/tomazb/rh-acm-switchover/issues/121) and the [release framework authority](release-validation-framework.md).

These are links to pending work, not active gates or authorization to implement the tracked
slices. Issue trackers own current disposition. Execution-environment smoke testing is also
not part of the current foundation workflow. It tests the checkout, builds an archive, checks
the archive's contents and syntax-checks the playbooks from an installed copy; nothing from the
installed copy is executed. The [compatibility authority](../../ansible_collections/tomazb/acm_switchover/docs/compatibility.md)
states the execution environment's evidence tier.

### Test Environment Setup

For full integration testing:
1. Set up two test ACM hubs
2. Configure OADP on both
3. Set up managed clusters
4. Configure passive sync
5. Run full switchover test

## Contributing Tests

When contributing code:
1. Write tests for new features
2. Exercise negative safety behavior and inspect coverage against the goals above
3. Run the complete relevant gate set required by the [AGENTS.md verification matrix](../../AGENTS.md#verification-matrix-by-changed-surface)
4. Update this guide if needed

See [CONTRIBUTING.md](../../CONTRIBUTING.md) for details.

## Questions and Support

- Check existing tests for examples
- Review test output carefully
- Use verbose mode: `pytest -vv`
- Check CI/CD logs for failures

---

**Last Updated**: 2026-10-29
