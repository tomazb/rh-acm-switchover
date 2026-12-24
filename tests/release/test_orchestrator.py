from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest

from tests.release.adapters.common import AssertionRecord, ReportArtifact, StreamResult
from tests.release.checks.rbac_certification import CertificationResult
from tests.release.checks.static_gates import GateCommand, GateResult
from tests.release.conftest import ReleaseOptions
from tests.release.contracts.loader import load_profile
from tests.release.contracts.models import (
    RBACCertificationHubProfile,
    RBACCertificationProfile,
    ReleaseMetadataProfile,
    ScenarioProfile,
)
from tests.release.orchestrator import (
    OcDiscoveryClient,
    _execute_stream_scenarios,
    _finalize_run,
    _normalized_runtime_sources,
    _run_static_gates,
    _runtime_parity,
    run_release_certification,
)
from tests.release.preflight_report_helpers import (
    build_real_collection_preflight_report,
    build_real_python_preflight_report,
    collection_preflight_result,
)
from tests.release.reporting.artifacts import ReleaseArtifacts
from tests.release.scenarios.catalog import (
    ScenarioDefinition,
    ScenarioLifecycle,
    ScenarioSupport,
    select_release_matrix,
)


class FakeDiscoveryClient:
    test_only = True

    def __init__(self, *, primary: bool, applications_by_namespace: dict[str, list[dict]] | None = None) -> None:
        self.primary = primary
        self.applications_by_namespace = applications_by_namespace or {}
        self.calls: list[tuple[str, str | None]] = []

    def list_resources(self, resource: str, namespace: str | None = None) -> list[dict]:
        self.calls.append((resource, namespace))
        if resource == "multiclusterhubs":
            return [{"status": {"currentVersion": "2.12.0"}}]
        if resource == "backupschedules":
            return [{"metadata": {"name": "schedule"}, "spec": {"paused": False}}] if self.primary else []
        if resource == "restores":
            return [] if self.primary else [{"metadata": {"name": "restore"}, "status": {"phase": "Enabled"}}]
        if resource == "managedclusters":
            return [
                {"metadata": {"name": "cluster-a"}},
                {"metadata": {"name": "cluster-b"}},
            ]
        if resource == "applications.argoproj.io":
            return list(self.applications_by_namespace.get(namespace or "", []))
        if resource == "backupstoragelocations":
            return [{"metadata": {"name": "default"}, "status": {"phase": "Available"}}]
        return []


class MissingBackupStorageDiscoveryClient(FakeDiscoveryClient):
    def list_resources(self, resource: str, namespace: str | None = None) -> list[dict]:
        if resource == "backupstoragelocations":
            return []
        return super().list_resources(resource, namespace)


class RealisticDiscoveryClient(FakeDiscoveryClient):
    test_only = False


class FakeAdapter:
    test_only = True

    def __init__(self, stream: str) -> None:
        self.stream = stream
        self.calls: list[dict] = []

    def execute(
        self,
        scenario_id: str,
        *,
        timeout_seconds: int | None,
        env: dict | None,
        extra_args: tuple[str, ...],
    ):
        self.calls.append(
            {
                "scenario_id": scenario_id,
                "timeout_seconds": timeout_seconds,
                "env": env,
                "extra_args": extra_args,
            }
        )
        return StreamResult(
            stream=self.stream,
            scenario_id=scenario_id,
            status="passed",
            command=[self.stream, scenario_id],
            returncode=0,
            stdout_path=None,
            stderr_path=None,
            reports=[],
            assertions=[
                AssertionRecord(
                    capability=scenario_id,
                    name="exit-code",
                    status="passed",
                    expected="0",
                    actual="0",
                    evidence_path=None,
                    message="passed",
                )
            ],
            started_at="2026-05-05T00:00:00+00:00",
            ended_at="2026-05-05T00:00:01+00:00",
        )


class FailingAdapter(FakeAdapter):
    def execute(
        self,
        scenario_id: str,
        *,
        timeout_seconds: int | None,
        env: dict | None,
        extra_args: tuple[str, ...],
    ):
        raise RuntimeError("adapter boom")


class RealisticAdapter(FakeAdapter):
    test_only = False


class SwitchingAdapter(FakeAdapter):
    def __init__(
        self,
        stream: str,
        *,
        primary_client: FakeDiscoveryClient,
        secondary_client: FakeDiscoveryClient,
    ) -> None:
        super().__init__(stream)
        self.primary_client = primary_client
        self.secondary_client = secondary_client

    def execute(
        self,
        scenario_id: str,
        *,
        timeout_seconds: int | None,
        env: dict | None,
        extra_args: tuple[str, ...],
    ):
        result = super().execute(
            scenario_id,
            timeout_seconds=timeout_seconds,
            env=env,
            extra_args=extra_args,
        )
        self.primary_client.primary = False
        self.secondary_client.primary = True
        return result


def test_execute_stream_scenarios_serializes_stream_result_contract() -> None:
    scenario = ScenarioDefinition(
        id="contract-scenario",
        required=True,
        streams=("python",),
        mutates_lab=False,
        runtime_parity_required=False,
        lifecycle=ScenarioLifecycle(
            initial_primary=None,
            final_primary=None,
            mutates_lab=False,
            reset_required=False,
        ),
        support=ScenarioSupport(),
    )

    results = _execute_stream_scenarios(
        scenarios=(scenario,),
        scenario_profiles={},
        stream_profiles={},
        adapters={"python": FakeAdapter("python")},
    )

    assert results == [
        {
            "stream": "python",
            "scenario_id": "contract-scenario",
            "status": "passed",
            "command": ["python", "contract-scenario"],
            "returncode": 0,
            "stdout_path": None,
            "stderr_path": None,
            "reports": [],
            "assertions": [
                {
                    "capability": "contract-scenario",
                    "name": "exit-code",
                    "status": "passed",
                    "expected": "0",
                    "actual": "0",
                    "evidence_path": None,
                    "message": "passed",
                }
            ],
            "started_at": "2026-05-05T00:00:00+00:00",
            "ended_at": "2026-05-05T00:00:01+00:00",
            "required": True,
        }
    ]


def _release_options(tmp_path: Path, *, mode: str = "certification") -> ReleaseOptions:
    return ReleaseOptions(
        profile_path=Path("tests/release/profiles/dev-minimal.example.yaml"),
        mode=mode,
        scenarios=(),
        streams=(),
        artifact_dir=tmp_path,
        allow_dirty=True,
    )


def _passing_gate(command: GateCommand, artifact_dir: Path) -> GateResult:
    artifact_dir.mkdir(parents=True, exist_ok=True)
    stdout = artifact_dir / f"{command.gate_id}-{command.label}.stdout"
    stderr = artifact_dir / f"{command.gate_id}-{command.label}.stderr"
    stdout.write_text("ok\n", encoding="utf-8")
    stderr.write_text("", encoding="utf-8")
    return GateResult(
        command.gate_id,
        command.label,
        command.command,
        0,
        "passed",
        str(stdout),
        str(stderr),
        True,
    )


def test_static_gates_preserve_timeouts_and_discard_the_collection_archive(tmp_path: Path) -> None:
    profile = load_profile("tests/release/profiles/dev-minimal.example.yaml")
    artifacts = ReleaseArtifacts.create(root=tmp_path / "runs", run_id="run-1")
    gate_calls = {}

    def capture_gate(command: GateCommand, artifact_dir: Path) -> GateResult:
        gate_calls[(command.gate_id, command.label)] = command
        if command.gate_id == "collection-build-install":
            output_dir = Path(command.command[-1])
            assert output_dir.is_dir()
            assert not output_dir.is_relative_to(artifacts.run_dir)
            (output_dir / "collection.tar.gz").write_bytes(b"test archive")
        if command.gate_id == "collection-playbook-syntax":
            build = gate_calls[("collection-build-install", "ansible-galaxy-build")]
            assert not Path(build.command[-1]).exists()
        return _passing_gate(command, artifact_dir)

    status, _ = _run_static_gates(
        release_profile=profile,
        repo_root=tmp_path / "source",
        artifacts=artifacts,
        selected_streams=("python", "ansible"),
        gate_runner=capture_gate,
    )

    assert status == "passed"
    build = gate_calls[("collection-build-install", "ansible-galaxy-build")]
    assert build.command[-2] == "--output-path"
    assert not Path(build.command[-1]).exists()
    for gate_id, label in (
        ("root-non-e2e-tests", "pytest-root"),
        ("collection-unit-tests", "pytest-collection-unit"),
        ("collection-integration-tests", "pytest-collection-integration"),
        ("collection-scenario-tests", "pytest-collection-scenario"),
    ):
        assert gate_calls[(gate_id, label)].timeout_seconds > 300
    assert gate_calls[("python-cli-smoke", "help")].timeout_seconds == 300


def test_finalize_run_fails_closed_for_empty_matrix_validation_payload(tmp_path: Path) -> None:
    artifacts = ReleaseArtifacts.create(root=tmp_path, run_id="run-1")
    artifacts.write_json("redaction.json", {"schema_version": 1, "rejected_artifacts": [], "warnings": []})
    matrix = select_release_matrix(
        enabled_streams=("python", "ansible"),
        scenario_filters=(),
        stream_filters=(),
        profile_scenarios=(ScenarioProfile(id="static-gates"),),
    )
    manifest = {
        "schema_version": 1,
        "run_id": "run-1",
        "profile": {"name": "test-profile"},
        "matrix": {"scenario_ids": list(matrix.scenario_ids), "hash": matrix.matrix_hash},
        "warnings": [],
    }

    summary = _finalize_run(
        artifacts=artifacts,
        release_options=_release_options(tmp_path),
        matrix=matrix,
        manifest=manifest,
        certification_eligible=True,
        results=[
            {
                "stream": "local",
                "scenario_id": "static-gates",
                "status": "passed",
                "required": True,
                "assertions": [],
            }
        ],
        runtime_parity={"status": "passed"},
        final_baseline={"status": "passed"},
        recovery={"status": "passed", "hard_stops": []},
        mandatory_argocd={"status": "passed"},
        release_metadata={"status": "passed"},
        matrix_validation={},
    )

    assert summary["status"] == "failed"
    assert summary["matrix_validation"] == {}
    assert "matrix validation failed: matrix validation failed" in summary["failure_reasons"]


def test_orchestrator_writes_required_artifacts_with_fake_lab(tmp_path: Path) -> None:
    profile = load_profile("tests/release/profiles/dev-minimal.example.yaml")
    artifacts = ReleaseArtifacts.create(root=tmp_path, run_id="run-1")
    python = FakeAdapter("python")
    ansible = FakeAdapter("ansible")

    summary = run_release_certification(
        release_options=_release_options(tmp_path),
        release_profile=profile,
        artifacts=artifacts,
        repo_root=Path.cwd(),
        discovery_clients={
            "primary": FakeDiscoveryClient(primary=True),
            "secondary": FakeDiscoveryClient(primary=False),
        },
        adapters={"python": python, "ansible": ansible},
        gate_runner=_passing_gate,
    )

    assert summary["certification_eligible"] is False
    assert "run is not certification eligible" in summary["failure_reasons"]
    for filename in [
        "manifest.json",
        "scenario-results.json",
        "runtime-parity.json",
        "summary.json",
        "release-report.md",
        "environment-fingerprint-initial.json",
        "environment-fingerprint-final.json",
    ]:
        assert (artifacts.run_dir / filename).exists()
    assert [call["scenario_id"] for call in python.calls] == ["preflight"]
    assert [call["scenario_id"] for call in ansible.calls] == ["preflight"]
    manifest = json.loads((artifacts.run_dir / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["profile"]["name"] == "dev-minimal-release"


def test_orchestrator_static_gate_secret_failure_reaches_summary(
    tmp_path: Path,
) -> None:
    profile = load_profile("tests/release/profiles/dev-minimal.example.yaml")
    artifacts = ReleaseArtifacts.create(root=tmp_path, run_id="run-1")
    primary = FakeDiscoveryClient(primary=True)
    secondary = FakeDiscoveryClient(primary=False)
    python = FakeAdapter("python")
    ansible = FakeAdapter("ansible")

    def failed_gate(command: GateCommand, artifact_dir: Path) -> GateResult:
        artifact_dir.mkdir(parents=True, exist_ok=True)
        stdout = artifact_dir / f"{command.gate_id}-{command.label}.stdout"
        stderr = artifact_dir / f"{command.gate_id}-{command.label}.stderr"
        stdout.write_text("", encoding="utf-8")
        stderr.write_text("Captured output was rejected by the sanitizer\n", encoding="utf-8")
        return GateResult(
            command.gate_id,
            command.label,
            command.command,
            0,
            "failed",
            str(stdout),
            str(stderr),
            True,
        )

    summary = run_release_certification(
        release_options=_release_options(tmp_path),
        release_profile=profile,
        artifacts=artifacts,
        repo_root=Path.cwd(),
        discovery_clients={
            "primary": primary,
            "secondary": secondary,
        },
        adapters={"python": python, "ansible": ansible},
        gate_runner=failed_gate,
    )

    scenario_results = json.loads((artifacts.run_dir / "scenario-results.json").read_text(encoding="utf-8"))
    static_gate = next(item for item in scenario_results["scenario_statuses"] if item["scenario_id"] == "static-gates")
    assert static_gate["status"] == "failed"
    assert "required scenario failed: static-gates" in summary["failure_reasons"]
    assert primary.calls == []
    assert secondary.calls == []
    assert python.calls == []
    assert ansible.calls == []


def test_orchestrator_records_adapter_exceptions_as_failed_results(
    tmp_path: Path,
) -> None:
    profile = load_profile("tests/release/profiles/dev-minimal.example.yaml")
    artifacts = ReleaseArtifacts.create(root=tmp_path, run_id="run-1")

    summary = run_release_certification(
        release_options=_release_options(tmp_path),
        release_profile=profile,
        artifacts=artifacts,
        repo_root=Path.cwd(),
        discovery_clients={
            "primary": FakeDiscoveryClient(primary=True),
            "secondary": FakeDiscoveryClient(primary=False),
        },
        adapters={
            "python": FailingAdapter("python"),
            "ansible": FakeAdapter("ansible"),
        },
        gate_runner=_passing_gate,
    )

    scenario_results = json.loads((artifacts.run_dir / "scenario-results.json").read_text(encoding="utf-8"))
    preflight = next(item for item in scenario_results["scenario_statuses"] if item["scenario_id"] == "preflight")
    python_result = next(
        item
        for item in scenario_results["results"]
        if item["scenario_id"] == "preflight" and item["stream"] == "python"
    )
    assert preflight["status"] == "failed"
    assert python_result["assertions"][0]["name"] == "adapter-execution"
    assert "required scenario failed: preflight" in summary["failure_reasons"]


def test_orchestrator_uses_profile_live_rbac_certification_scope(
    monkeypatch,
    tmp_path: Path,
) -> None:
    loaded = load_profile("tests/release/profiles/dev-minimal.example.yaml")
    certification_scope = RBACCertificationProfile(
        primary=RBACCertificationHubProfile(
            role="operator",
            namespace="custom-primary-ns",
            service_account="custom-primary-sa",
            include_decommission=False,
            include_old_hub_finalization=True,
        ),
        secondary=RBACCertificationHubProfile(
            role="validator",
            namespace="custom-secondary-ns",
            service_account="custom-secondary-sa",
            include_decommission=False,
            include_old_hub_finalization=False,
        ),
    )
    profile = replace(
        loaded.profile,
        scenarios=loaded.profile.scenarios
        + (
            ScenarioProfile(
                id="rbac-bootstrap-live",
                required=True,
                rbac_certification=certification_scope,
            ),
        ),
    )
    release_profile = replace(loaded, profile=profile)
    artifacts = ReleaseArtifacts.create(root=tmp_path, run_id="run-1")
    calls = []

    def fake_certify(**kwargs):
        calls.append(kwargs)
        return CertificationResult(status="passed", assertions=[])

    monkeypatch.setattr(
        "tests.release.orchestrator.certify_rbac_permissions",
        fake_certify,
    )

    run_release_certification(
        release_options=replace(
            _release_options(tmp_path),
            scenarios=("rbac-bootstrap-live",),
        ),
        release_profile=release_profile,
        artifacts=artifacts,
        repo_root=Path.cwd(),
        discovery_clients={
            "primary": FakeDiscoveryClient(primary=True),
            "secondary": FakeDiscoveryClient(primary=False),
        },
        adapters={"python": FakeAdapter("python"), "ansible": FakeAdapter("ansible")},
        gate_runner=_passing_gate,
    )

    assert [
        (
            call["hub_name"],
            call["role"],
            call["namespace"],
            call["service_account"],
            call["include_decommission"],
            call["include_old_hub_finalization"],
        )
        for call in calls
    ] == [
        (
            "primary",
            "operator",
            "custom-primary-ns",
            "custom-primary-sa",
            False,
            True,
        ),
        (
            "secondary",
            "validator",
            "custom-secondary-ns",
            "custom-secondary-sa",
            False,
            False,
        ),
    ]


def test_orchestrator_required_live_rbac_skip_fails_required_scenario(
    monkeypatch,
    tmp_path: Path,
) -> None:
    monkeypatch.delenv("ACM_ENABLE_LIVE_RBAC_CERTIFICATION", raising=False)
    loaded = load_profile("tests/release/profiles/dev-minimal.example.yaml")
    profile = replace(
        loaded.profile,
        scenarios=loaded.profile.scenarios
        + (
            ScenarioProfile(
                id="rbac-bootstrap-live",
                required=True,
            ),
        ),
    )
    release_profile = replace(loaded, profile=profile)
    artifacts = ReleaseArtifacts.create(root=tmp_path, run_id="run-1")

    summary = run_release_certification(
        release_options=replace(
            _release_options(tmp_path),
            scenarios=("rbac-bootstrap-live",),
        ),
        release_profile=release_profile,
        artifacts=artifacts,
        repo_root=Path.cwd(),
        discovery_clients={
            "primary": FakeDiscoveryClient(primary=True),
            "secondary": FakeDiscoveryClient(primary=False),
        },
        adapters={"python": FakeAdapter("python"), "ansible": FakeAdapter("ansible")},
        gate_runner=_passing_gate,
    )

    scenario_results = json.loads((artifacts.run_dir / "scenario-results.json").read_text(encoding="utf-8"))
    rbac_live = next(
        item for item in scenario_results["scenario_statuses"] if item["scenario_id"] == "rbac-bootstrap-live"
    )
    assert rbac_live["status"] == "failed"
    assert "required scenario failed: rbac-bootstrap-live" in summary["failure_reasons"]


def test_orchestrator_stops_before_mutation_when_lab_readiness_fails(
    tmp_path: Path,
) -> None:
    profile = load_profile("tests/release/profiles/dev-minimal.example.yaml")
    artifacts = ReleaseArtifacts.create(root=tmp_path, run_id="run-1")
    primary = MissingBackupStorageDiscoveryClient(primary=True)
    secondary = MissingBackupStorageDiscoveryClient(primary=False)
    python = FakeAdapter("python")
    ansible = FakeAdapter("ansible")

    summary = run_release_certification(
        release_options=_release_options(tmp_path),
        release_profile=profile,
        artifacts=artifacts,
        repo_root=Path.cwd(),
        discovery_clients={
            "primary": primary,
            "secondary": secondary,
        },
        adapters={"python": python, "ansible": ansible},
        gate_runner=_passing_gate,
    )

    scenario_results = json.loads((artifacts.run_dir / "scenario-results.json").read_text(encoding="utf-8"))
    lab_readiness = next(
        item for item in scenario_results["scenario_statuses"] if item["scenario_id"] == "lab-readiness"
    )
    assert lab_readiness["status"] == "failed"
    assert "required scenario failed: lab-readiness" in summary["failure_reasons"]
    assert python.calls == []
    assert ansible.calls == []


def test_normalized_runtime_sources_populates_argocd_management_from_reports_and_pause_markers(tmp_path: Path) -> None:
    python_dir = tmp_path / "python"
    ansible_dir = tmp_path / "ansible"
    python_dir.mkdir()
    ansible_dir.mkdir()
    (python_dir / "switchover-report.json").write_text(
        json.dumps({"schema_version": "1.0", "source": "acm_switchover.py", "argocd": {"run_id": "run-1"}}),
        encoding="utf-8",
    )
    (ansible_dir / "switchover-report.json").write_text(
        json.dumps({"schema_version": "1.0", "source": "tomazb.acm_switchover", "argocd": {"run_id": "run-1"}}),
        encoding="utf-8",
    )
    (python_dir / "state.json").write_text(
        json.dumps(
            {
                "config": {
                    "resume_summary": {"resume_start_phase": "activation"},
                    "argocd_run_id": "run-1",
                    "argocd_discovery_namespaces": {"secondary": ["argocd"]},
                }
            }
        ),
        encoding="utf-8",
    )
    (ansible_dir / "checkpoint.json").write_text(
        json.dumps(
            {
                "operational_data": {
                    "resume_summary": {"resume_start_phase": "activation"},
                    "argocd_run_id": "run-1",
                    "argocd_discovery_namespaces": {"secondary": ["argocd"]},
                }
            }
        ),
        encoding="utf-8",
    )
    results = [
        {
            "stream": "python",
            "scenario_id": "argocd-managed-switchover",
            "stdout_path": str(python_dir / "stdout.txt"),
            "reports": [{"type": "switchover", "path": str(python_dir / "switchover-report.json")}],
        },
        {
            "stream": "ansible",
            "scenario_id": "argocd-managed-switchover",
            "stdout_path": str(ansible_dir / "stdout.txt"),
            "reports": [{"type": "switchover", "path": str(ansible_dir / "switchover-report.json")}],
        },
    ]
    discovery_clients = {
        "primary": FakeDiscoveryClient(primary=True),
        "secondary": FakeDiscoveryClient(
            primary=False,
            applications_by_namespace={
                "argocd": [
                    {
                        "metadata": {
                            "namespace": "argocd",
                            "name": "app-a",
                            "annotations": {"acm-switchover.argoproj.io/paused-by": "run-1"},
                        }
                    }
                ]
            },
        ),
    }

    sources = _normalized_runtime_sources(results, discovery_clients=discovery_clients)

    assert sources["Argo CD management"]["python"] == {
        "run_id_present": True,
        "paused_application_names": ["secondary:argocd/app-a"],
        "paused_application_count": 1,
        "run_id_preserved_for_retry": "preserved",
    }
    assert sources["Argo CD management"]["python"] == sources["Argo CD management"]["ansible"]


def test_normalized_runtime_sources_ignores_argocd_items_missing_name(tmp_path: Path) -> None:
    python_dir = tmp_path / "python"
    ansible_dir = tmp_path / "ansible"
    python_dir.mkdir()
    ansible_dir.mkdir()
    (python_dir / "switchover-report.json").write_text(
        json.dumps({"schema_version": "1.0", "source": "acm_switchover.py", "argocd": {"run_id": "run-1"}}),
        encoding="utf-8",
    )
    (ansible_dir / "switchover-report.json").write_text(
        json.dumps({"schema_version": "1.0", "source": "tomazb.acm_switchover", "argocd": {"run_id": "run-1"}}),
        encoding="utf-8",
    )
    (python_dir / "state.json").write_text(
        json.dumps(
            {
                "config": {
                    "resume_summary": {"resume_start_phase": "activation"},
                    "argocd_run_id": "run-1",
                    "argocd_discovery_namespaces": {"secondary": ["argocd"]},
                }
            }
        ),
        encoding="utf-8",
    )
    (ansible_dir / "checkpoint.json").write_text(
        json.dumps(
            {
                "operational_data": {
                    "resume_summary": {"resume_start_phase": "activation"},
                    "argocd_run_id": "run-1",
                    "argocd_discovery_namespaces": {"secondary": ["argocd"]},
                }
            }
        ),
        encoding="utf-8",
    )
    results = [
        {
            "stream": "python",
            "scenario_id": "argocd-managed-switchover",
            "stdout_path": str(python_dir / "stdout.txt"),
            "reports": [{"type": "switchover", "path": str(python_dir / "switchover-report.json")}],
        },
        {
            "stream": "ansible",
            "scenario_id": "argocd-managed-switchover",
            "stdout_path": str(ansible_dir / "stdout.txt"),
            "reports": [{"type": "switchover", "path": str(ansible_dir / "switchover-report.json")}],
        },
    ]
    discovery_clients = {
        "primary": FakeDiscoveryClient(primary=True),
        "secondary": FakeDiscoveryClient(
            primary=False,
            applications_by_namespace={
                "argocd": [
                    {
                        "metadata": {
                            "namespace": "argocd",
                            "annotations": {"acm-switchover.argoproj.io/paused-by": "run-1"},
                        }
                    },
                    {
                        "metadata": {
                            "namespace": "argocd",
                            "name": "app-a",
                            "annotations": {"acm-switchover.argoproj.io/paused-by": "run-1"},
                        }
                    },
                ]
            },
        ),
    }

    sources = _normalized_runtime_sources(results, discovery_clients=discovery_clients)

    assert sources["Argo CD management"]["python"]["paused_application_names"] == ["secondary:argocd/app-a"]
    assert sources["Argo CD management"]["python"] == sources["Argo CD management"]["ansible"]


def test_normalized_runtime_sources_ignores_non_mapping_state_payloads(tmp_path: Path) -> None:
    python_dir = tmp_path / "python"
    ansible_dir = tmp_path / "ansible"
    python_dir.mkdir()
    ansible_dir.mkdir()
    (python_dir / "switchover-report.json").write_text(
        json.dumps({"schema_version": "1.0", "source": "acm_switchover.py", "argocd": {"run_id": "run-1"}}),
        encoding="utf-8",
    )
    (ansible_dir / "switchover-report.json").write_text(
        json.dumps({"schema_version": "1.0", "source": "tomazb.acm_switchover", "argocd": {"run_id": "run-1"}}),
        encoding="utf-8",
    )
    (python_dir / "state.json").write_text(json.dumps(["not-a-mapping"]), encoding="utf-8")
    (ansible_dir / "checkpoint.json").write_text(json.dumps(["not-a-mapping"]), encoding="utf-8")
    results = [
        {
            "stream": "python",
            "scenario_id": "argocd-managed-switchover",
            "stdout_path": str(python_dir / "stdout.txt"),
            "reports": [{"type": "switchover", "path": str(python_dir / "switchover-report.json")}],
        },
        {
            "stream": "ansible",
            "scenario_id": "argocd-managed-switchover",
            "stdout_path": str(ansible_dir / "stdout.txt"),
            "reports": [{"type": "switchover", "path": str(ansible_dir / "switchover-report.json")}],
        },
    ]

    sources = _normalized_runtime_sources(results, discovery_clients={"secondary": FakeDiscoveryClient(primary=False)})

    assert sources["Argo CD management"]["python"] == {
        "run_id_present": True,
        "paused_application_names": [],
        "paused_application_count": 0,
        "run_id_preserved_for_retry": "not_applicable",
    }
    assert sources["Argo CD management"]["python"] == sources["Argo CD management"]["ansible"]


def test_normalized_runtime_sources_ignores_malformed_argocd_entries(tmp_path: Path) -> None:
    python_dir = tmp_path / "python"
    ansible_dir = tmp_path / "ansible"
    python_dir.mkdir()
    ansible_dir.mkdir()
    (python_dir / "switchover-report.json").write_text(
        json.dumps({"schema_version": "1.0", "source": "acm_switchover.py", "argocd": {"run_id": "run-1"}}),
        encoding="utf-8",
    )
    (ansible_dir / "switchover-report.json").write_text(
        json.dumps({"schema_version": "1.0", "source": "tomazb.acm_switchover", "argocd": {"run_id": "run-1"}}),
        encoding="utf-8",
    )
    state_payload = {
        "config": {
            "resume_summary": {"resume_start_phase": "activation"},
            "argocd_run_id": "run-1",
            "argocd_discovery_namespaces": {"secondary": ["argocd"]},
        }
    }
    (python_dir / "state.json").write_text(json.dumps(state_payload), encoding="utf-8")
    (ansible_dir / "checkpoint.json").write_text(json.dumps(state_payload), encoding="utf-8")
    results = [
        {
            "stream": "python",
            "scenario_id": "argocd-managed-switchover",
            "stdout_path": str(python_dir / "stdout.txt"),
            "reports": [{"type": "switchover", "path": str(python_dir / "switchover-report.json")}],
        },
        {
            "stream": "ansible",
            "scenario_id": "argocd-managed-switchover",
            "stdout_path": str(ansible_dir / "stdout.txt"),
            "reports": [{"type": "switchover", "path": str(ansible_dir / "switchover-report.json")}],
        },
    ]
    discovery_clients = {
        "secondary": FakeDiscoveryClient(
            primary=False,
            applications_by_namespace={
                "argocd": [
                    "bad-entry",
                    {"metadata": "bad-metadata"},
                    {"metadata": {"annotations": "bad-annotations"}},
                    {
                        "metadata": {
                            "namespace": "argocd",
                            "name": "app-a",
                            "annotations": {"acm-switchover.argoproj.io/paused-by": "run-1"},
                        }
                    },
                ]
            },
        )
    }

    sources = _normalized_runtime_sources(results, discovery_clients=discovery_clients)

    assert sources["Argo CD management"]["python"]["paused_application_names"] == ["secondary:argocd/app-a"]
    assert sources["Argo CD management"]["python"] == sources["Argo CD management"]["ansible"]


def test_normalized_runtime_sources_skips_explicitly_empty_argocd_namespace_hints(tmp_path: Path) -> None:
    python_dir = tmp_path / "python"
    ansible_dir = tmp_path / "ansible"
    python_dir.mkdir()
    ansible_dir.mkdir()
    (python_dir / "switchover-report.json").write_text(
        json.dumps({"schema_version": "1.0", "source": "acm_switchover.py", "argocd": {"run_id": "run-1"}}),
        encoding="utf-8",
    )
    (ansible_dir / "switchover-report.json").write_text(
        json.dumps({"schema_version": "1.0", "source": "tomazb.acm_switchover", "argocd": {"run_id": "run-1"}}),
        encoding="utf-8",
    )
    state_payload = {
        "config": {
            "resume_summary": {"resume_start_phase": "activation"},
            "argocd_run_id": "run-1",
            "argocd_discovery_namespaces": {"secondary": []},
        }
    }
    (python_dir / "state.json").write_text(json.dumps(state_payload), encoding="utf-8")
    (ansible_dir / "checkpoint.json").write_text(json.dumps(state_payload), encoding="utf-8")
    results = [
        {
            "stream": "python",
            "scenario_id": "argocd-managed-switchover",
            "stdout_path": str(python_dir / "stdout.txt"),
            "reports": [{"type": "switchover", "path": str(python_dir / "switchover-report.json")}],
        },
        {
            "stream": "ansible",
            "scenario_id": "argocd-managed-switchover",
            "stdout_path": str(ansible_dir / "stdout.txt"),
            "reports": [{"type": "switchover", "path": str(ansible_dir / "switchover-report.json")}],
        },
    ]
    secondary = FakeDiscoveryClient(primary=False)

    sources = _normalized_runtime_sources(results, discovery_clients={"secondary": secondary})

    assert ("applications.argoproj.io", None) not in secondary.calls
    assert sources["Argo CD management"]["python"]["paused_application_names"] == []
    assert sources["Argo CD management"]["python"] == sources["Argo CD management"]["ansible"]


def test_runtime_parity_records_rbac_live_consistency_failure(tmp_path: Path) -> None:
    artifacts = ReleaseArtifacts.create(root=tmp_path, run_id="run-1")
    (tmp_path / "rbac-bootstrap-report.json").write_text(
        json.dumps({"status": "pass", "assets_applied": ["deploy/rbac/clusterrole.yaml"]}),
        encoding="utf-8",
    )
    results = [
        {
            "stream": "ansible",
            "scenario_id": "rbac-bootstrap",
            "status": "passed",
            "reports": [{"type": "rbac-bootstrap", "path": str(tmp_path / "rbac-bootstrap-report.json")}],
        },
        {
            "stream": "local",
            "scenario_id": "rbac-bootstrap-live",
            "status": "failed",
            "assertions": [{"status": "failed", "name": "core/pods:get@cluster"}],
            "reports": [],
        },
    ]

    payload = _runtime_parity(artifacts, results, discovery_clients={})

    assert payload["status"] == "failed"
    live_record = next(item for item in payload["comparisons"] if item["capability"] == "RBAC live consistency")
    assert live_record["status"] == "failed"


def test_runtime_parity_treats_optional_rbac_live_check_as_not_applicable(tmp_path: Path) -> None:
    artifacts = ReleaseArtifacts.create(root=tmp_path, run_id="run-1")
    (tmp_path / "rbac-bootstrap-report.json").write_text(
        json.dumps({"status": "pass", "assets_applied": ["deploy/rbac/clusterrole.yaml"]}),
        encoding="utf-8",
    )
    results = [
        {
            "stream": "ansible",
            "scenario_id": "rbac-bootstrap",
            "status": "passed",
            "reports": [{"type": "rbac-bootstrap", "path": str(tmp_path / "rbac-bootstrap-report.json")}],
        },
        {
            "stream": "local",
            "scenario_id": "rbac-bootstrap-live",
            "status": "not_applicable",
            "assertions": [],
            "reports": [],
        },
    ]

    payload = _runtime_parity(artifacts, results, discovery_clients={})

    assert payload["status"] == "not_applicable"
    live_record = next(item for item in payload["comparisons"] if item["capability"] == "RBAC live consistency")
    assert live_record["status"] == "not_applicable"


def test_runtime_parity_flags_unknown_bootstrap_status_when_bootstrap_evidence_is_malformed(tmp_path: Path) -> None:
    artifacts = ReleaseArtifacts.create(root=tmp_path, run_id="run-1")
    (tmp_path / "rbac-bootstrap-report.json").write_text(json.dumps(["bad-payload"]), encoding="utf-8")
    results = [
        {
            "stream": "ansible",
            "scenario_id": "rbac-bootstrap",
            "reports": [
                "bad-report-entry",
                {"type": "rbac-bootstrap", "path": str(tmp_path / "rbac-bootstrap-report.json")},
            ],
        },
        {
            "stream": "local",
            "scenario_id": "rbac-bootstrap-live",
            "status": "failed",
            "assertions": [{"status": "failed", "name": "core/pods:get@cluster"}],
            "reports": [],
        },
    ]

    payload = _runtime_parity(artifacts, results, discovery_clients={})

    live_record = next(item for item in payload["comparisons"] if item["capability"] == "RBAC live consistency")
    assert live_record["status"] == "failed"
    assert live_record["differences"] == [{"field": "live_status", "ansible": "unknown", "local": "failed"}]


def test_orchestrator_stops_before_mutation_when_baseline_check_fails(
    tmp_path: Path,
) -> None:
    loaded = load_profile("tests/release/profiles/dev-minimal.example.yaml")
    profile = replace(
        loaded.profile,
        baseline=replace(loaded.profile.baseline, initial_primary="secondary"),
    )
    release_profile = replace(loaded, profile=profile)
    artifacts = ReleaseArtifacts.create(root=tmp_path, run_id="run-1")
    python = FakeAdapter("python")
    ansible = FakeAdapter("ansible")

    summary = run_release_certification(
        release_options=_release_options(tmp_path),
        release_profile=release_profile,
        artifacts=artifacts,
        repo_root=Path.cwd(),
        discovery_clients={
            "primary": FakeDiscoveryClient(primary=True),
            "secondary": FakeDiscoveryClient(primary=False),
        },
        adapters={"python": python, "ansible": ansible},
        gate_runner=_passing_gate,
    )

    scenario_results = json.loads((artifacts.run_dir / "scenario-results.json").read_text(encoding="utf-8"))
    baseline_check = next(
        item for item in scenario_results["scenario_statuses"] if item["scenario_id"] == "baseline-check"
    )
    assert baseline_check["status"] == "failed"
    assert "required scenario failed: baseline-check" in summary["failure_reasons"]
    assert python.calls == []
    assert ansible.calls == []


def test_orchestrator_required_scenario_without_executable_streams_fails(
    tmp_path: Path,
) -> None:
    profile = load_profile("tests/release/profiles/dev-minimal.example.yaml")
    artifacts = ReleaseArtifacts.create(root=tmp_path, run_id="run-1")

    summary = run_release_certification(
        release_options=replace(_release_options(tmp_path), streams=("bash",)),
        release_profile=profile,
        artifacts=artifacts,
        repo_root=Path.cwd(),
        discovery_clients={
            "primary": FakeDiscoveryClient(primary=True),
            "secondary": FakeDiscoveryClient(primary=False),
        },
        adapters={"python": FakeAdapter("python"), "ansible": FakeAdapter("ansible")},
        gate_runner=_passing_gate,
    )

    scenario_results = json.loads((artifacts.run_dir / "scenario-results.json").read_text(encoding="utf-8"))
    preflight = next(item for item in scenario_results["scenario_statuses"] if item["scenario_id"] == "preflight")
    assert preflight["status"] == "failed"
    assert "required scenario failed: preflight" in summary["failure_reasons"]


def test_orchestrator_blocks_required_unsupported_pair_before_adapter_execution(
    tmp_path: Path,
) -> None:
    loaded = load_profile("tests/release/profiles/dev-minimal.example.yaml")
    profile = replace(
        loaded.profile,
        scenarios=loaded.profile.scenarios
        + (
            ScenarioProfile(
                id="full-restore",
                required=True,
                streams=("ansible",),
            ),
        ),
    )
    release_profile = replace(loaded, profile=profile)
    artifacts = ReleaseArtifacts.create(root=tmp_path, run_id="run-1")
    primary = FakeDiscoveryClient(primary=True)
    secondary = FakeDiscoveryClient(primary=False)
    python = FakeAdapter("python")
    ansible = FakeAdapter("ansible")
    gate_calls = []

    def tracking_gate(command: GateCommand, artifact_dir: Path) -> GateResult:
        gate_calls.append(command.gate_id)
        return _passing_gate(command, artifact_dir)

    summary = run_release_certification(
        release_options=replace(_release_options(tmp_path), scenarios=("full-restore",)),
        release_profile=release_profile,
        artifacts=artifacts,
        repo_root=Path.cwd(),
        discovery_clients={
            "primary": primary,
            "secondary": secondary,
        },
        adapters={"python": python, "ansible": ansible},
        gate_runner=tracking_gate,
    )

    scenario_results = json.loads((artifacts.run_dir / "scenario-results.json").read_text(encoding="utf-8"))
    full_restore = next(
        item
        for item in scenario_results["results"]
        if item["scenario_id"] == "full-restore" and item["stream"] == "ansible"
    )
    assert full_restore["status"] == "failed"
    assert full_restore["assertions"][0]["name"] == "matrix-support"
    assert scenario_results["matrix_validation"]["status"] == "failed"
    assert summary["status"] == "failed"
    assert any("matrix validation failed" in reason for reason in summary["failure_reasons"])
    assert primary.calls == []
    assert secondary.calls == []
    assert python.calls == []
    assert ansible.calls == []
    assert gate_calls == []
    for filename in [
        "manifest.json",
        "scenario-results.json",
        "runtime-parity.json",
        "recovery.json",
        "redaction.json",
        "summary.json",
        "release-report.md",
    ]:
        assert (artifacts.run_dir / filename).exists()


def test_orchestrator_records_optional_unsupported_pair_as_not_applicable(
    tmp_path: Path,
) -> None:
    loaded = load_profile("tests/release/profiles/dev-minimal.example.yaml")
    profile = replace(
        loaded.profile,
        scenarios=loaded.profile.scenarios
        + (
            ScenarioProfile(
                id="full-restore",
                required=False,
                streams=("ansible",),
            ),
        ),
    )
    release_profile = replace(loaded, profile=profile)
    artifacts = ReleaseArtifacts.create(root=tmp_path, run_id="run-1")
    python = FakeAdapter("python")
    ansible = FakeAdapter("ansible")

    summary = run_release_certification(
        release_options=_release_options(tmp_path),
        release_profile=release_profile,
        artifacts=artifacts,
        repo_root=Path.cwd(),
        discovery_clients={
            "primary": FakeDiscoveryClient(primary=True),
            "secondary": FakeDiscoveryClient(primary=False),
        },
        adapters={"python": python, "ansible": ansible},
        gate_runner=_passing_gate,
    )

    scenario_results = json.loads((artifacts.run_dir / "scenario-results.json").read_text(encoding="utf-8"))
    full_restore = next(
        item
        for item in scenario_results["results"]
        if item["scenario_id"] == "full-restore" and item["stream"] == "ansible"
    )
    assert full_restore["status"] == "not_applicable"
    assert full_restore["assertions"][0]["name"] == "matrix-support"
    assert scenario_results["matrix_validation"]["status"] == "passed"
    assert [call["scenario_id"] for call in ansible.calls] == ["preflight"]
    assert "matrix validation failed" not in "\n".join(summary["failure_reasons"])


def test_orchestrator_blocks_unsafe_mutating_sequence_and_reports_matrix_validation(
    tmp_path: Path,
) -> None:
    loaded = load_profile("tests/release/profiles/dev-minimal.example.yaml")
    profile = replace(
        loaded.profile,
        baseline=replace(loaded.profile.baseline, final_primary="secondary"),
        scenarios=(
            ScenarioProfile(id="static-gates"),
            ScenarioProfile(id="lab-readiness"),
            ScenarioProfile(id="baseline-check"),
            ScenarioProfile(id="preflight"),
            ScenarioProfile(id="python-passive-switchover", required=True),
            ScenarioProfile(id="ansible-passive-switchover", required=True),
            ScenarioProfile(id="runtime-parity"),
            ScenarioProfile(id="final-baseline-check"),
        ),
    )
    release_profile = replace(loaded, profile=profile)
    artifacts = ReleaseArtifacts.create(root=tmp_path, run_id="run-1")
    python = FakeAdapter("python")
    ansible = FakeAdapter("ansible")

    summary = run_release_certification(
        release_options=_release_options(tmp_path),
        release_profile=release_profile,
        artifacts=artifacts,
        repo_root=Path.cwd(),
        discovery_clients={
            "primary": FakeDiscoveryClient(primary=True),
            "secondary": FakeDiscoveryClient(primary=False),
        },
        adapters={"python": python, "ansible": ansible},
        gate_runner=_passing_gate,
    )

    manifest = json.loads((artifacts.run_dir / "manifest.json").read_text(encoding="utf-8"))
    scenario_results = json.loads((artifacts.run_dir / "scenario-results.json").read_text(encoding="utf-8"))
    report = (artifacts.run_dir / "release-report.md").read_text(encoding="utf-8")
    assert summary["matrix_validation"]["status"] == "failed"
    assert manifest["matrix"]["validation"]["status"] == "failed"
    assert scenario_results["matrix_validation"]["status"] == "failed"
    assert "requires reset/recovery" in report
    assert "## Matrix Validation" in report
    assert python.calls == []
    assert ansible.calls == []


def test_orchestrator_allows_focused_single_mutating_rerun_but_keeps_it_non_certification(
    tmp_path: Path,
) -> None:
    loaded = load_profile("tests/release/profiles/dev-minimal.example.yaml")
    profile = replace(
        loaded.profile,
        baseline=replace(loaded.profile.baseline, final_primary="secondary"),
        scenarios=loaded.profile.scenarios + (ScenarioProfile(id="python-passive-switchover", required=True),),
    )
    release_profile = replace(loaded, profile=profile)
    artifacts = ReleaseArtifacts.create(root=tmp_path, run_id="run-1")
    primary = FakeDiscoveryClient(primary=True)
    secondary = FakeDiscoveryClient(primary=False)
    python = SwitchingAdapter("python", primary_client=primary, secondary_client=secondary)
    ansible = FakeAdapter("ansible")

    summary = run_release_certification(
        release_options=replace(
            _release_options(tmp_path, mode="focused-rerun"),
            scenarios=("python-passive-switchover",),
        ),
        release_profile=release_profile,
        artifacts=artifacts,
        repo_root=Path.cwd(),
        discovery_clients={
            "primary": primary,
            "secondary": secondary,
        },
        adapters={"python": python, "ansible": ansible},
        gate_runner=_passing_gate,
    )

    assert summary["matrix_validation"]["status"] == "passed"
    assert summary["certification_eligible"] is False
    assert "release mode is not certification" in summary["failure_reasons"]
    assert [call["scenario_id"] for call in python.calls] == ["python-passive-switchover"]
    assert ansible.calls == []


def test_orchestrator_blocks_dirty_checkout_without_allow_dirty(
    monkeypatch,
    tmp_path: Path,
) -> None:
    profile = load_profile("tests/release/profiles/dev-minimal.example.yaml")
    artifacts = ReleaseArtifacts.create(root=tmp_path, run_id="run-1")
    python = RealisticAdapter("python")
    ansible = RealisticAdapter("ansible")

    monkeypatch.setattr(
        "tests.release.orchestrator._git_checkout_state",
        lambda repo_root: {"available": True, "dirty": True, "allow_dirty": False, "commit": "abc123", "warnings": []},
    )

    summary = run_release_certification(
        release_options=replace(_release_options(tmp_path), allow_dirty=False),
        release_profile=profile,
        artifacts=artifacts,
        repo_root=Path.cwd(),
        discovery_clients={
            "primary": RealisticDiscoveryClient(primary=True),
            "secondary": RealisticDiscoveryClient(primary=False),
        },
        adapters={"python": python, "ansible": ansible},
        gate_runner=_passing_gate,
    )

    manifest = json.loads((artifacts.run_dir / "manifest.json").read_text(encoding="utf-8"))
    assert summary["status"] == "failed"
    assert manifest["failure_reasons"] == [
        "release certification failed: RuntimeError: git checkout is dirty; rerun with --allow-dirty"
    ]
    assert python.calls == []
    assert ansible.calls == []


def test_orchestrator_dirty_allow_dirty_run_is_not_certification_eligible(
    monkeypatch,
    tmp_path: Path,
) -> None:
    profile = load_profile("tests/release/profiles/dev-minimal.example.yaml")
    artifacts = ReleaseArtifacts.create(root=tmp_path, run_id="run-1")

    monkeypatch.setattr(
        "tests.release.orchestrator._git_checkout_state",
        lambda repo_root: {"available": True, "dirty": True, "allow_dirty": True, "commit": "abc123", "warnings": []},
    )

    summary = run_release_certification(
        release_options=replace(_release_options(tmp_path), allow_dirty=True),
        release_profile=profile,
        artifacts=artifacts,
        repo_root=Path.cwd(),
        discovery_clients={
            "primary": RealisticDiscoveryClient(primary=True),
            "secondary": RealisticDiscoveryClient(primary=False),
        },
        adapters={"python": RealisticAdapter("python"), "ansible": RealisticAdapter("ansible")},
        gate_runner=_passing_gate,
    )

    manifest = json.loads((artifacts.run_dir / "manifest.json").read_text(encoding="utf-8"))
    assert summary["certification_eligible"] is False
    assert "run is not certification eligible" in summary["failure_reasons"]
    assert manifest["git"] == {
        "available": True,
        "dirty": True,
        "allow_dirty": True,
        "commit": "abc123",
        "warnings": [],
    }


def test_orchestrator_records_release_metadata_failure(
    monkeypatch,
    tmp_path: Path,
) -> None:
    loaded = load_profile("tests/release/profiles/dev-minimal.example.yaml")
    profile = replace(
        loaded.profile,
        release=ReleaseMetadataProfile(expected_version="9.9.9", metadata_files=("README.md",)),
    )
    release_profile = replace(loaded, profile=profile)
    artifacts = ReleaseArtifacts.create(root=tmp_path / "artifacts", run_id="run-1")
    (tmp_path / "README.md").write_text("Version 1.0.0\n", encoding="utf-8")

    monkeypatch.setattr(
        "tests.release.orchestrator._git_checkout_state",
        lambda repo_root: {"available": True, "dirty": False, "allow_dirty": False, "commit": "abc123", "warnings": []},
    )

    summary = run_release_certification(
        release_options=replace(_release_options(tmp_path / "artifacts"), allow_dirty=False),
        release_profile=release_profile,
        artifacts=artifacts,
        repo_root=tmp_path,
        discovery_clients={
            "primary": RealisticDiscoveryClient(primary=True),
            "secondary": RealisticDiscoveryClient(primary=False),
        },
        adapters={"python": RealisticAdapter("python"), "ansible": RealisticAdapter("ansible")},
        gate_runner=_passing_gate,
    )

    manifest = json.loads((artifacts.run_dir / "manifest.json").read_text(encoding="utf-8"))
    assert summary["release_metadata"]["status"] == "failed"
    assert "release metadata failed" in summary["failure_reasons"]
    assert manifest["release_metadata"]["status"] == "failed"
    assert manifest["release_metadata"]["hash"] is None


def test_orchestrator_writes_recovery_budget_from_profile(
    monkeypatch,
    tmp_path: Path,
) -> None:
    loaded = load_profile("tests/release/profiles/dev-minimal.example.yaml")
    profile = replace(
        loaded.profile,
        recovery=replace(loaded.profile.recovery, total_budget_minutes=17),
    )
    release_profile = replace(loaded, profile=profile)
    artifacts = ReleaseArtifacts.create(root=tmp_path, run_id="run-1")

    monkeypatch.setattr(
        "tests.release.orchestrator._git_checkout_state",
        lambda repo_root: {"available": True, "dirty": False, "allow_dirty": False, "commit": "abc123", "warnings": []},
    )

    run_release_certification(
        release_options=replace(_release_options(tmp_path), allow_dirty=False),
        release_profile=release_profile,
        artifacts=artifacts,
        repo_root=Path.cwd(),
        discovery_clients={
            "primary": FakeDiscoveryClient(primary=True),
            "secondary": FakeDiscoveryClient(primary=False),
        },
        adapters={"python": FakeAdapter("python"), "ansible": FakeAdapter("ansible")},
        gate_runner=_passing_gate,
    )

    recovery = json.loads((artifacts.run_dir / "recovery.json").read_text(encoding="utf-8"))
    assert recovery["budget_minutes"] == 17
    assert recovery["hard_stops"] == []


def test_oc_discovery_client_raises_explicit_error_when_oc_is_missing(monkeypatch) -> None:
    def fail_run(*args, **kwargs):
        raise FileNotFoundError("oc")

    monkeypatch.setattr("tests.release.orchestrator.subprocess.run", fail_run)

    client = OcDiscoveryClient(kubeconfig="/missing", context="ctx")

    with pytest.raises(RuntimeError, match="discovery failed for managedclusters.*FileNotFoundError"):
        client.list_resources("managedclusters")


def test_oc_discovery_client_raises_explicit_error_on_invalid_json(monkeypatch) -> None:
    class Completed:
        returncode = 0
        stdout = "{not-json"

    def bad_json(*args, **kwargs):
        return Completed()

    monkeypatch.setattr("tests.release.orchestrator.subprocess.run", bad_json)

    client = OcDiscoveryClient(kubeconfig="/missing", context="ctx")

    with pytest.raises(RuntimeError, match="discovery failed for managedclusters.*invalid JSON"):
        client.list_resources("managedclusters")


def test_orchestrator_records_discovery_failure_in_manifest(
    monkeypatch,
    tmp_path: Path,
) -> None:
    def fail_run(*args, **kwargs):
        raise FileNotFoundError("oc")

    monkeypatch.setattr("tests.release.orchestrator.subprocess.run", fail_run)
    monkeypatch.setattr(
        "tests.release.orchestrator._git_checkout_state",
        lambda repo_root: {"available": True, "dirty": False, "allow_dirty": False, "commit": "abc123", "warnings": []},
    )
    profile = load_profile("tests/release/profiles/dev-minimal.example.yaml")
    artifacts = ReleaseArtifacts.create(root=tmp_path, run_id="run-1")

    summary = run_release_certification(
        release_options=replace(_release_options(tmp_path), allow_dirty=False),
        release_profile=profile,
        artifacts=artifacts,
        repo_root=Path.cwd(),
        discovery_clients={
            "primary": OcDiscoveryClient(kubeconfig="/missing", context="primary"),
            "secondary": OcDiscoveryClient(kubeconfig="/missing", context="secondary"),
        },
        adapters={"python": FakeAdapter("python"), "ansible": FakeAdapter("ansible")},
        gate_runner=_passing_gate,
    )

    manifest = json.loads((artifacts.run_dir / "manifest.json").read_text(encoding="utf-8"))
    assert summary["status"] == "failed"
    assert "discovery failed for multiclusterhubs" in manifest["failure_reasons"][0]


def test_orchestrator_marks_manifest_failed_on_unexpected_exception(
    tmp_path: Path,
) -> None:
    profile = load_profile("tests/release/profiles/dev-minimal.example.yaml")
    artifacts = ReleaseArtifacts.create(root=tmp_path, run_id="run-1")

    summary = run_release_certification(
        release_options=_release_options(tmp_path),
        release_profile=profile,
        artifacts=artifacts,
        repo_root=Path.cwd(),
        discovery_clients={"primary": FakeDiscoveryClient(primary=True)},
        adapters={"python": FakeAdapter("python"), "ansible": FakeAdapter("ansible")},
        gate_runner=_passing_gate,
    )

    manifest = json.loads((artifacts.run_dir / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["status"] == "failed"
    assert summary["status"] == "failed"
    assert manifest["failure_reasons"][0].startswith("release certification failed: KeyError")


def test_short_circuit_finalize_writes_not_applicable_artifacts_and_delegates(tmp_path: Path) -> None:
    from tests.release.orchestrator import _short_circuit_finalize

    artifacts = ReleaseArtifacts.create(root=tmp_path, run_id="short-circuit-test")
    captured: dict = {}

    def fake_finalize_run(**kwargs):
        captured.update(kwargs)
        return {"finalized": True}

    result = _short_circuit_finalize(
        artifacts=artifacts,
        release_options=_release_options(tmp_path),
        matrix=object(),
        manifest={"status": "running"},
        certification_eligible=False,
        results=[{"scenario": "static-gates"}],
        recovery={"budget": 0},
        mandatory_argocd={"status": "not_applicable"},
        release_metadata={"tag": "test"},
        matrix_validation={"blocked": False},
        finalize_run_fn=fake_finalize_run,
    )

    assert result == {"finalized": True}
    runtime_parity = json.loads((artifacts.run_dir / "runtime-parity.json").read_text(encoding="utf-8"))
    assert runtime_parity["status"] == "not_applicable"
    final_baseline = json.loads((artifacts.run_dir / "final-baseline.json").read_text(encoding="utf-8"))
    assert final_baseline == {"schema_version": 1, "status": "not_applicable", "assertions": []}
    assert captured["runtime_parity"] == runtime_parity
    assert captured["final_baseline"] == {"status": "not_applicable", "assertions": []}
    assert captured["mandatory_argocd"] == {"status": "not_applicable"}
    assert captured["results"] == [{"scenario": "static-gates"}]


def test_certify_hub_rbac_prefixes_assertions_and_scopes_artifact_dir(tmp_path: Path, monkeypatch) -> None:
    from tests.release import orchestrator as orch_module
    from tests.release.checks.rbac_certification import CertificationAssertion
    from tests.release.orchestrator import _certify_hub_rbac

    captured: dict = {}

    def fake_certify(**kwargs):
        captured.update(kwargs)
        return CertificationResult(
            status="passed",
            assertions=[
                CertificationAssertion(
                    capability="rbac",
                    name="read-backups",
                    status="passed",
                    expected="allowed",
                    actual="allowed",
                    evidence_path="evidence.json",
                    message="ok",
                )
            ],
        )

    monkeypatch.setattr(orch_module, "certify_rbac_permissions", fake_certify)

    result, assertions = _certify_hub_rbac(
        hub={"context": "primary-hub"},
        hub_name="primary",
        scenario_profiles={},
        rbac_cert_dir=tmp_path,
    )

    assert result.status == "passed"
    assert captured["hub_name"] == "primary"
    assert captured["artifact_dir"] == tmp_path / "primary"
    assert assertions == [
        {
            "capability": "rbac",
            "name": "primary:read-backups",
            "status": "passed",
            "expected": "allowed",
            "actual": "allowed",
            "evidence_path": "evidence.json",
            "message": "ok",
        }
    ]


def test_orchestrator_discovers_initial_fingerprint_once_with_backup_namespace(tmp_path: Path) -> None:
    profile = load_profile("tests/release/profiles/dev-minimal.example.yaml")
    artifacts = ReleaseArtifacts.create(root=tmp_path, run_id="run-1")
    primary = MissingBackupStorageDiscoveryClient(primary=True)
    secondary = MissingBackupStorageDiscoveryClient(primary=False)

    run_release_certification(
        release_options=_release_options(tmp_path),
        release_profile=profile,
        artifacts=artifacts,
        repo_root=Path.cwd(),
        discovery_clients={"primary": primary, "secondary": secondary},
        adapters={"python": FakeAdapter("python"), "ansible": FakeAdapter("ansible")},
        gate_runner=_passing_gate,
    )

    assert primary.calls.count(("multiclusterhubs", "open-cluster-management")) == 1
    assert secondary.calls.count(("multiclusterhubs", "open-cluster-management")) == 1
    assert ("backupschedules", "open-cluster-management-backup") in primary.calls
    assert ("restores", "open-cluster-management-backup") in secondary.calls
    initial_fp = json.loads((artifacts.run_dir / "environment-fingerprint-initial.json").read_text(encoding="utf-8"))
    assert initial_fp["lab_readiness"]["status"] == "failed"

    full_artifacts = ReleaseArtifacts.create(root=tmp_path / "full", run_id="run-2")
    full_primary = FakeDiscoveryClient(primary=True)
    full_secondary = FakeDiscoveryClient(primary=False)
    run_release_certification(
        release_options=_release_options(tmp_path / "full"),
        release_profile=profile,
        artifacts=full_artifacts,
        repo_root=Path.cwd(),
        discovery_clients={"primary": full_primary, "secondary": full_secondary},
        adapters={"python": FakeAdapter("python"), "ansible": FakeAdapter("ansible")},
        gate_runner=_passing_gate,
    )
    assert full_primary.calls.count(("multiclusterhubs", "open-cluster-management")) == 2
    assert ("backupstoragelocations", "open-cluster-management-backup") in full_primary.calls
    assert ("backupstoragelocations", "open-cluster-management-backup") in full_secondary.calls


def _argocd_profile(
    *,
    argocd_mandatory: bool,
    fixture_required: bool,
):
    loaded = load_profile("tests/release/profiles/dev-minimal.example.yaml")
    argocd = replace(
        loaded.profile.argocd,
        mandatory=argocd_mandatory,
        namespaces=("openshift-gitops",) if argocd_mandatory else (),
    )
    lab_readiness = replace(
        loaded.profile.baseline.lab_readiness,
        argocd_fixture=replace(loaded.profile.baseline.lab_readiness.argocd_fixture, required=fixture_required),
    )
    baseline = replace(loaded.profile.baseline, lab_readiness=lab_readiness)
    return replace(loaded, profile=replace(loaded.profile, argocd=argocd, baseline=baseline))


def test_orchestrator_marks_mandatory_argocd_failed_when_fixture_check_disabled(tmp_path: Path) -> None:
    release_profile = _argocd_profile(argocd_mandatory=True, fixture_required=False)
    artifacts = ReleaseArtifacts.create(root=tmp_path, run_id="run-1")

    summary = run_release_certification(
        release_options=_release_options(tmp_path),
        release_profile=release_profile,
        artifacts=artifacts,
        repo_root=Path.cwd(),
        discovery_clients={
            "primary": FakeDiscoveryClient(primary=True),
            "secondary": FakeDiscoveryClient(primary=False),
        },
        adapters={"python": FakeAdapter("python"), "ansible": FakeAdapter("ansible")},
        gate_runner=_passing_gate,
    )

    assert summary["mandatory_argocd"] == {"status": "failed"}
    assert "mandatory Argo CD failed" in summary["failure_reasons"]


def test_orchestrator_keeps_mandatory_argocd_passed_when_backup_storage_fails(tmp_path: Path) -> None:
    release_profile = _argocd_profile(argocd_mandatory=True, fixture_required=True)
    artifacts = ReleaseArtifacts.create(root=tmp_path, run_id="run-1")
    apps = {"openshift-gitops": [{"metadata": {"name": "acm-app"}}]}

    summary = run_release_certification(
        release_options=_release_options(tmp_path),
        release_profile=release_profile,
        artifacts=artifacts,
        repo_root=Path.cwd(),
        discovery_clients={
            "primary": MissingBackupStorageDiscoveryClient(primary=True, applications_by_namespace=apps),
            "secondary": MissingBackupStorageDiscoveryClient(primary=False, applications_by_namespace=apps),
        },
        adapters={"python": FakeAdapter("python"), "ansible": FakeAdapter("ansible")},
        gate_runner=_passing_gate,
    )

    assert summary["mandatory_argocd"] == {"status": "passed"}
    assert "required scenario failed: lab-readiness" in summary["failure_reasons"]
    assert "mandatory Argo CD failed" not in summary["failure_reasons"]


def test_orchestrator_marks_mandatory_argocd_failed_when_secondary_argocd_missing(tmp_path: Path) -> None:
    release_profile = _argocd_profile(argocd_mandatory=True, fixture_required=True)
    artifacts = ReleaseArtifacts.create(root=tmp_path, run_id="run-1")

    summary = run_release_certification(
        release_options=_release_options(tmp_path),
        release_profile=release_profile,
        artifacts=artifacts,
        repo_root=Path.cwd(),
        discovery_clients={
            "primary": FakeDiscoveryClient(
                primary=True,
                applications_by_namespace={"openshift-gitops": [{"metadata": {"name": "acm-app"}}]},
            ),
            "secondary": FakeDiscoveryClient(primary=False, applications_by_namespace={}),
        },
        adapters={"python": FakeAdapter("python"), "ansible": FakeAdapter("ansible")},
        gate_runner=_passing_gate,
    )

    assert summary["mandatory_argocd"] == {"status": "failed"}
    assert "mandatory Argo CD failed" in summary["failure_reasons"]


class _PreflightReportingAdapter(FakeAdapter):
    def __init__(
        self,
        stream: str,
        *,
        report_dir: Path,
        preflight_payload: dict,
        primary_client: FakeDiscoveryClient | None = None,
        secondary_client: FakeDiscoveryClient | None = None,
    ) -> None:
        super().__init__(stream)
        self.report_dir = report_dir
        self.preflight_payload = preflight_payload
        self.primary_client = primary_client
        self.secondary_client = secondary_client

    def execute(
        self,
        scenario_id: str,
        *,
        timeout_seconds: int | None,
        env: dict | None,
        extra_args: tuple[str, ...],
    ):
        result = super().execute(
            scenario_id,
            timeout_seconds=timeout_seconds,
            env=env,
            extra_args=extra_args,
        )
        reports: list[ReportArtifact] = []
        if scenario_id == "preflight":
            scenario_dir = self.report_dir / "scenarios" / scenario_id / self.stream
            scenario_dir.mkdir(parents=True, exist_ok=True)
            report_path = scenario_dir / "preflight-report.json"
            report_path.write_text(json.dumps(self.preflight_payload), encoding="utf-8")
            reports.append(
                ReportArtifact(
                    type="preflight",
                    path=str(report_path),
                    schema_version=self.preflight_payload.get("schema_version"),
                    required=True,
                )
            )
        elif scenario_id == "python-passive-switchover" and self.primary_client and self.secondary_client:
            self.primary_client.primary = False
            self.secondary_client.primary = True
        return replace(result, reports=reports)


def test_orchestrator_preflight_and_mutating_scenario_preserves_closing_evidence(tmp_path: Path) -> None:
    loaded = load_profile("tests/release/profiles/dev-minimal.example.yaml")
    profile = replace(
        loaded.profile,
        baseline=replace(loaded.profile.baseline, final_primary="secondary"),
        scenarios=(
            ScenarioProfile(id="preflight"),
            ScenarioProfile(id="python-passive-switchover"),
        ),
    )
    release_profile = replace(loaded, profile=profile)
    artifacts = ReleaseArtifacts.create(root=tmp_path, run_id="run-734")
    primary = FakeDiscoveryClient(primary=True)
    secondary = FakeDiscoveryClient(primary=False)

    python_preflight = build_real_python_preflight_report(
        [
            {"check": "API Connectivity (primary)", "passed": True, "critical": True, "message": "ok"},
            {"check": "API Connectivity (secondary)", "passed": True, "critical": True, "message": "ok"},
            {"check": "Cluster CLI", "passed": True, "critical": True, "message": "oc found"},
            {"check": "jq availability", "passed": True, "critical": False, "message": "jq found"},
            {"check": "ManagedClusters in backup", "passed": True, "critical": False, "message": "ok"},
            {"check": "RBAC Permissions (managed clusters)", "passed": True, "critical": False, "message": "skipped"},
            {"check": "Kubeconfig load", "passed": True, "critical": True, "message": "ok"},
            {"check": "Backup status", "passed": True, "critical": True, "message": "ok"},
        ]
    )
    collection_preflight = build_real_collection_preflight_report(
        [
            collection_preflight_result("preflight-kubeconfig-primary-connectivity"),
            collection_preflight_result("preflight-kubeconfig-secondary-connectivity"),
            collection_preflight_result("preflight-tooling-cluster-cli", severity="warning"),
            collection_preflight_result("preflight-tooling-jq", severity="warning"),
            collection_preflight_result("preflight-managed-clusters-backup-completed"),
            collection_preflight_result("preflight-managed-clusters-after-latest-backup"),
            collection_preflight_result("preflight-gitops-warning", severity="warning", status="fail"),
            collection_preflight_result("preflight-backup-latest"),
        ]
    )

    python = _PreflightReportingAdapter(
        "python",
        report_dir=artifacts.run_dir,
        preflight_payload=python_preflight,
        primary_client=primary,
        secondary_client=secondary,
    )
    ansible = _PreflightReportingAdapter(
        "ansible",
        report_dir=artifacts.run_dir,
        preflight_payload=collection_preflight,
    )

    summary = run_release_certification(
        release_options=replace(
            _release_options(tmp_path, mode="focused-rerun"),
            scenarios=("preflight", "python-passive-switchover"),
        ),
        release_profile=release_profile,
        artifacts=artifacts,
        repo_root=Path.cwd(),
        discovery_clients={"primary": primary, "secondary": secondary},
        adapters={"python": python, "ansible": ansible},
        gate_runner=_passing_gate,
    )

    assert summary["runtime_parity"]["status"] == "passed"
    preflight_cmp = next(
        item for item in summary["runtime_parity"]["comparisons"] if item["capability"] == "preflight validation"
    )
    assert preflight_cmp["status"] == "passed"
    assert preflight_cmp["differences"] == []

    # Closing evidence must be written after mutation + runtime parity.
    assert (artifacts.run_dir / "runtime-parity.json").exists()
    assert (artifacts.run_dir / "environment-fingerprint-final.json").exists()
    assert (artifacts.run_dir / "final-baseline.json").exists()
    assert (artifacts.run_dir / "summary.json").exists()
    assert (artifacts.run_dir / "release-report.md").exists()
    assert summary["final_baseline"]["status"] == "passed"


def test_runtime_parity_fails_on_real_preflight_shared_check_disagreement(tmp_path: Path) -> None:
    artifacts = ReleaseArtifacts.create(root=tmp_path, run_id="run-734-neg")
    py_path = tmp_path / "python-preflight-report.json"
    ans_path = tmp_path / "ansible-preflight-report.json"
    py_path.write_text(
        json.dumps(
            build_real_python_preflight_report(
                [
                    {"check": "API Connectivity (primary)", "passed": True, "critical": True, "message": "ok"},
                    {
                        "check": "DataProtectionApplication (secondary)",
                        "passed": False,
                        "critical": True,
                        "message": "no",
                    },
                ],
                status="fail",
            )
        ),
        encoding="utf-8",
    )
    ans_path.write_text(
        json.dumps(
            build_real_collection_preflight_report(
                [
                    collection_preflight_result("preflight-kubeconfig-primary-connectivity"),
                    collection_preflight_result("preflight-dpa-secondary"),
                ]
            )
        ),
        encoding="utf-8",
    )
    results = [
        {
            "stream": "python",
            "scenario_id": "preflight",
            "reports": [{"type": "preflight", "path": str(py_path)}],
        },
        {
            "stream": "ansible",
            "scenario_id": "preflight",
            "reports": [{"type": "preflight", "path": str(ans_path)}],
        },
    ]

    payload = _runtime_parity(artifacts, results, discovery_clients={})

    assert payload["status"] == "failed"
    preflight_cmp = next(item for item in payload["comparisons"] if item["capability"] == "preflight validation")
    assert preflight_cmp["status"] == "failed"
    assert {diff["field"] for diff in preflight_cmp["differences"]} == {
        "status",
        "critical_failure_count",
        "failed_check_ids",
        "failed_critical_check_ids",
    }
