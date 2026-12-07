import json
import os
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from tests.release.checks.static_gates import GateCommand, build_default_gate_commands, run_gate_command


def _install_dependency(base, marker):
    root = base / "ansible_collections/kubernetes/core"
    root.mkdir(parents=True)
    (root / "plugin.py").write_text(marker)
    (root / "alias.py").symlink_to("plugin.py")
    (root / "FILES.json").write_text(
        json.dumps({"files": [{"ftype": "file", "name": name} for name in ("plugin.py", "alias.py")]})
    )
    (root / "MANIFEST.json").write_text("{}")
    (root / "unlisted-private").write_text("private")


@pytest.fixture
def sanity_checkout(tmp_path, monkeypatch):
    tool = tmp_path / "ansible-test"
    tool.write_text("#!/bin/sh\nexit 9\n")
    tool.chmod(0o700)
    monkeypatch.setenv("PATH", str(tmp_path) + os.pathsep + os.environ["PATH"])
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    repo = tmp_path / "repo"
    source = repo / "ansible_collections/tomazb/acm_switchover"
    source.mkdir(parents=True)
    (source / ".gitignore").write_text("ignored-private\n")
    (source / "plugin.py").write_text("indexed version")
    (source / "deleted").touch()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    (source / "plugin.py").write_text("working copy")
    (source / "deleted").unlink()
    (source / "new.py").write_text("new module")
    (source / "ignored-private").touch()
    (source / "tests/output").mkdir(parents=True)
    (source / "tests/output/previous").touch()
    gates = build_default_gate_commands(enabled_streams=("ansible",), repo_root=repo, build_output_dir=tmp_path)
    gate = next(g for g in gates if g.gate_id == "collection-ansible-test-sanity")
    return gate, repo, home


@pytest.mark.parametrize(("exitcode", "repo_dependency"), [(0, True), (7, False)])
def test_sanity_runs_current_collection_in_disposable_stage(
    tmp_path, sanity_checkout, exitcode, repo_dependency, monkeypatch
):
    gate, repo, home = sanity_checkout
    _install_dependency(home / ".ansible/collections", "user")
    if repo_dependency:
        _install_dependency(repo, "repo")
    tool = tmp_path / "ansible-test"
    tool.write_text(
        "#!/usr/bin/env python3\n"
        "import os, pathlib, sys\n"
        "p = pathlib.Path.cwd()\n"
        "print(p, flush=True)\n"
        "assert os.environ['ANSIBLE_TEST_CONTENT_ROOT'] == str(p)\n"
        "assert sys.argv[1:] == ['sanity', '--docker', 'default', '-v']\n"
        "assert (p / 'plugin.py').read_text() == 'working copy' and (p / 'new.py').exists()\n"
        "assert not any((p / f).exists() for f in ('ignored-private', 'deleted', 'tests/output'))\n"
        "k = p.parents[1] / 'kubernetes/core'\n"
        f"assert (k / 'alias.py').read_text() == {('repo' if repo_dependency else 'user')!r}\n"
        "assert not (k / 'unlisted-private').exists()\n"
        "(p / 'tests/output').mkdir(parents=True)\n"
        "(p / 'tests/output/result').touch()\n"
        "print('sanity diagnostics', file=sys.stderr)\n"
        f"sys.exit({exitcode})\n"
    )
    monkeypatch.setenv("ANSIBLE_TEST_CONTENT_ROOT", "ambient-content-root")
    supplied = {**os.environ, "ANSIBLE_TEST_CONTENT_ROOT": "supplied-content-root"} if repo_dependency else None
    result = run_gate_command(gate, tmp_path / "evidence", env=supplied)
    assert os.environ["ANSIBLE_TEST_CONTENT_ROOT"] == "ambient-content-root"
    if supplied is not None:
        assert supplied["ANSIBLE_TEST_CONTENT_ROOT"] == "supplied-content-root"
    assert result.required and result.returncode == exitcode
    assert Path(result.stderr_path).read_text().strip() == "sanity diagnostics"
    staged = Path(Path(result.stdout_path).read_text().strip())
    assert staged != gate.cwd and not staged.exists()
    assert [p.name for p in (gate.cwd / "tests/output").iterdir()] == ["previous"]


def test_sanity_missing_dependency_is_recorded(tmp_path, sanity_checkout):
    gate, _, _ = sanity_checkout
    result = run_gate_command(gate, tmp_path / "evidence")
    assert result.required and result.status == "failed"
    assert "ansible-galaxy collection install -r" in Path(result.stderr_path).read_text()


def test_sanity_refuses_external_source_link(tmp_path, sanity_checkout):
    gate, _, home = sanity_checkout
    _install_dependency(home / ".ansible/collections", "user")
    (gate.cwd / "link").symlink_to(tmp_path / "private")
    (tmp_path / "private").write_text("private source bytes")
    result = run_gate_command(gate, tmp_path / "evidence")
    assert result.status == "failed"
    assert "symlink" in Path(result.stderr_path).read_text()


def test_sanity_timeout_cleans_stage_and_retains_diagnostic(tmp_path, sanity_checkout):
    gate, _, home = sanity_checkout
    _install_dependency(home / ".ansible/collections", "user")
    (tmp_path / "ansible-test").write_text("#!/bin/sh\npwd\nmkdir -p tests/output\nexec sleep 30\n")
    result = run_gate_command(replace(gate, timeout_seconds=1), tmp_path / "evidence")
    assert result.status == "failed" and result.returncode == -1
    assert "timed out after 1 seconds" in Path(result.stderr_path).read_text()
    stage = Path(Path(result.stdout_path).read_text().strip())
    assert stage.is_absolute() and stage != gate.cwd and not stage.exists()
    assert [p.name for p in (gate.cwd / "tests/output").iterdir()] == ["previous"]


def test_other_gates_preserve_content_root(tmp_path, monkeypatch):
    monkeypatch.setenv("ANSIBLE_TEST_CONTENT_ROOT", "ordinary-content-root")
    gate = GateCommand(
        "other", "env", [sys.executable, "-c", "import os; print(os.environ['ANSIBLE_TEST_CONTENT_ROOT'])"], tmp_path
    )
    result = run_gate_command(gate, tmp_path / "evidence")
    assert result.status == "passed"
    assert Path(result.stdout_path).read_text().strip() == "ordinary-content-root"
