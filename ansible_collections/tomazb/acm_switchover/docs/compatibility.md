# Compatibility and Support Policy

This document is the **single authority** for what `tomazb.acm_switchover`
supports. Collection metadata, dependency constraints, the CI matrix, and the
execution-environment build input are all derived from the values stated here,
and `tests/unit/test_compatibility_contract.py` fails if any of them drift apart
from this document.

Externally changing facts are dated. See [Upstream sources](#upstream-sources).

## Support tiers

Support claims in this repository mean one of exactly three things.

| Tier | Meaning |
| --- | --- |
| **Repository-tested** | A CI lane in `.github/workflows/ansible-collection-foundation.yml` runs the collection's unit, integration, scenario, playbook-syntax, and build checks against this exact combination on every pull request and on every push to `main`, `ansible`, and `release-2.0`. |
| **Upstream-compatible, not repository-tested** | Permitted by the collection's declared metadata and by upstream support statements, but not exercised by any lane here. Expected to work; not evidence. |
| **Formally certified** | **Nothing. No certification claim is made.** See [Certification](#certification). |

## Supported versions

### `ansible-core`

Declared in `meta/runtime.yml` as `requires_ansible: ">=2.16.0,<2.22"`.

| `ansible-core` | Tier | Notes |
| --- | --- | --- |
| 2.15 and older | **Not supported** | Below the floor. EOL upstream since November 2024, and `kubernetes.core` 6.x refuses it. |
| 2.16 | **Repository-tested** (`min` lane) | The default `ansible-core` of AAP 2.5, 2.6, and 2.7. EOL upstream since July 2025, but maintained downstream by Red Hat for the RHEL 8 lifecycle. Supported here because AAP operators run it, not because upstream still ships fixes for it. |
| 2.17 – 2.20 | Upstream-compatible, not repository-tested | Inside the declared range; no lane runs them. |
| 2.21 | **Repository-tested** (`current` and `newest-python` lanes) | Latest upstream stable. |
| 2.22 and newer | **Not supported** | Above the ceiling; still in development upstream. |

"Supported" means **both** conditions: repository-tested, *and* permitted by
upstream metadata. The intermediate versions above meet only the second and are
labelled accordingly.

### `kubernetes.core`

Declared identically in `requirements.yml` and `galaxy.yml` as
`kubernetes.core: ">=6.0.0,<7.0.0"`.

Every 6.x release declares `requires_ansible: ">=2.16.0"`, so the constraint is
satisfiable on every lane. The upper bound excludes an unreleased 7.x from being
resolved into a lane that has never validated it.

Resolution is **bounded, not pinned**: each lane installs the newest release
inside the bound, and the guardrail test proves the resolved release accepts that
lane's `ansible-core`. Pinning an exact version would conceal upstream floor
changes rather than detect them — `kubernetes.core` raised its floor inside a
patch release (5.4.3 declared `>=2.15.0`, 5.4.4 declared `>=2.16.0`), so floor
changes are not confined to major bumps.

### Python

Control-node Python follows from the `ansible-core` lane; the collection declares
no Python requirement of its own.

| Lane | `ansible-core` | Control-node Python supported upstream | Lane Python |
| --- | --- | --- | --- |
| `min` | `2.16.*` | 3.10 – 3.12 | **Python 3.11** |
| `current` | `2.21.*` | 3.12 – 3.14 | **Python 3.12** |
| `newest-python` | `2.21.*` | 3.12 – 3.14 | **Python 3.14** |

The two upstream ranges intersect only at 3.12, so **3.12 is the only Python
version that could run both `ansible-core` series**. The lanes deliberately do not
all use it: running `min` on 3.11, `current` on 3.12 and `newest-python` on 3.14
means the matrix covers three interpreters instead of one, and 3.11 is the Python
that AAP's `ansible-core` 2.16 execution environments ship. Consolidating the lanes
on 3.12 would be a valid choice; it would trade interpreter coverage for a smaller
matrix.

`newest-python` is a third lane rather than a move of `current` to 3.14 (#428):
3.12 is the Python that the shipped `execution-environment.yml` selects, and
`current` is the only lane that runs `ansible-core` 2.21 on it. Moving `current` to
3.14 would leave that interpreter untested.

Note that 3.11 is a valid Python for the `min` lane only. It is below the floor
of `ansible-core` 2.21, so it cannot serve the `current` lane — which is why the
workflow's previous hard-coded `python-version: "3.11"` could not have been
carried forward unchanged.

The execution environment is a separate case: it must satisfy the *whole*
declared range from a single interpreter, so it pins 3.12 (see
[Execution environment](#execution-environment)).

The repository's Python CLI targets 3.11 – 3.14 (`setup.cfg`, `.github/workflows/ci-cd.yml`).
That is a separate surface and is unaffected by this policy.

The execution environment stays on Python 3.12, and so does the Python CLI
container image (UBI 9, Python 3.12); neither changes for the 3.14 lane.

### Python `kubernetes` client

The two form factors declare **different** client floors (operator decision on #358,
2026-10-16). This is a dependency support boundary only; runtime behaviour and parity are
unchanged.

| Form factor | Declared in | Floor | Lowest final release admitted | CI job (`.github/workflows/ci-cd.yml`) |
| --- | --- | --- | --- | --- |
| Ansible Collection | `requirements.txt` (this collection) | `kubernetes>=28.0.0` | 28.1.0 | `kubernetes-min-client-collection` |
| Python CLI | repository-root `requirements.txt` | `kubernetes>=29.0.0` | 29.0.0 | `kubernetes-min-client-cli` |

The collection's `kubernetes.core` itself requires only `>=24.2.0`; the collection floor is
a deliberate tightening, not a conflict. There is no `kubernetes` 28.0.0 final release, so
the lowest client the collection floor admits is 28.1.0, which requires `urllib3<2`.

The repository-root `requirements.txt` also requires `urllib3>=2.6.3,<3`, which 28.1.0
cannot satisfy, so the Python CLI declares `kubernetes>=29.0.0`: every release between the
previous shared floor (28.0.0) and 29.0.0 conflicts with that urllib3 requirement.

Each floor is tested in its own resolved environment:

- `kubernetes-min-client-collection` installs only this collection's `requirements.txt`,
  with the client constrained to exactly 28.1.0, plus ansible-core and Python of the `min`
  lane, the Galaxy dependencies from `requirements.yml` and the test runner. It proves that
  no lower final release satisfies the floor, runs `pip check`, and runs the collection
  unit suite. It then runs the shared R4-06 parity harness
  (`tests/test_r4_06_snapshot_parity.py`, `test_r4_06_endpoint_parity.py`,
  `test_r4_06_kubeconfig_parity.py`), which exercises the collection's real-loader
  klusterlet snapshot, credential, TLS and endpoint cases on 28.1.0. The harness also
  imports the Python CLI's `lib` package, so that step adds only `tenacity` and `rich`,
  under the same client constraint.
- `kubernetes-min-client-cli` installs the complete, unmodified root `requirements.txt` and
  `requirements-dev.txt` with the client constrained to exactly 29.0.0. It proves that
  every release from 28.0.0 up to the floor conflicts with the root urllib3 requirement,
  runs `pip check`, and runs the root suite, including the real-loader regressions.

Both jobs pin `pip` for their proof steps, because those steps read pip's resolver
messages.

`tests/test_ci_guardrails.py` fails when a declared floor, a CI pin or this table disagree.

## Ansible Automation Platform

**No AAP combination is repository-tested.** This repository runs no AAP job and
builds no execution-environment image.

| AAP | Default `ansible-core` | Tier |
| --- | --- | --- |
| 2.7 | 2.16 | Upstream-compatible, not repository-tested |
| 2.6 | 2.16 | Upstream-compatible, not repository-tested |
| 2.5 | 2.16 | Upstream-compatible, not repository-tested |
| 2.4 | 2.15 | **Not supported** — below the floor; EUS-only since 2026-07-01 |

AAP 2.5 through 2.7 are listed as upstream-compatible on one specific basis: each
defaults to `ansible-core` 2.16, and 2.16 *is* a repository-tested lane. That is
an inference from the tested lane, not a test of AAP itself.

### Execution environment

`execution-environment.yml` is a **build input only. It is not
repository-tested** — no CI lane builds it, and its output is not published.

Its base image is `docker.io/redhat/ubi9:latest`, the subscription-free base used
by the upstream ansible-builder v3 minimal example, with `ansible-core` pinned
explicitly through `dependencies.ansible_core.package_pip` so the EE cannot drift
from the range above.

UBI 9 provides Python **3.9** as the default `python3`, which is below the floor
of every `ansible-core` in the supported range, so the definition also declares
`dependencies.python_interpreter` (`package_system: "python3.12 python3.12-pip"`,
`python_path: /usr/bin/python3.12`). Ansible Builder installs
both RPMs through its generated base-stage interpreter package command before it
bootstraps pip or constructs the builder stage. Declaring `python3.12-pip` only
in `bindep.txt` is too late because bindep packages are processed in the final
stage. Python 3.12 is used because it is the only version supported by every core
in the range. Verified on
`docker.io/redhat/ubi9:latest` (2026-08-10): the default interpreter reports
Python 3.9.25, `python3.12`/`python3.12-pip` are available from
`ubi-9-appstream-rpms`, and `python3.12 -m pip install "ansible-core>=2.16,<2.22"`
resolves 2.21.2.

AAP operators should substitute their entitled `ee-minimal-rhel9` base for their
AAP version, which already ships a supported `ansible-core`.

The previous base image, `quay.io/ansible/ansible-runner:stable-2.15-latest`, did
not exist: that quay repository has been unmaintained since 2022, its newest tag
is `stable-2.12-latest`, and it now directs users to `ansible-builder >= 3.0`.

**Why UBI 9 and not UBI 10.** UBI 10 would be simpler: its default `python3` is
already 3.12.13, so the `python_interpreter` override and the `python3.12-pip`
system dependency would both be unnecessary. It was rejected deliberately. Every
currently supported AAP version ships a **RHEL 9**-based `ee-minimal` on
`ansible-core` 2.16, which is exactly the base this document tells operators to
substitute; a RHEL 10 reference base would correspond to no supported AAP
execution environment. The two are also mutually exclusive rather than a
preference: UBI 10 publishes no `python3.12` or `python3.12-pip` package, so this
definition would fail there, and the UBI 10 form would fail on UBI 9. Verified
2026-08-10 on `docker.io/redhat/ubi10:latest` (RHEL 10.2): `python3` is 3.12.13,
`python3-pip` serves it, `ansible-core` resolves to 2.21.3, and
`dnf list available python3.12` returns no matching packages. Revisit this when
AAP ships a RHEL 10 execution environment.

**Build status.** The definition was built once out-of-band on 2026-08-10 with
`ansible-builder` 3.1.1 and podman, and the resulting image runs `ansible-core`
2.21.3 with `kubernetes.core` 6.5.0 and python `kubernetes` 36.0.3 — all inside
the ranges declared above. That was a one-off local check, **not** a CI lane, so
the EE stays in the *upstream-compatible, not repository-tested* tier: nothing
re-verifies it when the base image, its packages, or the declared ranges change.
Treat the tier, not this note, as the support claim.

### Certification

**No formal certification claim is made for this collection.** Red Hat Certified
Collection status is a partner program requiring a shared statement of support
between Red Hat and the partner, a granted Automation Hub namespace, and
Red Hat-side acceptance. It cannot be self-asserted by publishing code, and none
of those steps has been taken here.

## CI lanes

Every lane runs on every pull request and on every push to `main`, `ansible`, and `release-2.0`.
Two `ansible-core` series are sufficient because compatibility risk in a bounded
range is concentrated at its endpoints: the floor is where dependency resolution
fails, and the newest series is where upstream behaviour changes land. The newest
series runs twice, on Python 3.12 and on Python 3.14 (see [Python](#python)).

| Lane | `ansible-core` | Python | Purpose |
| --- | --- | --- | --- |
| `min` | `2.16.*` | 3.11 | the declared floor and the AAP default |
| `current` | `2.21.*` | 3.12 | the newest tested series, on the execution environment's Python |
| `newest-python` | `2.21.*` | 3.14 | the newest tested series on the newest Python it supports |

Each lane runs: dependency resolution, the compatibility guardrail, unit tests,
integration tests, scenario tests, playbook syntax checks for every shipped
playbook, the collection archive build, a check of the archive's contents
against the tracked collection files, and a syntax check of every playbook from
an installed copy of the archive.

### Unsupported-version warnings are failures

`ansible-playbook` prints `Collection kubernetes.core does not support Ansible
version X` and continues, so an incompatible resolution can pass CI unnoticed.
That is the defect this policy exists to close, and two independent mechanisms
prevent it:

1. **Guardrail test** (primary). After `ansible-galaxy collection install`,
   `test_resolved_kubernetes_core_supports_the_running_ansible_core` reads the
   *installed* `kubernetes.core` `meta/runtime.yml` and asserts the lane's
   running `ansible-core` satisfies it. This evaluates the same condition Ansible
   evaluates, as an assertion, so it also catches an upstream floor bump the
   moment it is resolved.
2. **Syntax-check backstop.** The syntax-check step tees its output to a file and
   fails the lane if it matches `does not support Ansible version`, for any
   collection including transitively resolved ones.

## Local validation

These commands cover the same surfaces as the CI lanes, in the same order.

```bash
# 1. Resolve dependencies exactly as a lane does
ansible-galaxy collection install -r ansible_collections/tomazb/acm_switchover/requirements.yml

# 2. Compatibility guardrail (metadata, EE, CI matrix, resolved dependency). This dedicated step
#    runs serially; the same file is collected again by the parallel unit run in step 3.
export ANSIBLE_COLLECTIONS_PATH="$PWD:$HOME/.ansible/collections"
PYTHONPATH=. python -m pytest \
  ansible_collections/tomazb/acm_switchover/tests/unit/test_compatibility_contract.py -q

# 3. Unit tests (parallel under pytest-xdist, as in CI)
PYTHONPATH=. python -m pytest ansible_collections/tomazb/acm_switchover/tests/unit/ -q \
  -n auto --dist worksteal

# 4. Integration tests (parallel, as in CI), then scenario tests (serial, as in CI)
PYTHONPATH=. python -m pytest ansible_collections/tomazb/acm_switchover/tests/integration/ -q \
  -n auto --dist worksteal
PYTHONPATH=. python -m pytest ansible_collections/tomazb/acm_switchover/tests/scenario/ -q

# 5. Playbook syntax checks, for every shipped playbook
for playbook in ansible_collections/tomazb/acm_switchover/playbooks/*.yml; do
  ansible-playbook "$playbook" --syntax-check
done

# 6. Collection archive build, content check, and syntax checks from an installed copy
# --force installs the archive also when another directory on the collections path holds the same version.
dist="$(mktemp -d)"; installed="$(mktemp -d)"
(cd ansible_collections/tomazb/acm_switchover && \
   ansible-galaxy collection build --output-path "$dist")
python scripts/release/check_collection_archive.py "$dist"/tomazb-acm_switchover-*.tar.gz &&
(export ANSIBLE_COLLECTIONS_PATH="$installed:$HOME/.ansible/collections"
 ansible-galaxy collection install --force "$dist"/tomazb-acm_switchover-*.tar.gz -p "$installed" || exit 1
 cd "$installed"
 for playbook in ansible_collections/tomazb/acm_switchover/playbooks/*.yml; do
   ansible-playbook "$playbook" --syntax-check || exit 1
 done)
```

**Reproducing a specific lane.** The repository's root development environment
(`requirements-dev.txt`) contains no Ansible, so each lane needs its own
environment. For the `min` lane:

```bash
python3.11 -m venv .venv-lane-min
source .venv-lane-min/bin/activate
pip install "ansible-core==2.16.*" pytest "pytest-xdist>=3.2.1,<4" PyYAML "kubernetes>=28.0.0"

# The collection dependencies must be resolved again inside this environment:
# a lane is defined by its ansible-core *and* what that core resolves.
ansible-galaxy collection install -r ansible_collections/tomazb/acm_switchover/requirements.yml
export ANSIBLE_COLLECTIONS_PATH="$PWD:$HOME/.ansible/collections"
```

Then run steps 2 – 6 above unchanged; that is the full `min` lane. The `current`
lane is the same with Python 3.12 and `ansible-core==2.21.*`, and the
`newest-python` lane with Python 3.14 and `ansible-core==2.21.*`.

The repository-root `requirements.txt` and `requirements-dev.txt` declare no
`ansible-core`: root test jobs run without Ansible. The root parity tests that need
the real engine (`tests/ansible_engine/`) run in the `ansible-engine-parity` job of
`ci-cd.yml`, on the same `min`, `current` and `newest-python` lanes as the table above, with the root
`requirements.txt` plus that lane's `ansible-core`.

**Scope of this section.** The commands above reproduce the *collection* lanes in
`ansible-collection-foundation.yml`. They are not the repository's whole test
surface: the root suite (`python -m pytest tests/ --ignore=tests/release --ignore=tests/ansible_engine -q -m "not e2e"`) runs in `ci-cd.yml` on its
own Python matrix, and it includes `tests/test_ci_guardrails.py`, which asserts
properties of the collection workflow itself. Run the root suite as well when
changing this workflow or the policy constants.

## Collection version lifecycle

The collection's `galaxy.yml` `version` **follows the repository-wide release
version**; it does not have an independent release lifecycle. This is a
deliberate decision, not a coincidence of both currently reading the same value.

`tests/unit/test_collection_metadata.py` enforces it, asserting equality between
`galaxy.yml`, `lib/__init__.py`'s `__version__`, the Helm chart, and five further
release surfaces. Changing this coupling requires reworking that test and
defining a separate collection release process.

## Upstream sources

All accessed **2026-08-10**. These facts change; re-verify them when revising
this document.

| Fact | Source |
| --- | --- |
| `ansible-core` GA/EOL dates and control-node Python per version. 2.15 EOL Nov 2024, 2.16 EOL Jul 2025, 2.17 EOL Nov 2025, 2.18 EOL May 2026, 2.19 EOL Nov 2026, 2.21 latest stable, 2.22 in development. No upstream LTS track. | <https://docs.ansible.com/ansible-core/devel/reference_appendices/release_and_maintenance.html> |
| AAP lifecycle: 2.7 and 2.6 in full support, 2.5 in maintenance, 2.4 EUS-only since 2026-07-01. | <https://access.redhat.com/support/policy/updates/ansible-automation-platform> |
| AAP default `ansible-core` per release (2.16 for AAP 2.5/2.6/2.7; 2.15 for AAP 2.4). | <https://access.redhat.com/support/policy/updates/ansible-automation-platform-execution-environments> |
| `kubernetes.core` `requires_ansible` by release, and the 5.4.3 → 5.4.4 floor bump. | Galaxy v3 API collection versions endpoint, and `https://raw.githubusercontent.com/ansible-collections/kubernetes.core/<tag>/meta/runtime.yml` |
| `quay.io/ansible/ansible-runner` is unmaintained; newest tag `stable-2.12-latest`, last modified 2022-04-29; `stable-2.15-latest` does not exist. | <https://quay.io/api/v1/repository/ansible/ansible-runner> |
| ansible-builder v3 definition schema and its minimal example base image. | <https://docs.ansible.com/projects/builder/en/latest/definition/> |
| Red Hat certification requirements for Ansible Certified Content. | <https://access.redhat.com/articles/4916901> |

## ACM, MCE and OpenShift

Both form factors, the Python CLI and this collection, accept the same ACM minors
from the same contract table (`ACM_MINOR_CONTRACTS` in `lib/migration_evidence.py`
and `plugins/module_utils/migration_evidence.py`; the Bash scripts' list follows
it). Any other minor, including ACM 2.11, 2.12, 2.13 and a future 5.1, is refused
at preflight with `unknown_acm_minor`, before any change. This section states no MCE
or OpenShift version of its own: the tool reads the ACM version only, and the hubs
should run the MCE and OpenShift versions Red Hat supports with that ACM release.

| ACM minor | Tier | Pinned cluster-backup-operator commit (z-stream) | Controller contract | Evidence |
| --- | --- | --- | --- | --- |
| 2.14 (2.14.2 or later) | Upstream-compatible, not repository-tested | `f424f4229a1ad8d53de07ca699d09cc6c1f339cc` (2.14.7) | `legacy_2_12_2_16` | controller contract fixture-tested against pinned source (shared vectors, both form factors); not lab-validated (#424) |
| 2.15 | Upstream-compatible, not repository-tested | `7359da0b03282cd16da6a0ffb5a9d583a08e9e65` (2.15.9) | `legacy_2_12_2_16` | controller contract fixture-tested against pinned source (shared vectors, both form factors); not lab-validated (#424) |
| 2.16 | Upstream-compatible, not repository-tested | `7605595e002b86d0fa50afe3390b302269205254` (2.16.7) | `legacy_2_12_2_16` | controller contract fixture-tested against pinned source (shared vectors, both form factors); not lab-validated (#424) |
| 2.17 | Upstream-compatible, not repository-tested | `0538731187d36fd7d033515600a9674039a0c559` (2.17.4) | `active_2_17` | controller contract fixture-tested against pinned source (shared vectors, both form factors); not lab-validated (#424) |
| 5.0 | Upstream-compatible, not repository-tested | `a92dcaa6803cf9a05f97390b371145c7dc19b1ab` (5.0.1) | `active_2_17` | controller contract fixture-tested against pinned source (shared vectors, both form factors); not lab-validated (#424) |

- **Identical versions.** Both hubs must run the identical ACM version, z-stream
  included (for example 2.17.4 on both). Two hubs on the same minor but different
  z-streams are refused at preflight.
- **Pins.** Each pin is the controller commit of the minor's newest shipped z-stream
  on **2026-12-01**, traced through Red Hat's container catalog. The design and the
  review evidence are
  [`docs/plans/2026-12-01-r4-04-acm-contract-matrix-2-0-amendment.md`](../../../../docs/plans/2026-12-01-r4-04-acm-contract-matrix-2-0-amendment.md)
  §2–§3.
- **ACM 2.14 means 2.14.2 or later.** ACM 2.14.0 and 2.14.1 predate upstream fix
  #1449 (`61f359c`): their controller gives a `full_restore` credentials restore the
  activation-only label selector, so it restores only activation-labelled
  credentials. The tool does not detect the z-stream; upgrade to 2.14.2 or later
  first.
- **Residual risk.** The tool checks the ACM minor, not the z-stream. A z-stream
  released after 2026-12-01 has not been source-reviewed. Z-streams are reviewed
  only when a minor is added to the set, so a controller change in a later z-stream
  of an accepted minor would go unnoticed until then.
- **Contract names are historical identifiers.** `legacy_2_12_2_16` and
  `active_2_17` name the controller models first pinned at those snapshots, not
  version ranges: `legacy_2_12_2_16` serves 2.14–2.16 and `active_2_17` serves 2.17
  and 5.0. They are recorded in migration journals and are not renamed.

## Change process

Changing any supported version means changing this document **and** the surfaces
derived from it, in the same commit:

- `meta/runtime.yml` — `requires_ansible`
- `requirements.yml` and `galaxy.yml` — the `kubernetes.core` constraint, identical in both
- `execution-environment.yml` — the `ansible_core` pin
- `.github/workflows/ansible-collection-foundation.yml` — the lane matrix
- `tests/unit/test_compatibility_contract.py` — the policy constants
- `CHANGELOG.md` — under `[Unreleased]`, because the supported contract changed

The guardrail tests fail on any partial update, which is the point.
