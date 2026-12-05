import os
import subprocess
import sys
from pathlib import Path

import pytest

from lib.validation import InputValidator
from tests.release.adapters.common import ReportArtifact
from tests.release.adapters.python_cli import SUPPORTED_SCENARIO_IDS, PythonCliAdapter
from tests.release.reporting.artifacts import ReleaseArtifacts
from tests.release.test_release_certification import execute_python_scenarios


def test_python_preflight_command_uses_profile_contexts(tmp_path: Path) -> None:
    adapter = PythonCliAdapter(
        repo_root=Path("/repo"),
        primary_context="primary",
        secondary_context="secondary",
        primary_kubeconfig="/kube/primary",
        secondary_kubeconfig="/kube/secondary",
        artifact_dir=tmp_path,
    )

    command = adapter.build_command("preflight")

    assert command[:2] == [sys.executable, "acm_switchover.py"]
    assert "--validate-only" in command
    assert "--primary-context" in command
    assert "primary" in command
    assert "--secondary-context" in command
    assert "secondary" in command
    assert "--report-dir" in command
    assert command[command.index("--report-dir") + 1].endswith("preflight/python")


def test_python_restore_only_command_uses_unique_state_file(tmp_path: Path) -> None:
    adapter = PythonCliAdapter(Path("/repo"), "primary", "secondary", "/kube/primary", "/kube/secondary", tmp_path)

    command = adapter.build_command("python-restore-only")

    assert "--restore-only" in command
    assert "--state-file" in command
    state_file = command[command.index("--state-file") + 1]
    assert state_file.endswith("python-restore-only/python/state.json")
    assert "--report-dir" in command


def test_python_passive_switchover_command_includes_required_flags(tmp_path: Path) -> None:
    adapter = PythonCliAdapter(Path("/repo"), "primary", "secondary", "/kube/primary", "/kube/secondary", tmp_path)

    command = adapter.build_command("python-passive-switchover")

    assert sys.executable in command
    assert "--method" in command
    assert "--old-hub-action" in command
    assert "--validate-only" not in command
    assert "--restore-only" not in command


def test_python_adapter_execute_captures_stdout_and_stderr(monkeypatch, tmp_path: Path) -> None:
    def fake_run(command, cwd, text, capture_output, check, timeout, env):
        assert cwd == Path("/repo")
        return subprocess.CompletedProcess(command, 0, stdout="done\n", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    adapter = PythonCliAdapter(Path("/repo"), "primary", "secondary", "/kube/primary", "/kube/secondary", tmp_path)

    result = adapter.execute("preflight")

    assert result.status == "passed"
    assert result.returncode == 0
    assert Path(result.stdout_path).read_text(encoding="utf-8") == "done\n"
    assert Path(result.stderr_path).read_text(encoding="utf-8") == ""
    assert result.assertions[0].name == "exit-code"


def test_python_adapter_execute_reports_failure_on_nonzero_returncode(monkeypatch, tmp_path: Path) -> None:
    def fake_run(command, cwd, text, capture_output, check, timeout, env):
        return subprocess.CompletedProcess(command, 1, stdout="", stderr="fatal: cluster unreachable\n")

    monkeypatch.setattr(subprocess, "run", fake_run)
    adapter = PythonCliAdapter(Path("/repo"), "primary", "secondary", "/kube/primary", "/kube/secondary", tmp_path)

    result = adapter.execute("preflight")

    assert result.status == "failed"
    assert result.returncode == 1
    assert result.assertions[0].status == "failed"
    assert result.assertions[0].actual == "1"
    assert Path(result.stderr_path).read_text(encoding="utf-8") == "fatal: cluster unreachable\n"
    assert result.assertions[0].evidence_path == result.stderr_path


def test_discover_reports_returns_empty_when_file_absent(tmp_path: Path) -> None:
    adapter = PythonCliAdapter(Path("/repo"), "p", "s", "/k/p", "/k/s", tmp_path)
    assert adapter.discover_reports("preflight") == []


def test_python_adapter_discovers_required_reports(tmp_path: Path) -> None:
    adapter = PythonCliAdapter(Path("/repo"), "primary", "secondary", "/kube/primary", "/kube/secondary", tmp_path)
    scenario_dir = adapter.scenario_dir("preflight")
    scenario_dir.mkdir(parents=True)
    (scenario_dir / "preflight-report.json").write_text('{"schema_version": 1, "status": "passed"}', encoding="utf-8")

    reports = adapter.discover_reports("preflight")

    assert isinstance(reports[0], ReportArtifact)
    assert reports[0].type == "preflight"
    assert reports[0].required is True
    assert reports[0].schema_version == 1


class FakePythonAdapter:
    def execute(self, scenario_id: str) -> dict:
        return {"scenario_id": scenario_id, "stream": "python", "status": "passed"}


class FakeStreamResult:
    def __init__(self, scenario_id: str) -> None:
        self._d = {"scenario_id": scenario_id, "stream": "python", "status": "passed"}

    def to_dict(self) -> dict:
        return self._d


class FakePythonAdapterWithToDict:
    def execute(self, scenario_id: str) -> FakeStreamResult:
        return FakeStreamResult(scenario_id)


def test_execute_python_scenarios_filters_python_ids() -> None:
    results = execute_python_scenarios(
        adapter=FakePythonAdapter(),
        scenario_ids=("preflight", "python-passive-switchover", "ansible-passive-switchover"),
    )

    assert [item["scenario_id"] for item in results] == ["preflight", "python-passive-switchover"]


def test_execute_python_scenarios_calls_to_dict_when_available() -> None:
    results = execute_python_scenarios(
        adapter=FakePythonAdapterWithToDict(),
        scenario_ids=("preflight",),
    )

    assert results[0]["scenario_id"] == "preflight"


def test_python_adapter_execute_sets_kubeconfig_env(monkeypatch, tmp_path: Path) -> None:
    captured_env: dict[str, str] = {}

    def fake_run(command, cwd, text, capture_output, check, timeout, env):
        captured_env.update(env)
        return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.delenv("KUBECONFIG", raising=False)
    adapter = PythonCliAdapter(Path("/repo"), "primary", "secondary", "/kube/primary", "/kube/secondary", tmp_path)

    adapter.execute("preflight")

    assert captured_env.get("KUBECONFIG") == os.pathsep.join(["/kube/primary", "/kube/secondary"])


def test_python_adapter_restore_only_uses_secondary_kubeconfig_only(monkeypatch, tmp_path: Path) -> None:
    captured_env: dict[str, str] = {}

    def fake_run(command, cwd, text, capture_output, check, timeout, env):
        captured_env.update(env)
        return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.delenv("KUBECONFIG", raising=False)
    adapter = PythonCliAdapter(Path("/repo"), "primary", "secondary", "/kube/primary", "/kube/secondary", tmp_path)

    adapter.execute("python-restore-only")

    assert captured_env.get("KUBECONFIG") == "/kube/secondary"


def test_python_adapter_execute_overrides_inherited_kubeconfig(monkeypatch, tmp_path: Path) -> None:
    captured_env: dict[str, str] = {}

    def fake_run(command, cwd, text, capture_output, check, timeout, env):
        captured_env.update(env)
        return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setenv("KUBECONFIG", "/inherited/kubeconfig")
    adapter = PythonCliAdapter(Path("/repo"), "primary", "secondary", "/kube/primary", "/kube/secondary", tmp_path)

    adapter.execute("preflight")

    assert captured_env.get("KUBECONFIG") != "/inherited/kubeconfig"
    assert "/kube/primary" in captured_env.get("KUBECONFIG", "")


def test_python_adapter_extra_env_cannot_override_adapter_kubeconfig(monkeypatch, tmp_path: Path) -> None:
    captured_env: dict[str, str] = {}

    def fake_run(command, cwd, text, capture_output, check, timeout, env):
        captured_env.update(env)
        return subprocess.CompletedProcess(command, 0, stdout="", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    adapter = PythonCliAdapter(Path("/repo"), "primary", "secondary", "/kube/primary", "/kube/secondary", tmp_path)

    adapter.execute("preflight", env={"KUBECONFIG": "/wrong/kubeconfig", "CUSTOM_FLAG": "1"})

    assert captured_env.get("CUSTOM_FLAG") == "1"
    assert captured_env.get("KUBECONFIG") == os.pathsep.join(["/kube/primary", "/kube/secondary"])


def test_python_adapter_execute_handles_timeout_with_bytes_capture(monkeypatch, tmp_path: Path) -> None:
    def fake_run(command, cwd, text, capture_output, check, timeout, env):
        exc = subprocess.TimeoutExpired(command, 3600)
        exc.stdout = b"partial output bytes"
        exc.stderr = b"partial error bytes"
        raise exc

    monkeypatch.setattr(subprocess, "run", fake_run)
    adapter = PythonCliAdapter(Path("/repo"), "primary", "secondary", "/kube/primary", "/kube/secondary", tmp_path)

    result = adapter.execute("preflight")

    assert result.status == "failed"
    assert result.returncode == -1
    assert result.assertions[0].actual == "timeout"
    assert Path(result.stdout_path).read_text(encoding="utf-8") == "partial output bytes"
    assert Path(result.stderr_path).read_text(encoding="utf-8") == "partial error bytes"


def test_discover_reports_handles_malformed_json(tmp_path: Path) -> None:
    adapter = PythonCliAdapter(Path("/repo"), "p", "s", "/k/p", "/k/s", tmp_path)
    scenario_dir = adapter.scenario_dir("preflight")
    scenario_dir.mkdir(parents=True)
    (scenario_dir / "preflight-report.json").write_text("{invalid json}", encoding="utf-8")

    reports = adapter.discover_reports("preflight")

    assert len(reports) == 1
    assert reports[0].schema_version is None


def test_discover_reports_handles_oserror_on_read(monkeypatch, tmp_path: Path) -> None:
    adapter = PythonCliAdapter(Path("/repo"), "p", "s", "/k/p", "/k/s", tmp_path)
    scenario_dir = adapter.scenario_dir("preflight")
    scenario_dir.mkdir(parents=True)
    (scenario_dir / "preflight-report.json").write_text("{}", encoding="utf-8")

    monkeypatch.setattr(Path, "read_text", lambda *a, **kw: (_ for _ in ()).throw(OSError("Permission denied")))

    reports = adapter.discover_reports("preflight")

    assert len(reports) == 1
    assert reports[0].schema_version is None


def test_python_adapter_execute_surfaces_redaction_rejection(monkeypatch, tmp_path: Path) -> None:
    from tests.release.reporting.redaction import RedactionError

    def fake_run(command, cwd, text, capture_output, check, timeout, env):
        return subprocess.CompletedProcess(command, 0, stdout="output", stderr="")

    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setattr(
        "tests.release.reporting.artifacts.sanitize_text", lambda _: (_ for _ in ()).throw(RedactionError("sensitive"))
    )
    artifacts = ReleaseArtifacts.create(root=tmp_path, run_id="run-1")
    adapter = PythonCliAdapter(
        Path("/repo"),
        "primary",
        "secondary",
        "/kube/primary",
        "/kube/secondary",
        artifacts.run_dir,
    )

    result = adapter.execute("preflight")

    assert result.status == "failed"
    assert any(a.name == "artifact-redaction" for a in result.assertions)
    assert "scenarios/preflight/python/stdout.txt" in (artifacts.run_dir / "redaction.json").read_text(encoding="utf-8")


def test_python_adapter_execute_uses_profile_timeout_env_and_extra_args(monkeypatch, tmp_path: Path) -> None:
    captured = {}

    def fake_run(command, **kwargs):
        captured["command"] = command
        captured["timeout"] = kwargs["timeout"]
        captured["env"] = kwargs["env"]

        class Completed:
            returncode = 0
            stdout = "ok"
            stderr = ""

        return Completed()

    monkeypatch.setattr("subprocess.run", fake_run)
    adapter = PythonCliAdapter(Path("/repo"), "primary", "secondary", "/kube/primary", "/kube/secondary", tmp_path)

    adapter.execute(
        "preflight",
        timeout_seconds=12,
        env={"ACM_RELEASE_FLAG": "1"},
        extra_args=("--verbose",),
    )

    assert captured["timeout"] == 12
    assert captured["env"]["ACM_RELEASE_FLAG"] == "1"
    assert captured["command"][-1] == "--verbose"


def test_python_decommission_command_uses_decommission_flag(tmp_path: Path) -> None:
    adapter = PythonCliAdapter(Path("/repo"), "primary", "secondary", "/kube/primary", "/kube/secondary", tmp_path)

    command = adapter.build_command("decommission")

    assert "--decommission" in command
    assert "--non-interactive" in command
    assert "--secondary-context" not in command
    assert "--primary-context" in command
    assert command[command.index("--method") + 1] == "passive"
    assert command[command.index("--old-hub-action") + 1] == "none"
    assert "--report-dir" in command

    full_adapter = PythonCliAdapter(
        Path("/repo"),
        "primary",
        "secondary",
        "/kube/primary",
        "/kube/secondary",
        tmp_path,
        method="full",
    )
    full_command = full_adapter.build_command("decommission")
    assert full_command[full_command.index("--method") + 1] == "full"


@pytest.mark.parametrize("scenario_id", sorted(SUPPORTED_SCENARIO_IDS))
def test_python_adapter_commands_pass_cli_parser_and_validator(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    scenario_id: str,
) -> None:
    import acm_switchover

    adapter = PythonCliAdapter(
        Path("/repo"),
        "primary-hub",
        "secondary-hub",
        "/kube/primary",
        "/kube/secondary",
        tmp_path,
    )
    command = adapter.build_command(scenario_id)

    monkeypatch.setattr(sys, "argv", ["acm_switchover.py", *command[2:]])
    parsed = acm_switchover.parse_args()
    InputValidator.validate_all_cli_args(parsed)


def test_python_adapter_rejects_rbac_bootstrap_release_scenario(tmp_path: Path) -> None:
    adapter = PythonCliAdapter(Path("/repo"), "primary", "secondary", "/kube/primary", "/kube/secondary", tmp_path)

    with pytest.raises(ValueError, match="Unknown Python CLI release scenario"):
        adapter.build_command("rbac-bootstrap")


def test_python_full_restore_command_forces_method_full(tmp_path: Path) -> None:
    adapter = PythonCliAdapter(Path("/repo"), "primary", "secondary", "/kube/primary", "/kube/secondary", tmp_path)

    command = adapter.build_command("full-restore")

    method_idx = command.index("--method")
    assert command[method_idx + 1] == "full"
