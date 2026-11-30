"""Exercise run_tests.sh in a disposable project with no operational tests."""

import os
import shutil
import stat
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]


@pytest.fixture
def run_probe(tmp_path):
    # Skip dependency installation, linters and compilation. For negative cases
    # record the pytest handoff without allowing pytest to touch the target.
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for tool in ("pip", "flake8", "pylint", "black", "isort", "mypy", "bandit", "pip-audit"):
        (bin_dir / tool).symlink_to(shutil.which("true"))
    setup = tmp_path / "probe.bash"
    setup.write_text("""
python() {
    if [[ "$1 $2" = "-m pytest" ]]; then
        echo "$3" >> calls
        if [[ "$RECORD_ONLY" = 0 ]]; then "$PROBE_PYTHON" "$@"; fi
    elif [[ "$1" != "-m" || "$2" != "py_compile" ]]; then
        "$PROBE_PYTHON" "$@"
    fi
}
""")

    def run(*, e2e=True, record_only=False, output=None, login="probe-user"):
        calls = tmp_path / "calls"
        calls.write_text("")
        env = {
            "LOGNAME": login,
            "USER": "different-user",
            "PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
            "HOME": str(tmp_path),
            "VIRTUAL_ENV": sys.prefix,
            "BASH_ENV": str(setup),
            "PROBE_PYTHON": sys.executable,
            "PYTHONPATH": str(REPO),
            "PYTEST_DEBUG_TEMPROOT": str(tmp_path),
            "PYTEST_XDIST_AUTO_NUM_WORKERS": "1",
            "PYTEST_ADDOPTS": "--strict-markers",
            "ACM_RELEASE_PROFILE": "unused-probe-profile",
            "RECORD_ONLY": str(int(record_only)),
            "RUN_E2E": str(int(e2e)),
        }
        if output is not None:
            env["E2E_OUTPUT_DIR"] = str(output)
        result = subprocess.run(
            [REPO / "run_tests.sh"], cwd=tmp_path, env=env, capture_output=True, text=True, timeout=180
        )
        return result, calls.read_text().splitlines()

    return run


@pytest.mark.parametrize("lane", ["outer", "ordinary-user", "e2e", "e2e-user"])
@pytest.mark.parametrize("kind", ["symlink", "dangling", "file", "foreign-owner"])
def test_unsafe_root_rejected_before_pytest(tmp_path, run_probe, lane, kind):
    outer = tmp_path / f"acm-pytest-{os.getuid()}"
    path = outer
    if lane.startswith("e2e"):
        path = outer / "e2e"
    if lane.endswith("-user"):
        path = path / "pytest-of-probe-user"
    path.parent.mkdir(parents=True, exist_ok=True)

    external = tmp_path / "other-project"
    external.mkdir(mode=0o750)
    external.chmod(0o750)
    sessions = external if lane.endswith("-user") else external / "pytest-of-probe-user"
    sessions.mkdir(exist_ok=True)
    for number in range(4):
        session = sessions / f"pytest-{number}"
        session.mkdir()
        (session / "retained").write_bytes(bytes([number]))

    def snapshot():
        return {
            entry: (stat.S_IMODE(entry.stat().st_mode), entry.read_bytes() if entry.is_file() else None)
            for entry in (external, *external.rglob("*"))
        }

    before = snapshot()
    missing = tmp_path / "missing"
    if kind == "symlink":
        path.symlink_to(external)
    elif kind == "dangling":
        path.symlink_to(missing)
    elif kind == "file":
        path.write_bytes(b"regular file")
    else:
        if os.geteuid() != 0:
            pytest.skip("creating a foreign-owned directory requires chown")
        path.mkdir()
        os.chown(path, 1, -1)
        path.chmod(0o755)

    result, calls = run_probe(record_only=True)
    assert "tests/e2e/" not in calls, calls
    if lane in ("outer", "ordinary-user"):
        assert not calls
    assert result.returncode != 0
    assert str(path) in result.stderr
    assert snapshot() == before
    assert not missing.exists()
    if kind == "file":
        assert path.read_bytes() == b"regular file"
    if kind == "foreign-owner":
        assert stat.S_IMODE(path.stat().st_mode) == 0o755


def test_per_user_name_must_be_a_single_component(run_probe):
    result, calls = run_probe(record_only=True, login="nested/name")
    assert result.returncode != 0
    assert not calls
    assert "single path component" in result.stderr


def test_passing_e2e_manifest_survives_ordinary_runner(tmp_path, run_probe):
    # The runner executes its original pytest commands against only these tiny
    # suites. Use the repository's E2E configuration and manifest writer.
    tests = tmp_path / "tests"
    (tests / "release").mkdir(parents=True)
    (tests / "e2e").mkdir()
    shutil.copyfile(REPO / "tests/e2e/conftest.py", tests / "e2e/conftest.py")
    (tests / "test_unit.py").write_text('def test_pass(tmp_path):\n    (tmp_path / "unit-artifact").touch()\n')
    (tests / "release/test_helper.py").write_text(
        "import os\ndef test_pass(tmp_path):\n"
        '    assert not os.environ.get("ACM_RELEASE_PROFILE")\n'
        '    assert not os.environ.get("PYTEST_ADDOPTS")\n'
        '    (tmp_path / "release-artifact").touch()\n'
    )
    (tests / "e2e/test_manifest.py").write_text(
        "import pytest\nfrom tests.e2e.orchestrator import E2EOrchestrator\n"
        "@pytest.mark.e2e\ndef test_manifest(e2e_config):\n"
        "    E2EOrchestrator(e2e_config)._write_manifest()\n"
    )
    result, _ = run_probe()
    assert result.returncode == 0, result.stdout + result.stderr
    outer = tmp_path / f"acm-pytest-{os.getuid()}"
    e2e = outer / "e2e"
    (manifest,) = e2e.rglob("manifest.json")
    contents = manifest.read_bytes()
    assert stat.S_IMODE(outer.stat().st_mode) == stat.S_IMODE(e2e.stat().st_mode) == 0o700

    per_user_dirs = [root / "pytest-of-probe-user" for root in (outer, e2e)]
    assert manifest.is_relative_to(per_user_dirs[1])
    for directory in per_user_dirs:
        directory.chmod(0o755)
    e2e.chmod(0o755)
    explicit = tmp_path / "explicit-output"
    result, _ = run_probe(output=explicit)
    assert result.returncode == 0, result.stdout + result.stderr
    assert stat.S_IMODE(e2e.stat().st_mode) == 0o700
    assert all(stat.S_IMODE(directory.stat().st_mode) == 0o700 for directory in per_user_dirs)
    assert len(list(explicit.rglob("manifest.json"))) == 1

    result, calls = run_probe(e2e=False)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "tests/e2e/" not in calls
    assert manifest.read_bytes() == contents
    assert not list(outer.rglob("unit-artifact"))
    assert not list(outer.rglob("release-artifact"))
