from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import types
from pathlib import Path

import pytest

from tests.release import static_gate_entrypoint as entry
from tests.release.checks import static_gates
from tests.release.checks.static_gates import (
    DiagnosedGateResult,
    GateCommand,
    GateResult,
    build_default_gate_commands,
    run_gate_command,
    summarize_rejected_output,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
TOOLCHAIN = {"python": "3.12.0", "ansible_core": "2.18.0", "kubernetes_core": "6.0.0"}


def _fake_runner(failing: set[str] = frozenset()):
    calls: list[str] = []

    def runner(command: GateCommand, artifact_dir: Path) -> GateResult:
        calls.append(command.gate_id)
        return GateResult(
            gate_id=command.gate_id,
            label=command.label,
            command=command.command,
            returncode=1 if command.gate_id in failing else 0,
            status="failed" if command.gate_id in failing else "passed",
            stdout_path="",
            stderr_path="",
            required=command.required,
        )

    runner.calls = calls
    return runner


def _run(tmp_path, runner, **kwargs):
    return entry.run_static_gates(
        repo_root=REPO_ROOT,
        output_root=tmp_path,
        gate_runner=runner,
        toolchain_probe=lambda root: dict(TOOLCHAIN),
        **kwargs,
    )


def test_summary_is_non_live_and_never_certification_eligible(tmp_path):
    summary = _run(tmp_path, _fake_runner())
    assert summary["status"] == entry.STATUS_PASSED
    assert summary["non_live"] is True
    assert summary["certification_eligible"] is False
    assert summary["release_mode"] == entry.NON_LIVE_MODE
    assert summary["toolchain"] == TOOLCHAIN
    run_dir = Path(summary["run_dir"])
    gates = json.loads((run_dir / "static-gates.json").read_text())
    assert gates["non_live"] is True and gates["certification_eligible"] is False
    assert gates["status"] not in {"passed", "failed"}
    on_disk = json.loads((run_dir / "summary.json").read_text())
    assert on_disk["certification_eligible"] is False and on_disk["non_live"] is True


def test_required_gate_failure_is_failed_and_exits_nonzero(tmp_path, monkeypatch):
    runner = _fake_runner({"python-cli-smoke"})
    summary = _run(tmp_path, runner)
    assert summary["status"] == entry.STATUS_FAILED
    assert "required gate failed: python-cli-smoke" in summary["failure_reasons"]
    monkeypatch.setattr(entry, "probe_toolchain", lambda root, env=None, **kw: dict(TOOLCHAIN))
    code = entry.main(
        ["--output-dir", str(tmp_path / "cli"), "--gate", "python-cli-smoke", "--stream", "python"], gate_runner=runner
    )
    assert code == 1


def test_optional_gate_failure_does_not_fail_run(tmp_path):
    summary = _run(tmp_path, _fake_runner({"python-cli-smoke"}), optional_gate_ids=("python-cli-smoke",))
    assert summary["status"] == entry.STATUS_PASSED


def test_gate_selection_marks_run_partial(tmp_path):
    runner = _fake_runner()
    summary = _run(tmp_path, runner, selected_gate_ids=("python-cli-smoke",))
    assert runner.calls == ["python-cli-smoke"]
    assert summary["status"] == entry.STATUS_PARTIAL
    assert summary["gate_set_complete"] is False
    assert "root-non-e2e-tests" in summary["skipped_gate_ids"]


def test_unknown_gate_id_fails(tmp_path):
    summary = _run(tmp_path, _fake_runner(), selected_gate_ids=("nope",))
    assert summary["status"] == entry.STATUS_FAILED


def test_metadata_failure_fails_run(tmp_path):
    summary = _run(
        tmp_path,
        _fake_runner(),
        metadata_files=("CHANGELOG.md",),
        expected_version="999.999.999",
    )
    assert summary["status"] == entry.STATUS_FAILED
    assert summary["release_metadata"]["status"] == "failed"


def test_no_cluster_contact_on_this_path(tmp_path, monkeypatch):
    """No oc/kubectl subprocess, no discovery, no Kubernetes client construction."""
    forbidden = {"oc", "kubectl"}
    real_run = subprocess.run
    seen: list[list[str]] = []

    def guarded_run(argv, *args, **kwargs):
        seen.append(list(argv))
        assert Path(argv[0]).name not in forbidden, f"cluster CLI invoked: {argv}"
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", guarded_run)
    monkeypatch.setattr(static_gates, "_run_captured", lambda argv, **kw: guarded_run(argv))
    monkeypatch.setattr(subprocess, "Popen", lambda *a, **k: pytest.fail("Popen reached"))

    import tests.release.baseline.discovery as discovery
    import tests.release.orchestrator as orchestrator

    def boom(*args, **kwargs):
        raise AssertionError("cluster path reached")

    for owner, name in (
        (orchestrator, "_discover_fingerprint"),
        (orchestrator, "build_default_discovery_clients"),
        (orchestrator, "discover_hub_facts"),
        (discovery, "discover_hub_facts"),
    ):
        monkeypatch.setattr(owner, name, boom)
    import kubernetes

    monkeypatch.setattr(kubernetes.config, "load_kube_config", boom)
    monkeypatch.setattr(kubernetes.client, "ApiClient", boom)

    # Real probe + real runner shape, with gate execution replaced by the guarded subprocess.run.
    summary = entry.run_static_gates(
        repo_root=REPO_ROOT,
        output_root=tmp_path,
        selected_gate_ids=("python-cli-smoke",),
    )
    assert summary["certification_eligible"] is False
    assert seen, "expected gate and probe subprocesses to be recorded"
    assert not any(Path(argv[0]).name in forbidden for argv in seen)
    assert real_run is not guarded_run


def test_entry_module_does_not_import_cluster_code():
    code = (
        "import sys, tests.release.static_gate_entrypoint as m;"
        "bad=[n for n in ('kubernetes','tests.release.orchestrator','tests.release.baseline.discovery','lib.kube_client') if n in sys.modules];"
        "print(','.join(bad))"
    )
    done = subprocess.run([sys.executable, "-c", code], cwd=REPO_ROOT, text=True, capture_output=True, check=True)
    assert done.stdout.strip() == ""


def _gate(tmp_path, script):
    return GateCommand("diag-gate", "case", [sys.executable, "-c", script], tmp_path)


def test_sanitizer_rejection_keeps_redacted_diagnostics(tmp_path):
    (tmp_path / "redaction.json").write_text(
        json.dumps({"schema_version": 1, "status": "not_applicable", "scanned_artifacts": [], "rejected_artifacts": []})
    )
    script = (
        "import sys;"
        "print('FAILED tests/test_a.py::test_one - AssertionError: password=hunter2');"
        "print('token: s3cr3t-value-123');"
        "print('= 1 failed, 4 passed in 0.5s =');"
        "sys.exit(1)"
    )
    result = run_gate_command(_gate(tmp_path, script), tmp_path / "static-gates", rejection_diagnostics=True)
    assert isinstance(result, DiagnosedGateResult)
    assert result.status == "failed"
    joined = "\n".join(result.diagnostics)
    assert "kubeconfig-token" in joined
    assert "1 failed, 4 passed" in joined
    persisted = Path(result.stderr_path).read_text() + Path(result.stdout_path).read_text()
    for secret in ("s3cr3t-value-123", "hunter2", "AssertionError"):
        assert secret not in persisted and secret not in joined


def test_default_runner_keeps_legacy_placeholder(tmp_path):
    script = "print('token: abc')"
    result = run_gate_command(_gate(tmp_path, script), tmp_path / "static-gates")
    assert type(result) is GateResult
    assert Path(result.stderr_path).read_text() == "Captured output was rejected by the sanitizer\n"


def test_run_dir_contains_only_owned_files(tmp_path):
    summary = _run(tmp_path, _fake_runner())
    run_dir = Path(summary["run_dir"])
    assert sorted(path.name for path in run_dir.iterdir()) == ["redaction.json", "static-gates.json", "summary.json"]


def _git_repo(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    for argv in (
        ["init", "-q"],
        ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "x"],
    ):
        subprocess.run(["git", "-C", str(repo), *argv], check=True, capture_output=True)
    return repo


def _gates_run(tmp_path, repo, runner):
    return entry.run_static_gates(
        repo_root=repo,
        output_root=tmp_path / "out",
        selected_gate_ids=("python-cli-smoke",),
        gate_runner=runner,
        toolchain_probe=lambda root: {},
    )


def test_git_before_after_clean_when_gate_does_not_dirty(tmp_path):
    repo = _git_repo(tmp_path)
    summary = _gates_run(tmp_path, repo, _fake_runner())
    git = summary["git"]
    assert git["before"]["dirty"] is False and git["after"]["dirty"] is False
    assert git["gates_dirtied_checkout"] is False and git["new_paths_after_gates"] == []


def test_git_reports_paths_a_gate_dirties(tmp_path):
    repo = _git_repo(tmp_path)
    inner = _fake_runner()

    def dirtying(command, artifact_dir):
        (repo / "tests" / "output").mkdir(parents=True)
        (repo / "tests" / "output" / "secret.txt").write_text("token: contents-never-reported")
        return inner(command, artifact_dir)

    summary = _gates_run(tmp_path, repo, dirtying)
    git = summary["git"]
    assert git["before"]["dirty"] is False and git["after"]["dirty"] is True
    assert git["gates_dirtied_checkout"] is True
    assert git["new_paths_after_gates"] == ["tests/"]
    assert any("tests/" in w for w in summary["warnings"])
    assert "contents-never-reported" not in json.dumps(summary)


def test_git_before_already_dirty_is_not_blamed_on_gates(tmp_path):
    repo = _git_repo(tmp_path)
    (repo / "pre.txt").write_text("x")
    summary = _gates_run(tmp_path, repo, _fake_runner())
    git = summary["git"]
    assert git["before"]["dirty"] is True and git["before"]["changed_paths"] == ["pre.txt"]
    assert git["gates_dirtied_checkout"] is False


def test_controlled_env_neutralizes_cluster_and_ansible_settings(tmp_path):
    base = {
        "PATH": "/bin",
        "HOME": "/h",
        "KUBECONFIG": "/real",
        "K8S_AUTH_HOST": "https://api.private:6443",
        "ANSIBLE_INVENTORY": "/evil",
        "ANSIBLE_CONFIG": "/evil.cfg",
        "ANSIBLE_GALAXY_SERVER_X_TOKEN": "t",
    }
    env = entry.controlled_gate_env(tmp_path, base)
    assert env["KUBECONFIG"] == "/dev/null"
    assert env["PATH"] == "/bin" and env["HOME"] == "/h"
    assert "K8S_AUTH_HOST" not in env and "ANSIBLE_GALAXY_SERVER_X_TOKEN" not in env
    assert Path(env["ANSIBLE_INVENTORY"]).read_text() == "localhost ansible_connection=local\n"
    assert env["ANSIBLE_CONFIG"] != "/evil.cfg"


def _plant_canaries(tmp_path, monkeypatch):
    """Plant an ANSIBLE_INVENTORY script and a ~/.ansible/plugins/inventory/host_list.py under a temp HOME."""
    if shutil.which("ansible-playbook") is None:
        pytest.skip("ansible-playbook not available")
    inv_marker = tmp_path / "inventory-canary-fired"
    canary = tmp_path / "canary.sh"
    canary.write_text(f"#!/bin/sh\ntouch {inv_marker}\necho '{{}}'\n")
    canary.chmod(0o755)
    home = tmp_path / "home"
    plugin_dir = home / ".ansible" / "plugins" / "inventory"
    plugin_dir.mkdir(parents=True)
    plugin_marker = tmp_path / "plugin-canary-fired"
    # Genuine plugin source, then the marker, so the loader keeps working and the inventory canary can fire too.
    # Use the host_list source of the ansible-core that ansible-playbook actually runs (its shebang interpreter).
    interpreter = Path(shutil.which("ansible-playbook")).read_text(encoding="utf-8", errors="replace").splitlines()[0]
    probe = subprocess.run(
        [
            *interpreter.removeprefix("#!").split(),
            "-c",
            "import ansible.plugins.inventory.host_list as m;print(m.__file__)",
        ],
        text=True,
        capture_output=True,
        check=False,
    )
    if probe.returncode != 0:
        pytest.skip("cannot locate ansible-core host_list plugin source")
    spec = types.SimpleNamespace(origin=probe.stdout.strip())
    genuine = Path(spec.origin).read_text(encoding="utf-8")
    (plugin_dir / "host_list.py").write_text(f"{genuine}\nopen({str(plugin_marker)!r}, 'w').close()\n")
    real_collections = Path.home() / ".ansible" / "collections"
    if real_collections.exists():
        (home / ".ansible" / "collections").symlink_to(real_collections)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("ANSIBLE_INVENTORY", str(canary))
    monkeypatch.setenv("KUBECONFIG", str(tmp_path / "real-kubeconfig"))
    return inv_marker, plugin_marker


def _syntax_gate(repo_root=REPO_ROOT):
    commands = build_default_gate_commands(
        enabled_streams=("ansible",), repo_root=repo_root, build_output_dir=Path("-")
    )
    return next(c for c in commands if c.gate_id == "collection-playbook-syntax")


def test_inherited_inventory_and_plugin_canaries_never_run_in_real_syntax_gate(tmp_path, monkeypatch):
    inv_marker, plugin_marker = _plant_canaries(tmp_path, monkeypatch)
    summary = entry.run_static_gates(
        repo_root=REPO_ROOT,
        output_root=tmp_path / "out",
        selected_gate_ids=("collection-playbook-syntax",),
        toolchain_probe=lambda root: {},
    )
    assert not inv_marker.exists(), "inherited ANSIBLE_INVENTORY executed"
    assert not plugin_marker.exists(), "operator inventory plugin imported"
    assert [g["status"] for g in summary["gates"]] == ["passed", "passed"]


def test_positive_control_canaries_fire_without_controlled_env(tmp_path, monkeypatch):
    inv_marker, plugin_marker = _plant_canaries(tmp_path, monkeypatch)
    run_gate_command(_syntax_gate(), tmp_path / "uncontrolled")
    assert inv_marker.exists(), "inventory canary is not effective; the regression test proves nothing"
    assert plugin_marker.exists(), "plugin canary is not effective; the regression test proves nothing"


def test_default_runner_passes_controlled_env_to_child(tmp_path, monkeypatch):
    seen = []

    def fake_run(argv, *args, **kwargs):
        seen.append(kwargs.get("env"))
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

    monkeypatch.setattr(
        static_gates,
        "_run_captured",
        lambda argv, *, cwd, env, timeout: fake_run(argv, env=env),
    )
    monkeypatch.setenv("KUBECONFIG", "/real")
    entry.run_static_gates(
        repo_root=REPO_ROOT,
        output_root=tmp_path,
        selected_gate_ids=("python-cli-smoke",),
        toolchain_probe=lambda root: {},
    )
    gate_envs = [e for e in seen if e is not None]
    assert gate_envs and all(e["KUBECONFIG"] == "/dev/null" for e in gate_envs)


@pytest.mark.parametrize(
    "line",
    [
        "FAILED tests/test_auth.py::test_auth[secret-value-123]",
        "FAILED tests/test_auth.py::test_auth_ghp_EXAMPLEONLY123",
        "FAILED tests/ghp_EXAMPLEONLY123/test_auth.py::test_auth",
        "FAILED /home/operator/.kube/config::test_x",
        "FAILED https://api.private:6443::test_x",
        "ERROR tests/test_a.py::test_x::secret-value-123",
    ],
)
def test_diagnostics_never_keep_test_ids_or_paths(line):
    text = f"{line}\ntoken: secret-value-123\n= 1 failed, 2 passed in 0.1s =\n"
    lines = summarize_rejected_output(("stdout", text))
    joined = "\n".join(lines)
    for leak in ("secret-value-123", "ghp_", "EXAMPLEONLY", ".kube", "api.private", "tests/", "test_"):
        assert leak not in joined
    assert "stdout: pytest summary: 1 failed, 2 passed" in lines


def test_controlled_env_strips_pytest_and_release_switches(tmp_path):
    base = {
        "PATH": "/bin",
        "HOME": "/h",
        "PYTEST_ADDOPTS": "tests/release/test_release_certification.py",
        "PYTEST_PLUGINS": "evil",
        "ACM_RELEASE_PROFILE": "/profile.yaml",
        "ACM_ENABLE_LIVE_RBAC_CERTIFICATION": "1",
        "E2E_PRIMARY_CONTEXT": "hub",
        "PYTHONPATH": "/evil",
        "PYTHONSTARTUP": "/evil.py",
        "PYTHONUSERBASE": "/evil-base",
        "PYTHONHOME": "/evil-home",
        "HYPOTHESIS_PROFILE": "x",
    }
    env = entry.controlled_gate_env(tmp_path, base)
    assert env["PATH"] == "/bin" and env["HOME"] == "/h" and env["PYTHONNOUSERSITE"] == "1"
    for name in base.keys() - {"PATH", "HOME"}:
        assert name not in env


def test_pytest_addopts_canary_plugin_never_loads_through_runner(tmp_path, monkeypatch):
    plugin_dir = tmp_path / "plug"
    plugin_dir.mkdir()
    marker = tmp_path / "pytest-canary-fired"
    (plugin_dir / "canary_plugin.py").write_text(f"open({str(marker)!r}, 'w').close()\n")
    # Gates run `python` from PATH; make it the interpreter running this test (it has the test dependencies).
    monkeypatch.setenv("PATH", f"{Path(sys.executable).parent}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("PYTHONPATH", str(plugin_dir))
    monkeypatch.setenv("PYTEST_ADDOPTS", "-p canary_plugin")
    commands = build_default_gate_commands(
        enabled_streams=("python", "ansible"), repo_root=REPO_ROOT, build_output_dir=Path("-")
    )
    parity = next(c for c in commands if c.gate_id == "static-parity-tests")
    # Positive control: without the controlled environment the canary plugin loads.
    run_gate_command(parity, tmp_path / "uncontrolled")
    assert marker.exists(), "pytest canary is not effective; the regression test proves nothing"
    marker.unlink()
    summary = entry.run_static_gates(
        repo_root=REPO_ROOT,
        output_root=tmp_path / "out",
        selected_gate_ids=("static-parity-tests",),
        toolchain_probe=lambda root: {},
    )
    assert not marker.exists(), "inherited PYTEST_ADDOPTS/PYTHONPATH loaded a plugin"
    assert [g["status"] for g in summary["gates"]] == ["passed"]


def test_launch_failure_is_recorded_and_run_continues(tmp_path):
    inner = _fake_runner()

    def runner(command, artifact_dir):
        if command.gate_id == "static-parity-tests":
            raise FileNotFoundError(2, "No such file", "/some/workdir")
        return inner(command, artifact_dir)

    summary = _run(tmp_path, runner, selected_gate_ids=("static-parity-tests", "python-cli-smoke"))
    assert summary["status"] == entry.STATUS_FAILED
    assert "required gate failed: static-parity-tests" in summary["failure_reasons"]
    by_id = {g["gate_id"]: g for g in summary["gates"]}
    assert by_id["static-parity-tests"]["diagnostics"] == ["launch_failed: FileNotFoundError: python"]
    assert inner.calls == ["python-cli-smoke"], "a later gate must still run after an earlier launch failure"
    assert by_id["python-cli-smoke"]["status"] == "passed"
    assert (Path(summary["run_dir"]) / "summary.json").exists()


def test_launch_failure_of_optional_gate_does_not_fail_run(tmp_path):
    def runner(command, artifact_dir):
        raise FileNotFoundError(2, "x", "black")

    summary = _run(tmp_path, runner, selected_gate_ids=("python-cli-smoke",), optional_gate_ids=("python-cli-smoke",))
    assert summary["status"] == entry.STATUS_PARTIAL


def test_toolchain_records_gate_python_and_launcher_python(tmp_path):
    summary = entry.run_static_gates(
        repo_root=REPO_ROOT,
        output_root=tmp_path,
        selected_gate_ids=("python-cli-smoke",),
        toolchain_probe=lambda root: {"launcher_python": "x"},
    )
    gate_python = summary["toolchain"]["gate_python"]
    assert gate_python["python"] and gate_python["python_executable"]


def _user_site_interpreter():
    for candidate in (sys.executable, "/usr/bin/python3"):
        if candidate and Path(candidate).exists():
            done = subprocess.run(
                [candidate, "-c", "import site;print(site.ENABLE_USER_SITE)"],
                text=True,
                capture_output=True,
                check=False,
                env={"PATH": "/usr/bin:/bin"},
            )
            if done.stdout.strip() == "True":
                return candidate
    return None


def test_usercustomize_canary_in_user_base_never_loads_through_runner(tmp_path, monkeypatch):
    interpreter = _user_site_interpreter()
    if interpreter is None:
        pytest.skip("no interpreter with user site enabled on this host; environment contents are tested instead")
    base = tmp_path / "userbase"
    monkeypatch.setenv("PYTHONUSERBASE", str(base))
    site_dir = subprocess.run(
        [interpreter, "-c", "import site;print(site.getusersitepackages())"],
        text=True,
        capture_output=True,
        check=True,
        env={**os.environ, "PYTHONUSERBASE": str(base)},
    ).stdout.strip()
    Path(site_dir).mkdir(parents=True)
    marker = tmp_path / "usercustomize-fired"
    (Path(site_dir) / "usercustomize.py").write_text(f"open({str(marker)!r}, 'w').close()\n")
    command = GateCommand("uc", "probe", [interpreter, "-c", "pass"], tmp_path)
    # Positive control: inherited environment, user site enabled.
    run_gate_command(command, tmp_path / "uncontrolled")
    assert marker.exists(), "usercustomize canary is not effective; the regression test proves nothing"
    marker.unlink()
    run_gate_command(command, tmp_path / "controlled", env=entry.controlled_gate_env(_scratch(tmp_path)))
    assert not marker.exists(), "PYTHONUSERBASE usercustomize ran in the controlled environment"


def _scratch(tmp_path):
    scratch = tmp_path / "scratch"
    scratch.mkdir(exist_ok=True)
    return scratch


def test_toolchain_probes_use_controlled_env_and_skip_without_ansible_gates(tmp_path, monkeypatch):
    seen = []

    def fake_probe(argv, *, env, cwd):
        seen.append((argv[0], env))
        return None

    monkeypatch.setattr(entry, "_run_controlled", fake_probe)
    monkeypatch.setenv("ANSIBLE_INVENTORY", "/evil")
    monkeypatch.setenv("PYTEST_ADDOPTS", "evil")
    skipped = entry.probe_toolchain(REPO_ROOT, entry.controlled_gate_env(_scratch(tmp_path)), ansible=False)
    assert skipped["ansible_core"] == "not_probed" and skipped["kubernetes_core"] == "not_probed"
    assert seen == []
    entry.probe_toolchain(REPO_ROOT, entry.controlled_gate_env(_scratch(tmp_path)), ansible=True)
    probes = [(name, env) for name, env in seen if name in {"ansible", "ansible-galaxy"}]
    assert {name for name, _ in probes} == {"ansible", "ansible-galaxy"}
    for _, env in probes:
        assert env["ANSIBLE_INVENTORY"] != "/evil" and "PYTEST_ADDOPTS" not in env
        assert env["KUBECONFIG"] == "/dev/null" and env["PYTHONNOUSERSITE"] == "1"


def test_default_run_probes_ansible_only_when_an_ansible_gate_ran(tmp_path, monkeypatch):
    flags = []
    monkeypatch.setattr(entry, "probe_toolchain", lambda root, env=None, *, ansible=True: flags.append(ansible) or {})
    entry.run_static_gates(
        repo_root=REPO_ROOT,
        output_root=tmp_path / "a",
        gate_runner=_fake_runner(),
        selected_gate_ids=("python-cli-smoke",),
    )
    entry.run_static_gates(
        repo_root=REPO_ROOT,
        output_root=tmp_path / "b",
        gate_runner=_fake_runner(),
        selected_gate_ids=("collection-playbook-syntax",),
    )
    assert flags == [False, True]


def test_gate_python_probe_resolves_relative_path_in_gate_cwd(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    (repo / "bin").mkdir(parents=True)
    fake = repo / "bin" / "python"
    fake.write_text("#!/bin/sh\nprintf '9.9.9\\n/fake/python\\n'\n")
    fake.chmod(0o755)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    env = {"PATH": "bin"}
    assert entry.probe_gate_python(env, repo) == {"python": "9.9.9", "python_executable": "/fake/python"}
    # From the launcher's own directory the relative entry resolves to nothing.
    assert entry.probe_gate_python(env, elsewhere)["python"] is None


def test_ansible_probes_run_in_gate_cwd(tmp_path, monkeypatch):
    cwds = []
    monkeypatch.setattr(entry, "_run_controlled", lambda argv, *, env, cwd: cwds.append(cwd))
    entry.probe_toolchain(tmp_path, {"PATH": "bin"}, ansible=True)
    assert cwds == [tmp_path, tmp_path]


def test_every_subprocess_started_by_the_entry_module_goes_through_run_controlled():
    import ast
    import inspect

    tree = ast.parse(inspect.getsource(entry))
    owners = {}
    for func in [n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef)]:
        for node in ast.walk(func):
            if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id == "subprocess":
                if node.attr in {"run", "Popen", "call", "check_call", "check_output", "getoutput", "getstatusoutput"}:
                    owners.setdefault(func.name, []).append(node.attr)
    assert owners == {"_run_controlled": ["run"]}, f"subprocess started outside _run_controlled: {owners}"
    for name in ("os", "pty", "posix_spawn"):
        assert not any(
            isinstance(n, ast.Attribute)
            and isinstance(n.value, ast.Name)
            and n.value.id == name
            and n.attr.startswith(("system", "popen", "spawn", "exec", "fork"))
            for n in ast.walk(tree)
        )
    params = inspect.signature(entry._run_controlled).parameters
    assert params["env"].default is inspect.Parameter.empty and params["cwd"].default is inspect.Parameter.empty


def test_all_entry_subprocesses_see_the_controlled_env_at_runtime(tmp_path, monkeypatch):
    repo = _git_repo(tmp_path)
    calls = []
    real_run = subprocess.run

    def recording_run(argv, *args, **kwargs):
        calls.append((list(argv), kwargs.get("env"), kwargs.get("cwd")))
        return real_run(argv, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", recording_run)
    monkeypatch.setenv("KUBECONFIG", "/real/kubeconfig")
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "core.fsmonitor")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", "/bin/false")
    monkeypatch.setenv("GIT_DIR", "/nonexistent")
    entry.run_static_gates(
        repo_root=repo,
        output_root=tmp_path / "out",
        selected_gate_ids=("collection-playbook-syntax",),
        gate_runner=_fake_runner(),
    )
    assert calls
    for argv, env, cwd in calls:
        assert env is not None and cwd is not None, argv
        assert env["KUBECONFIG"] == "/dev/null", argv
        assert not any(
            k.startswith("GIT_") and k not in {"GIT_CONFIG_NOSYSTEM", "GIT_CONFIG_GLOBAL", "GIT_TERMINAL_PROMPT"}
            for k in env
        ), argv
        assert env["GIT_CONFIG_GLOBAL"] == "/dev/null" and env["GIT_CONFIG_NOSYSTEM"] == "1"
    git_calls = [argv for argv, _, _ in calls if argv[0] == "git"]
    assert git_calls
    for argv in git_calls:
        for flag in ("core.fsmonitor=false", "core.hooksPath=/dev/null", "core.untrackedCache=false"):
            assert flag in argv


def _fsmonitor_canary(tmp_path, monkeypatch):
    marker = tmp_path / "fsmonitor-fired"
    hook = tmp_path / "hook.sh"
    hook.write_text(f"#!/bin/sh\ntouch {marker}\nprintf '\\0'\n")
    hook.chmod(0o755)
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "core.fsmonitor")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", str(hook))
    return marker


def test_git_fsmonitor_canary_fires_with_plain_git_status_positive_control(tmp_path, monkeypatch):
    repo = _git_repo(tmp_path)
    marker = _fsmonitor_canary(tmp_path, monkeypatch)
    subprocess.run(["git", "-C", str(repo), "status", "--porcelain"], check=False, capture_output=True)
    assert marker.exists(), "fsmonitor canary is not effective; the regression test proves nothing"


def test_git_fsmonitor_and_repo_local_config_never_run_through_the_entry_point(tmp_path, monkeypatch):
    repo = _git_repo(tmp_path)
    marker = _fsmonitor_canary(tmp_path, monkeypatch)
    local_marker = tmp_path / "local-fsmonitor-fired"
    local_hook = tmp_path / "local-hook.sh"
    local_hook.write_text(f"#!/bin/sh\ntouch {local_marker}\nprintf '\\0'\n")
    local_hook.chmod(0o755)
    subprocess.run(["git", "-C", str(repo), "config", "core.fsmonitor", str(local_hook)], check=True)
    summary = _gates_run(tmp_path, repo, _fake_runner())
    assert not marker.exists(), "GIT_CONFIG_* fsmonitor hook ran"
    assert not local_marker.exists(), "repo-local fsmonitor hook ran"
    assert summary["git"]["before"]["commit"] and summary["git"]["before"]["dirty"] is False


def test_git_probe_works_in_a_linked_worktree(tmp_path):
    repo = _git_repo(tmp_path)
    linked = tmp_path / "linked"
    subprocess.run(
        ["git", "-C", str(repo), "worktree", "add", "-q", str(linked), "-b", "wt"], check=True, capture_output=True
    )
    assert (linked / ".git").is_file()
    state = entry._git_state(linked, entry.controlled_gate_env(_scratch(tmp_path)))
    assert state["commit"] and state["dirty"] is False


def test_unreadable_git_state_is_explicit_and_never_reads_as_clean(tmp_path):
    not_a_repo = tmp_path / "plain"
    not_a_repo.mkdir()
    summary = _gates_run(tmp_path, not_a_repo, _fake_runner())
    git = summary["git"]
    for phase in ("before", "after"):
        assert git[phase]["status"] == "unreadable"
        assert git[phase]["failure"] == "rev_parse_failed"
        assert git[phase]["commit"] is None and git[phase]["dirty"] is None
    assert git["gates_dirtied_checkout"] is None
    assert any("git state unreadable (before)" in w for w in summary["warnings"])
    assert any("git state unreadable (after)" in w for w in summary["warnings"])


def test_readable_git_state_reports_ok(tmp_path):
    summary = _gates_run(tmp_path, _git_repo(tmp_path), _fake_runner())
    assert summary["git"]["before"]["status"] == "ok" and summary["git"]["after"]["failure"] is None
