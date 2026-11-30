#!/bin/bash
# Test runner script for ACM Switchover Automation
# Runs all tests with coverage and generates reports

set -e

echo "======================================"
echo "ACM Switchover - Test Suite"
echo "======================================"
echo ""

# Colors
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
NC='\033[0m' # No Color

# CI-equivalent quality gates fail by default. Set STRICT_QUALITY=0 for a local
# advisory-only quality pass while preserving test execution.
STRICT_QUALITY="${STRICT_QUALITY:-1}"
FLAKE8_JOBS="${FLAKE8_JOBS:-1}"
BLACK_WORKERS="${BLACK_WORKERS:-1}"
PYLINT_PATHS=(acm_switchover.py lib/ modules/)
QUALITY_PATHS=(
    acm_switchover.py
    lib
    modules
    ansible_collections/tomazb/acm_switchover/plugins
    ansible_collections/tomazb/acm_switchover/tests
    tests
)
MYPY_PATHS=(
    acm_switchover.py
    lib/
    modules/
    ansible_collections/tomazb/acm_switchover/plugins
    ansible_collections/tomazb/acm_switchover/tests
)

run_ci_quality_gate() {
    local label="$1"
    shift

    if "$@"; then
        return 0
    fi

    if [ "$STRICT_QUALITY" = "0" ]; then
        echo -e "${YELLOW}${label} reported issues (advisory because STRICT_QUALITY=0).${NC}"
        return 0
    fi

    echo -e "${RED}${label} failed. Set STRICT_QUALITY=0 only for an advisory local run.${NC}"
    return 1
}

run_advisory_check() {
    local label="$1"
    shift

    if "$@"; then
        return 0
    fi

    echo -e "${YELLOW}${label} reported issues (advisory, matching CI exit-zero behavior).${NC}"
    return 0
}

# Use existing virtual environment if active, else prefer .venv then venv
if [ -n "$VIRTUAL_ENV" ]; then
    echo -e "${GREEN}Using active virtualenv: $VIRTUAL_ENV${NC}"
elif [ -d ".venv" ]; then
    echo -e "${GREEN}Activating .venv${NC}"
    source .venv/bin/activate
elif [ -d "venv" ]; then
    echo -e "${GREEN}Activating venv${NC}"
    source venv/bin/activate
else
    echo -e "${YELLOW}No virtualenv found. Creating .venv...${NC}"
    python3 -m venv .venv
    source .venv/bin/activate
fi

# Install dependencies
echo -e "${GREEN}Installing dependencies...${NC}"
pip install -q --upgrade pip
pip install -q -r requirements.txt
pip install -q -r requirements-dev.txt

# The root lane runs without the Ansible engine (#371). Engine parity tests live in
# tests/ansible_engine/ and run in their own environment; see docs/development/testing.md.
python -c 'import importlib.util, sys; sys.exit("ansible is importable, but root test jobs must run without it (#371)" if importlib.util.find_spec("ansible") else 0)'

# Keep pytest's numbered sessions and retention local to this project.
prepare_pytest_root() {
    python - "$1" <<'PY'
import os
import stat
import sys
from pathlib import Path

from _pytest.tmpdir import get_user

root = Path(sys.argv[1])
# Match the installed pytest's login lookup, including its unnamed-user default.
user = get_user() or "unknown"
if "/" in user:
    sys.exit("Unsafe pytest login name: expected a single path component")

os.umask(0o077)
for directory in (root, root / f"pytest-of-{user}"):
    try:
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        info = directory.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid():
            sys.exit(f"Unsafe pytest temporary directory: {directory}")
        directory.chmod(0o700)
    except OSError as error:
        sys.exit(f"Cannot prepare pytest temporary directory {directory}: {error}")
PY
}

pytest_temp_parent=${PYTEST_DEBUG_TEMPROOT:-${TMPDIR:-${TEMP:-${TMP:-/tmp}}}}
pytest_temp_root="$pytest_temp_parent/acm-pytest-$UID"
prepare_pytest_root "$pytest_temp_root"
export PYTEST_DEBUG_TEMPROOT="$pytest_temp_root"

echo ""
echo "======================================"
echo "Running Unit Tests"
echo "======================================"

# E2E tests are on-demand. Release-framework helper tests run as their own
# explicit lane so local verification matches CI structure. Only this lane runs
# under pytest-xdist; the release and E2E lanes below stay serial.
pytest_retention_args=(-o tmp_path_retention_policy=failed -o tmp_path_retention_count=1)
pytest_args=(tests/ --ignore=tests/release --ignore=tests/ansible_engine -v -n auto --dist worksteal --cov=. --cov-report=term-missing --cov-report=html --cov-report=xml -m "not e2e")
pytest_args+=("${pytest_retention_args[@]}")
python -m pytest "${pytest_args[@]}"

echo ""
echo "======================================"
echo "Running Release Framework Tests"
echo "======================================"
# Keep the default runner non-live even if the caller's shell exports a live
# profile directly or injects pytest options through the environment.
# Live certification is invoked explicitly outside this convenience runner.
ACM_RELEASE_PROFILE='' PYTEST_ADDOPTS='' python -m pytest tests/release -q "${pytest_retention_args[@]}"

if [ "${RUN_E2E:-0}" = "1" ]; then
    echo ""
    echo "======================================"
    echo "Running E2E Tests (On Demand)"
    echo "======================================"
    # Preserve successful run evidence separately from ordinary test retention.
    pytest_e2e_root="$pytest_temp_root/e2e"
    prepare_pytest_root "$pytest_e2e_root"
    PYTEST_DEBUG_TEMPROOT="$pytest_e2e_root" python -m pytest tests/e2e/ -v -m e2e --cov=. --cov-append --cov-report=term-missing
fi

echo ""
echo "======================================"
echo "Running Code Quality Checks"
echo "======================================"

echo ""
echo "--- Flake8 (Style Check) ---"
flake8 . --jobs "$FLAKE8_JOBS" --count --select=E9,F63,F7,F82 --show-source --statistics
run_advisory_check "Flake8 full style check" flake8 . --jobs "$FLAKE8_JOBS" --count --exit-zero --max-complexity=15 --max-line-length=120 --statistics

echo ""
echo "--- Pylint (Code Analysis) ---"
run_advisory_check "Pylint" pylint "${PYLINT_PATHS[@]}" --exit-zero --max-line-length=120 --disable=C0103,C0114,C0115,C0116

echo ""
echo "--- Black (Format Check) ---"
run_ci_quality_gate "Black format check" black --check --workers "$BLACK_WORKERS" --line-length 120 "${QUALITY_PATHS[@]}"

echo ""
echo "--- isort (Import Sort Check) ---"
run_ci_quality_gate "isort import check" isort --check-only --profile black --line-length 120 "${QUALITY_PATHS[@]}"

echo ""
echo "--- MyPy (Type Check) ---"
run_ci_quality_gate "MyPy" mypy --explicit-package-bases "${MYPY_PATHS[@]}" --ignore-missing-imports --no-strict-optional

echo ""
echo "======================================"
echo "Running Security Checks"
echo "======================================"

echo ""
echo "--- Bandit (Security Linter) ---"
bandit --ini .bandit -f json -o bandit-report.json || true
run_ci_quality_gate "Bandit security check" bandit --ini .bandit -f txt

echo ""
echo "--- pip-audit (Dependency Vulnerabilities) ---"
run_advisory_check "pip-audit dependency check" pip-audit

echo ""
echo "======================================"
echo "Syntax Validation"
echo "======================================"
python -m py_compile acm_switchover.py
python -m py_compile lib/*.py
python -m py_compile modules/*.py
echo -e "${GREEN}✓ All Python files compile successfully${NC}"

echo ""
echo "======================================"
echo "Test Summary"
echo "======================================"
echo -e "${GREEN}✓ Unit tests completed${NC}"
echo -e "${GREEN}✓ Release framework tests completed${NC}"
echo -e "${GREEN}✓ Coverage report generated: htmlcov/index.html${NC}"
echo -e "${GREEN}✓ Code quality checks completed${NC}"
echo -e "${GREEN}✓ Security checks completed${NC}"
echo ""
echo "To view coverage report, run:"
echo "  open htmlcov/index.html  # macOS"
echo "  xdg-open htmlcov/index.html  # Linux"
echo ""
