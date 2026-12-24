from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

from lib.strict_read import StrictReadOutcome
from modules.preflight_coordinator import PreflightValidator
from tests.preflight_result_ids import shared_result_ids
from tests.release.orchestrator import _normalized_runtime_sources
from tests.release.preflight_report_helpers import (
    build_real_collection_preflight_report as _collection_preflight_report,
)
from tests.release.preflight_report_helpers import build_real_python_preflight_report as _python_preflight_report
from tests.release.preflight_report_helpers import collection_preflight_result as _collection_result
from tests.release.reporting.artifacts import ReleaseArtifacts
from tests.release.scenarios.runtime_parity import (
    _SHARED_PREFLIGHT_OPTIONAL_PASS_IDS,
    _SHARED_PREFLIGHT_SEVERITY_OVERRIDES,
    CAPABILITY_REQUIRED_FIELDS,
    ComparisonRecord,
    compare_normalized_records,
    normalize_argocd_management,
    normalize_checkpoint_artifact,
    normalize_decommission_artifact,
    normalize_operation_artifact,
    normalize_preflight,
    normalize_rbac_bootstrap_artifact,
    normalize_report_artifact,
    runtime_parity_not_applicable,
    write_runtime_parity_artifact,
)
from tests.release.test_release_certification import execute_runtime_parity


def test_comparison_record_serializes_required_fields() -> None:
    record = ComparisonRecord(
        capability="preflight validation",
        scenario_id="preflight",
        streams=("python", "ansible"),
        status="passed",
        required_fields=("status", "check_ids"),
        differences=[],
        evidence_paths=("scenario-results.json",),
    )

    payload = record.to_dict()

    assert payload["capability"] == "preflight validation"
    assert payload["streams"] == ["python", "ansible"]
    assert payload["required_fields"] == ["status", "check_ids"]


def test_runtime_parity_required_fields_cover_release_1710_guardrails() -> None:
    assert {
        "preflight validation",
        "Argo CD management",
        "switchover artifacts",
        "restore-only artifacts",
        "decommission artifacts",
        "RBAC/bootstrap artifacts",
        "checkpoints",
        "report artifacts",
    }.issubset(CAPABILITY_REQUIRED_FIELDS)
    assert CAPABILITY_REQUIRED_FIELDS["Argo CD management"] == (
        "run_id_present",
        "paused_application_names",
        "paused_application_count",
        "run_id_preserved_for_retry",
    )
    assert CAPABILITY_REQUIRED_FIELDS["checkpoints"] == (
        "resume_start_phase",
        "skipped_phases",
        "checkpoint_error_count",
        "identity_bound",
    )
    assert CAPABILITY_REQUIRED_FIELDS["RBAC/bootstrap artifacts"] == (
        "bootstrap_status",
        "manifest_assets",
        "include_decommission",
        "report_filename",
    )


def test_compare_normalized_records_passes_equal_required_fields() -> None:
    record = compare_normalized_records(
        capability="activation",
        scenario_id="python-passive-switchover",
        python={"status": "passed", "restore_name": "restore-acm", "duration": 10},
        ansible={"status": "passed", "restore_name": "restore-acm", "duration": 12},
        required_fields=("status", "restore_name"),
    )

    assert record.status == "passed"
    assert record.differences == []


def test_compare_normalized_records_fails_missing_source_field() -> None:
    record = compare_normalized_records(
        capability="activation",
        scenario_id="python-passive-switchover",
        python={"status": "passed"},
        ansible={"status": "passed", "restore_name": "restore-acm"},
        required_fields=("status", "restore_name"),
    )

    assert record.status == "failed"
    assert record.differences[0]["field"] == "restore_name"


def test_preflight_parity_policy_ids_are_declared_shared_ids() -> None:
    declared_shared = shared_result_ids()
    assert set(_SHARED_PREFLIGHT_SEVERITY_OVERRIDES).issubset(declared_shared)
    assert _SHARED_PREFLIGHT_OPTIONAL_PASS_IDS.issubset(declared_shared)


def test_normalize_preflight_real_passing_reports_ignore_non_shared_and_optional_pass_checks() -> None:
    python_report = _python_preflight_report(
        [
            {"check": "API Connectivity (primary)", "passed": True, "critical": True, "message": "ok"},
            {"check": "API Connectivity (secondary)", "passed": True, "critical": True, "message": "ok"},
            {"check": "Token Expiration (primary)", "passed": True, "critical": False, "message": "nearing expiry"},
            {"check": "Cluster CLI", "passed": True, "critical": True, "message": "oc found"},
            {"check": "jq availability", "passed": True, "critical": False, "message": "jq found"},
            {"check": "ManagedClusters in backup", "passed": True, "critical": False, "message": "ok"},
            # Python emits managed-cluster RBAC even when no spokes match; Collection omits without spoke config.
            {"check": "RBAC Permissions (managed clusters)", "passed": True, "critical": False, "message": "skipped"},
            # Python-only and differently-split checks must not enter shared parity comparison.
            {"check": "Kubeconfig load", "passed": True, "critical": True, "message": "ok"},
            {"check": "Backup status", "passed": True, "critical": True, "message": "ok"},
            {"check": "RBAC Permissions", "passed": True, "critical": True, "message": "ok"},
        ]
    )
    collection_report = _collection_preflight_report(
        [
            _collection_result("preflight-kubeconfig-secondary-connectivity"),
            _collection_result("preflight-kubeconfig-primary-connectivity"),
            # Collection token expiry uses status="warn" / severity="warning" for nearing expiry.
            _collection_result("preflight-kubeconfig-primary-token-expiry", severity="warning", status="warn"),
            _collection_result("preflight-tooling-cluster-cli", severity="warning"),
            _collection_result("preflight-tooling-jq", severity="warning"),
            _collection_result("preflight-managed-clusters-backup-completed"),
            # Collection emits after-latest-backup on pass; Python emits it only when it fails.
            _collection_result("preflight-managed-clusters-after-latest-backup"),
            # Collection-only and differently-split checks (including collection-only warnings) must not fail parity.
            _collection_result("preflight-input-operation"),
            _collection_result("preflight-gitops-warning", severity="warning", status="fail"),
            _collection_result("preflight-backup-latest"),
            _collection_result("preflight-rbac-primary"),
        ]
    )

    normalized_python = normalize_preflight(python_report)
    normalized_collection = normalize_preflight(collection_report)

    expected_shared = [
        "preflight-kubeconfig-primary-connectivity",
        "preflight-kubeconfig-primary-token-expiry",
        "preflight-kubeconfig-secondary-connectivity",
        "preflight-managed-clusters-backup-completed",
        "preflight-tooling-cluster-cli",
        "preflight-tooling-jq",
    ]
    assert normalized_python == {
        "status": "pass",
        "critical_failure_count": 0,
        "warning_failure_count": 0,
        "check_ids": expected_shared,
        "skipped_check_ids": [],
        "failed_check_ids": [],
        "failed_critical_check_ids": [],
        "failed_warning_check_ids": [],
    }
    assert normalized_collection == normalized_python

    record = compare_normalized_records(
        capability="preflight validation",
        scenario_id="runtime-parity",
        python=normalized_python,
        ansible=normalized_collection,
        required_fields=CAPABILITY_REQUIRED_FIELDS["preflight validation"],
    )
    assert record.status == "passed"
    assert record.differences == []


def test_normalize_preflight_real_reports_match_shared_critical_and_warning_failures() -> None:
    python_report = _python_preflight_report(
        [
            {"check": "API Connectivity (primary)", "passed": True, "critical": True, "message": "ok"},
            {"check": "DataProtectionApplication (secondary)", "passed": False, "critical": True, "message": "missing"},
            {
                "check": "Observability object storage secret",
                "passed": False,
                "critical": True,
                "message": "unreadable",
            },
            {"check": "jq availability", "passed": False, "critical": False, "message": "missing jq"},
        ]
    )
    collection_report = _collection_preflight_report(
        [
            _collection_result("preflight-kubeconfig-primary-connectivity", severity="critical", status="pass"),
            _collection_result("preflight-dpa-secondary", severity="critical", status="fail"),
            # Collection reports unreadable secret as status="error"; Python reports status="fail".
            _collection_result("preflight-observability-object-storage-secret", severity="critical", status="error"),
            _collection_result("preflight-tooling-jq", severity="warning", status="fail"),
            # Collection-only warning failure must not inflate shared warning_failure_count.
            _collection_result("preflight-auto-import-orphan", severity="warning", status="fail"),
        ]
    )

    normalized_python = normalize_preflight(python_report)
    normalized_collection = normalize_preflight(collection_report)

    assert normalized_python == {
        "status": "fail",
        "critical_failure_count": 2,
        "warning_failure_count": 1,
        "check_ids": [
            "preflight-dpa-secondary",
            "preflight-kubeconfig-primary-connectivity",
            "preflight-observability-object-storage-secret",
            "preflight-tooling-jq",
        ],
        "skipped_check_ids": [],
        "failed_check_ids": [
            "preflight-dpa-secondary",
            "preflight-observability-object-storage-secret",
            "preflight-tooling-jq",
        ],
        "failed_critical_check_ids": [
            "preflight-dpa-secondary",
            "preflight-observability-object-storage-secret",
        ],
        "failed_warning_check_ids": ["preflight-tooling-jq"],
    }
    assert normalized_collection == normalized_python


def test_normalize_preflight_handles_documented_cluster_cli_severity_difference() -> None:
    python_report = _python_preflight_report(
        [
            {"check": "API Connectivity (primary)", "passed": True, "critical": True, "message": "ok"},
            # Documented difference: Cluster CLI is critical in Python and warning in Collection.
            {"check": "Cluster CLI", "passed": False, "critical": True, "message": "oc/kubectl not found"},
        ],
        errors=[{"phase": "preflight", "error": "Pre-flight validation failed! Cannot proceed."}],
    )
    collection_report = _collection_preflight_report(
        [
            _collection_result("preflight-kubeconfig-primary-connectivity", severity="critical", status="pass"),
            _collection_result("preflight-tooling-cluster-cli", severity="warning", status="fail"),
        ]
    )

    assert python_report["status"] == "fail"
    assert collection_report["status"] == "pass"

    normalized_python = normalize_preflight(python_report)
    normalized_collection = normalize_preflight(collection_report)

    assert normalized_python == {
        "status": "pass",
        "critical_failure_count": 0,
        "warning_failure_count": 1,
        "check_ids": [
            "preflight-kubeconfig-primary-connectivity",
            "preflight-tooling-cluster-cli",
        ],
        "skipped_check_ids": [],
        "failed_check_ids": ["preflight-tooling-cluster-cli"],
        "failed_critical_check_ids": [],
        "failed_warning_check_ids": ["preflight-tooling-cluster-cli"],
    }
    assert normalized_collection == normalized_python


def test_normalize_preflight_matches_when_clusters_after_latest_backup_fails_on_both() -> None:
    # When clusters-after-backup fails, Python omits ManagedClusters in backup while Collection emits both.
    python_report = _python_preflight_report(
        [
            {"check": "API Connectivity (primary)", "passed": True, "critical": True, "message": "ok"},
            {"check": "Clusters imported after backup", "passed": False, "critical": True, "message": "spoke-2"},
        ]
    )
    collection_report = _collection_preflight_report(
        [
            _collection_result("preflight-kubeconfig-primary-connectivity", severity="critical", status="pass"),
            _collection_result("preflight-managed-clusters-backup-completed", severity="critical", status="pass"),
            _collection_result("preflight-managed-clusters-after-latest-backup", severity="critical", status="fail"),
        ]
    )

    normalized_python = normalize_preflight(python_report)
    normalized_collection = normalize_preflight(collection_report)

    assert normalized_python == normalized_collection
    assert normalized_python["status"] == "fail"
    assert normalized_python["critical_failure_count"] == 1
    assert normalized_python["failed_check_ids"] == ["preflight-managed-clusters-after-latest-backup"]
    assert normalized_python["failed_critical_check_ids"] == ["preflight-managed-clusters-after-latest-backup"]


def test_normalize_preflight_preserves_python_fail_header_without_failed_results() -> None:
    # Genuine Python refusal/exit-code failure with no failed check entries and state error_count > 0.
    python_report = _python_preflight_report(
        [],
        status="fail",
        errors=[{"phase": "preflight", "error": "distinct hub contexts required"}],
    )
    assert python_report["summary"]["error_count"] == 1

    normalized = normalize_preflight(python_report)

    assert normalized == {
        "status": "fail",
        "critical_failure_count": 0,
        "warning_failure_count": 0,
        "check_ids": [],
        "skipped_check_ids": [],
        "failed_check_ids": [],
        "failed_critical_check_ids": [],
        "failed_warning_check_ids": [],
    }


def test_normalize_preflight_accepts_duplicate_non_shared_results() -> None:
    # Non-shared advisories (for example per-hub orphan checks) may legitimately appear more than once.
    collection_report = _collection_preflight_report(
        [
            _collection_result("preflight-kubeconfig-primary-connectivity"),
            _collection_result("preflight-auto-import-orphan", severity="warning", status="fail", message="primary"),
            _collection_result("preflight-auto-import-orphan", severity="warning", status="fail", message="secondary"),
        ]
    )

    normalized = normalize_preflight(collection_report)

    assert normalized["status"] == "pass"
    assert normalized["check_ids"] == ["preflight-kubeconfig-primary-connectivity"]
    assert normalized["warning_failure_count"] == 0
    assert normalized["failed_check_ids"] == []


def test_normalize_preflight_accepts_real_preflight_validator_report(monkeypatch, tmp_path: Path) -> None:
    kubeconfig = tmp_path / "kubeconfig"
    kubeconfig.write_text("{}\n", encoding="utf-8")
    monkeypatch.setenv("KUBECONFIG", str(kubeconfig))

    def _hub(name: str) -> Mock:
        client = Mock(context=name)
        client.namespace_exists.return_value = True
        client.list_custom_resources.return_value = []
        client.list_custom_resources_strict.return_value = StrictReadOutcome.from_items(
            [{"metadata": {"name": "multiclusterhub"}, "status": {"currentVersion": "2.14.2"}}]
        )
        client.list_managed_clusters_strict.return_value = StrictReadOutcome.from_items(
            [{"metadata": {"name": "spoke"}, "status": {"conditions": []}}]
        )
        return client

    validator = PreflightValidator(_hub("primary"), _hub("secondary"), method="passive", skip_gitops_check=True)
    with patch("modules.preflight_coordinator.validate_rbac_permissions"):
        passed, _ = validator.validate_all()

    report = _python_preflight_report(validator.reporter.results, status="pass" if passed else "fail")
    normalized = normalize_preflight(report)

    assert set(normalized["check_ids"]).issubset(shared_result_ids())
    assert "preflight-kubeconfig-load" not in normalized["check_ids"]
    assert "preflight-backup-status" not in normalized["check_ids"]
    assert "preflight-acm-controller-contract-primary" in normalized["check_ids"]
    assert "preflight-acm-controller-contract-secondary" in normalized["check_ids"]


@pytest.mark.parametrize(
    ("label", "python_results", "collection_results", "expected_diff_fields"),
    [
        (
            "shared-critical-disagreement",
            [
                {"check": "API Connectivity (primary)", "passed": True, "critical": True, "message": "ok"},
                {
                    "check": "DataProtectionApplication (secondary)",
                    "passed": False,
                    "critical": True,
                    "message": "fail",
                },
            ],
            [
                _collection_result("preflight-kubeconfig-primary-connectivity"),
                _collection_result("preflight-dpa-secondary", severity="critical", status="pass"),
            ],
            {"status", "critical_failure_count", "failed_check_ids", "failed_critical_check_ids"},
        ),
        (
            "shared-warning-disagreement",
            [
                {"check": "API Connectivity (primary)", "passed": True, "critical": True, "message": "ok"},
                {"check": "jq availability", "passed": True, "critical": False, "message": "ok"},
            ],
            [
                _collection_result("preflight-kubeconfig-primary-connectivity"),
                _collection_result("preflight-tooling-jq", severity="warning", status="fail"),
            ],
            {"warning_failure_count", "failed_check_ids", "failed_warning_check_ids"},
        ),
        (
            "cluster-cli-pass-vs-fail-still-detected",
            [
                {"check": "API Connectivity (primary)", "passed": True, "critical": True, "message": "ok"},
                {"check": "Cluster CLI", "passed": False, "critical": True, "message": "missing"},
            ],
            [
                _collection_result("preflight-kubeconfig-primary-connectivity"),
                _collection_result("preflight-tooling-cluster-cli", severity="warning", status="pass"),
            ],
            {"warning_failure_count", "failed_check_ids", "failed_warning_check_ids"},
        ),
        (
            "undocumented-severity-mismatch-detected",
            [
                {"check": "API Connectivity (primary)", "passed": True, "critical": True, "message": "ok"},
                {
                    "check": "DataProtectionApplication (secondary)",
                    "passed": False,
                    "critical": True,
                    "message": "fail",
                },
            ],
            [
                _collection_result("preflight-kubeconfig-primary-connectivity"),
                _collection_result("preflight-dpa-secondary", severity="warning", status="fail"),
            ],
            {
                "status",
                "critical_failure_count",
                "warning_failure_count",
                "failed_critical_check_ids",
                "failed_warning_check_ids",
            },
        ),
        (
            "swapped-critical-and-warning-severities-across-two-shared-failures",
            [
                {"check": "API Connectivity (primary)", "passed": True, "critical": True, "message": "ok"},
                {
                    "check": "DataProtectionApplication (secondary)",
                    "passed": False,
                    "critical": True,
                    "message": "fail",
                },
                {"check": "jq availability", "passed": False, "critical": False, "message": "missing"},
            ],
            [
                _collection_result("preflight-kubeconfig-primary-connectivity"),
                _collection_result("preflight-dpa-secondary", severity="warning", status="fail"),
                _collection_result("preflight-tooling-jq", severity="critical", status="fail"),
            ],
            {"failed_critical_check_ids", "failed_warning_check_ids"},
        ),
        (
            "missing-shared-check-detected",
            [
                {"check": "API Connectivity (primary)", "passed": True, "critical": True, "message": "ok"},
                {"check": "DataProtectionApplication (secondary)", "passed": True, "critical": True, "message": "ok"},
            ],
            [
                _collection_result("preflight-kubeconfig-primary-connectivity"),
            ],
            {"check_ids"},
        ),
        (
            "missing-backup-completed-on-collection-passing-run-detected",
            [
                {"check": "ManagedCluster inventory", "passed": True, "critical": True, "message": "ok"},
                {"check": "ManagedClusters in backup", "passed": True, "critical": False, "message": "ok"},
            ],
            [
                _collection_result("preflight-managed-cluster-inventory"),
                _collection_result("preflight-managed-clusters-after-latest-backup"),
            ],
            {"check_ids"},
        ),
        (
            "missing-backup-completed-on-python-passing-run-detected",
            [
                {"check": "ManagedCluster inventory", "passed": True, "critical": True, "message": "ok"},
            ],
            [
                _collection_result("preflight-managed-cluster-inventory"),
                _collection_result("preflight-managed-clusters-backup-completed"),
                _collection_result("preflight-managed-clusters-after-latest-backup"),
            ],
            {"check_ids"},
        ),
        (
            "skipped-shared-check-disagrees-with-pass",
            [
                {"check": "ManagedCluster inventory", "passed": True, "critical": True, "message": "ok"},
            ],
            [
                _collection_result("preflight-managed-cluster-inventory", severity="critical", status="skip"),
            ],
            {"check_ids", "skipped_check_ids"},
        ),
        (
            "optional-pass-check-failure-disagreement-detected",
            [
                {"check": "API Connectivity (primary)", "passed": True, "critical": True, "message": "ok"},
                {"check": "Clusters imported after backup", "passed": False, "critical": True, "message": "spoke-2"},
            ],
            [
                _collection_result("preflight-kubeconfig-primary-connectivity"),
                _collection_result(
                    "preflight-managed-clusters-after-latest-backup", severity="critical", status="pass"
                ),
            ],
            {"status", "critical_failure_count", "check_ids", "failed_check_ids", "failed_critical_check_ids"},
        ),
        (
            "non-shared-critical-outcome-disagreement-detected",
            [
                {"check": "API Connectivity (primary)", "passed": True, "critical": True, "message": "ok"},
                {"check": "Backup status", "passed": False, "critical": True, "message": "no backup"},
            ],
            [
                _collection_result("preflight-kubeconfig-primary-connectivity"),
                _collection_result("preflight-backup-latest", severity="critical", status="pass"),
            ],
            {"status"},
        ),
    ],
)
def test_preflight_parity_detects_real_disagreements(
    label: str,
    python_results: list[dict],
    collection_results: list[dict],
    expected_diff_fields: set[str],
) -> None:
    record = compare_normalized_records(
        capability="preflight validation",
        scenario_id="runtime-parity",
        python=normalize_preflight(_python_preflight_report(python_results)),
        ansible=normalize_preflight(_collection_preflight_report(collection_results)),
        required_fields=CAPABILITY_REQUIRED_FIELDS["preflight validation"],
    )

    assert record.status == "failed", label
    assert {item["field"] for item in record.differences} == expected_diff_fields


@pytest.mark.parametrize(
    ("payload", "match"),
    [
        ("not-a-dict", "must be a mapping"),
        ({"results": []}, "missing a valid 'status'"),
        ({"status": "passed", "results": []}, "missing a valid 'status'"),
        (
            # Legacy hand-written dict shape without results must fail explicitly instead of producing zeroes.
            {
                "status": "pass",
                "critical_failure_count": 0,
                "warning_failure_count": 0,
                "check_ids": [],
                "failed_check_ids": [],
            },
            "missing a valid 'results' list",
        ),
        ({"status": "pass", "results": None}, "missing a valid 'results' list"),
        ({"status": "pass", "results": {}}, "missing a valid 'results' list"),
        ({"status": "pass", "summary": "bad", "results": []}, "'summary' must be a mapping"),
        ({"status": "pass", "summary": {"passed": "yes"}, "results": []}, "summary.passed must be a bool"),
        ({"status": "pass", "summary": {"passed": False}, "results": []}, "conflicts with summary.passed"),
        (
            {"status": "pass", "summary": {"passed": True, "critical_failures": True}, "results": []},
            "summary.critical_failures must be a non-negative int",
        ),
        (
            {"status": "pass", "summary": {"passed": True, "critical_failures": -1}, "results": []},
            "summary.critical_failures must be a non-negative int",
        ),
        (
            {"status": "pass", "summary": {"passed": True, "critical_failures": 1}, "results": []},
            "conflicts with summary.critical_failures=1",
        ),
        (
            # Passing header contradicting a shared critical failure must fail validation.
            {
                "status": "pass",
                "summary": {"passed": True},
                "results": [_collection_result("preflight-dpa-secondary", severity="critical", status="fail")],
            },
            "conflicts with critical failed results",
        ),
        (
            # Passing header contradicting a non-shared rescue error (preflight-runtime-error) must fail validation.
            {
                "status": "pass",
                "summary": {"passed": True, "critical_failures": 0},
                "results": [
                    _collection_result("preflight-managed-cluster-inventory"),
                    _collection_result("preflight-runtime-error", severity="critical", status="error"),
                ],
            },
            "conflicts with critical failed results",
        ),
        (
            # Duplicate shared failures (fail + fail) must fail validation instead of collapsing in a set.
            {
                "status": "pass",
                "results": [
                    _collection_result("preflight-tooling-jq", severity="warning", status="fail"),
                    _collection_result("preflight-tooling-jq", severity="warning", status="fail"),
                ],
            },
            "duplicate shared result id",
        ),
        (
            # Contradictory duplicate shared results (pass + fail) must fail validation.
            {
                "status": "pass",
                "results": [
                    _collection_result("preflight-tooling-jq", severity="warning", status="pass"),
                    _collection_result("preflight-tooling-jq", severity="warning", status="fail"),
                ],
            },
            "duplicate shared result id",
        ),
        ({"status": "pass", "results": ["not-a-dict"]}, r"results\[0\] must be a mapping"),
        (
            {"status": "pass", "results": [{"id": "", "status": "pass", "severity": "critical"}]},
            "missing a non-empty string 'id'",
        ),
        (
            {
                "status": "pass",
                "results": [{"id": "preflight-tooling-jq", "status": "skipped", "severity": "warning"}],
            },
            "invalid status",
        ),
        (
            {
                "status": "pass",
                "results": [{"id": "preflight-tooling-jq", "status": "unknown", "severity": "warning"}],
            },
            "invalid status",
        ),
        (
            {
                "status": "pass",
                "results": [{"id": "preflight-tooling-jq", "status": "pass", "severity": "fatal"}],
            },
            "invalid severity",
        ),
    ],
)
def test_normalize_preflight_rejects_malformed_reports(payload, match: str) -> None:
    with pytest.raises(ValueError, match=match):
        normalize_preflight(payload)


def test_normalize_preflight_rejects_mutated_collection_rescue_report_header() -> None:
    # Real Collection rescue report with non-shared preflight-runtime-error (critical/error)
    # whose header was tampered to pass while critical_failures=1 remains in summary and results.
    report = _collection_preflight_report(
        [
            _collection_result("preflight-managed-cluster-inventory"),
            _collection_result("preflight-runtime-error", severity="critical", status="error"),
        ]
    )
    assert report["status"] == "fail"
    assert report["summary"]["critical_failures"] == 1

    tampered = {**report, "status": "pass", "summary": {**report["summary"], "passed": True}}
    with pytest.raises(ValueError, match="conflicts with summary.critical_failures=1"):
        normalize_preflight(tampered)


def test_normalize_argocd_management_tracks_retry_preservation() -> None:
    normalized = normalize_argocd_management(
        {
            "run_id": "run-123",
            "paused_application_names": ["secondary:argocd/app-b", "secondary:argocd/app-a"],
            "run_id_preserved_for_retry": "preserved",
        }
    )

    assert normalized == {
        "run_id_present": True,
        "paused_application_names": ["secondary:argocd/app-a", "secondary:argocd/app-b"],
        "paused_application_count": 2,
        "run_id_preserved_for_retry": "preserved",
    }


def test_normalize_release_artifact_guardrails_ignore_implementation_metadata(tmp_path: Path) -> None:
    operation = normalize_operation_artifact(
        {
            "schema_version": 1,
            "source": "python-cli",
            "status": "pass",
            "generated_at": "2026-05-12T00:00:00Z",
            "phases": {"activation": {"status": "pass"}, "finalization": {"status": "pass"}},
        },
        "switchover-report.json",
    )
    decommission = normalize_decommission_artifact({"status": "passed"}, "decommission-report.json")
    rbac = normalize_rbac_bootstrap_artifact(
        {
            "status": "pass",
            "assets_applied": [
                "deploy/rbac/clusterrole.yaml",
                "deploy/rbac/decommission-clusterrole.yaml",
            ],
        },
        "rbac-bootstrap-report.json",
    )
    checkpoint = normalize_checkpoint_artifact(
        {
            "config": {"resume_summary": {"resume_start_phase": "activation"}},
            "errors": [{"phase": "activation", "error": "boom"}],
            "hub_identities": {"primary": {"context": "hub-a", "cluster_uid": "uid-a"}},
        },
        scenario_id="python-passive-switchover",
    )
    report = normalize_report_artifact({"schema_version": "1.0", "source": "tomazb.acm_switchover"}, str(tmp_path))

    assert operation == {
        "schema_version": "1",
        "status": "pass",
        "phase_ids": ["activation", "finalization"],
        "report_filename": "switchover-report.json",
    }
    assert decommission == {"status": "passed", "report_filename": "decommission-report.json"}
    assert rbac == {
        "bootstrap_status": "pass",
        "manifest_assets": [
            "deploy/rbac/clusterrole.yaml",
            "deploy/rbac/decommission-clusterrole.yaml",
        ],
        "include_decommission": True,
        "report_filename": "rbac-bootstrap-report.json",
    }
    assert checkpoint == {
        "resume_start_phase": "activation",
        "skipped_phases": ["preflight", "primary_prep"],
        "checkpoint_error_count": 1,
        "identity_bound": True,
    }
    assert report == {"schema_version": "1.0", "source_present": True, "safe_path_validated": True}


def test_normalize_checkpoint_artifact_ignores_non_mapping_resume_summary() -> None:
    checkpoint = normalize_checkpoint_artifact(
        {
            "config": {"resume_summary": "activation"},
            "operational_data": {"resume_summary": ["activation"]},
            "errors": [{"phase": "activation", "error": "boom"}],
        },
        scenario_id="checkpoint-resume",
    )

    assert checkpoint == {
        "resume_start_phase": None,
        "skipped_phases": [],
        "checkpoint_error_count": 1,
        "identity_bound": False,
    }


def test_normalized_runtime_sources_populates_release_artifact_guardrails(tmp_path: Path) -> None:
    python_dir = tmp_path / "python"
    ansible_dir = tmp_path / "ansible"
    rbac_dir = tmp_path / "rbac"
    python_dir.mkdir()
    ansible_dir.mkdir()
    rbac_dir.mkdir()
    (python_dir / "switchover-report.json").write_text(
        json.dumps(
            {
                "schema_version": "1.0",
                "source": "acm_switchover.py",
                "status": "pass",
                "phases": {"activation": {"status": "pass"}},
            }
        ),
        encoding="utf-8",
    )
    (ansible_dir / "switchover-report.json").write_text(
        json.dumps(
            {
                "schema_version": "1.0",
                "source": "tomazb.acm_switchover",
                "phases": {"activation": {"status": "pass"}},
            }
        ),
        encoding="utf-8",
    )
    (python_dir / "state.json").write_text(json.dumps({"completed_steps": ["activation"]}), encoding="utf-8")
    (ansible_dir / "checkpoint.json").write_text(json.dumps({"completed_phases": ["activation"]}), encoding="utf-8")
    (rbac_dir / "rbac-bootstrap-report.json").write_text(
        json.dumps(
            {
                "status": "pass",
                "assets_applied": [
                    "deploy/rbac/clusterrole.yaml",
                    "deploy/rbac/decommission-clusterrole.yaml",
                ],
            }
        ),
        encoding="utf-8",
    )

    sources = _normalized_runtime_sources(
        [
            {
                "stream": "python",
                "scenario_id": "python-passive-switchover",
                "stdout_path": str(python_dir / "stdout.txt"),
                "reports": [
                    {
                        "type": "switchover",
                        "path": str(python_dir / "switchover-report.json"),
                    }
                ],
            },
            {
                "stream": "ansible",
                "scenario_id": "ansible-passive-switchover",
                "stdout_path": str(ansible_dir / "stdout.txt"),
                "reports": [
                    {
                        "type": "switchover",
                        "path": str(ansible_dir / "switchover-report.json"),
                    }
                ],
            },
            {
                "stream": "ansible",
                "scenario_id": "rbac-bootstrap",
                "stdout_path": str(rbac_dir / "stdout.txt"),
                "reports": [
                    {
                        "type": "rbac-bootstrap",
                        "path": str(rbac_dir / "rbac-bootstrap-report.json"),
                    }
                ],
            },
        ]
    )

    assert sources["switchover artifacts"]["python"] == sources["switchover artifacts"]["ansible"]
    assert sources["checkpoints"]["python"] == sources["checkpoints"]["ansible"]
    assert sources["report artifacts"]["python"] == sources["report artifacts"]["ansible"]
    assert sources["RBAC/bootstrap artifacts"]["ansible"] == {
        "bootstrap_status": "pass",
        "manifest_assets": [
            "deploy/rbac/clusterrole.yaml",
            "deploy/rbac/decommission-clusterrole.yaml",
        ],
        "include_decommission": True,
        "report_filename": "rbac-bootstrap-report.json",
    }


def test_write_runtime_parity_artifact_sets_failed_status(tmp_path: Path) -> None:
    artifacts = ReleaseArtifacts.create(root=tmp_path, run_id="run-1")
    failed = ComparisonRecord(
        "activation",
        "python-passive-switchover",
        ("python", "ansible"),
        "failed",
        ("status",),
        [{"field": "status"}],
        (),
    )

    write_runtime_parity_artifact(artifacts=artifacts, comparisons=[failed])

    payload = json.loads((artifacts.run_dir / "runtime-parity.json").read_text(encoding="utf-8"))
    assert payload["status"] == "failed"
    assert payload["comparisons"][0]["capability"] == "activation"


def test_execute_runtime_parity_compares_matching_sources(tmp_path: Path) -> None:
    comparisons = execute_runtime_parity(
        normalized_sources={
            "preflight validation": {
                "python": {
                    "status": "pass",
                    "critical_failure_count": 0,
                    "warning_failure_count": 0,
                    "check_ids": ["a"],
                    "skipped_check_ids": [],
                    "failed_check_ids": [],
                    "failed_critical_check_ids": [],
                    "failed_warning_check_ids": [],
                },
                "ansible": {
                    "status": "pass",
                    "critical_failure_count": 0,
                    "warning_failure_count": 0,
                    "check_ids": ["a"],
                    "skipped_check_ids": [],
                    "failed_check_ids": [],
                    "failed_critical_check_ids": [],
                    "failed_warning_check_ids": [],
                },
            }
        }
    )

    assert comparisons[0].status == "passed"


def test_runtime_parity_writes_not_applicable_without_supported_reports(tmp_path: Path) -> None:
    artifacts = ReleaseArtifacts.create(root=tmp_path, run_id="run-1")

    write_runtime_parity_artifact(
        artifacts=artifacts,
        comparisons=[runtime_parity_not_applicable("preflight validation", "runtime-parity", "missing source reports")],
    )

    payload = json.loads((artifacts.run_dir / "runtime-parity.json").read_text(encoding="utf-8"))
    assert payload["status"] == "not_applicable"
    assert payload["comparisons"][0]["status"] == "not_applicable"
