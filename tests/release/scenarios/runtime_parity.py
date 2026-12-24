"""Runtime parity normalization and comparison helpers for release scenarios."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from lib.constants import RESUME_START_PHASE_KEY, STATE_KEY_RESUME_SUMMARY
from tests.preflight_result_ids import shared_result_ids

_PREFLIGHT_REPORT_STATUSES = frozenset({"pass", "fail"})
_PREFLIGHT_RESULT_STATUSES = frozenset({"pass", "fail", "error", "warn", "skip"})
_PREFLIGHT_FAILED_STATUSES = frozenset({"fail", "error"})
_PREFLIGHT_SEVERITIES = frozenset({"critical", "warning", "info"})
_SHARED_PREFLIGHT_IDS = frozenset(shared_result_ids())

# Shared checks whose documented severity intentionally differs between form factors
# (see ansible_collections/tomazb/acm_switchover/docs/artifact-schema.md, "Preflight result IDs"):
# preflight-tooling-cluster-cli is critical in Python and warning in the collection.
_SHARED_PREFLIGHT_SEVERITY_OVERRIDES: dict[str, str] = {
    "preflight-tooling-cluster-cli": "warning",
}

# Shared checks that one form factor omits when passing or unconfigured
# (see docs/artifact-schema.md and validate_rbac.yml):
# - preflight-managed-clusters-after-latest-backup: Python emits only when it fails.
# - preflight-rbac-managed-clusters / preflight-rbac-import-secret-read: Collection emits only
#   when acm_switchover_managed_clusters kubeconfigs are configured.
# Failures of these checks remain in check_ids, failed_check_ids, and failure counts.
_SHARED_PREFLIGHT_OPTIONAL_PASS_IDS = frozenset(
    {
        "preflight-managed-clusters-after-latest-backup",
        "preflight-rbac-managed-clusters",
        "preflight-rbac-import-secret-read",
    }
)

# Python omits ManagedClusters in backup only when Clusters imported after backup fails
# (modules/preflight/backup_validators.py), whereas Collection emits both independently.
_BACKUP_COMPLETED_ID = "preflight-managed-clusters-backup-completed"
_CLUSTERS_AFTER_BACKUP_ID = "preflight-managed-clusters-after-latest-backup"

CAPABILITY_REQUIRED_FIELDS = {
    "preflight validation": (
        "status",
        "critical_failure_count",
        "warning_failure_count",
        "check_ids",
        "skipped_check_ids",
        "failed_check_ids",
        "failed_critical_check_ids",
        "failed_warning_check_ids",
    ),
    "Argo CD management": (
        "run_id_present",
        "paused_application_names",
        "paused_application_count",
        "run_id_preserved_for_retry",
    ),
    "switchover artifacts": (
        "schema_version",
        "status",
        "phase_ids",
        "report_filename",
    ),
    "restore-only artifacts": (
        "schema_version",
        "status",
        "phase_ids",
        "report_filename",
    ),
    "decommission artifacts": (
        "status",
        "report_filename",
    ),
    "RBAC/bootstrap artifacts": (
        "bootstrap_status",
        "manifest_assets",
        "include_decommission",
        "report_filename",
    ),
    "checkpoints": (
        "resume_start_phase",
        "skipped_phases",
        "checkpoint_error_count",
        "identity_bound",
    ),
    "report artifacts": (
        "schema_version",
        "source_present",
        "safe_path_validated",
    ),
}

PHASE_ORDER_BY_SCENARIO = {
    "python-passive-switchover": ("preflight", "primary_prep", "activation", "post_activation", "finalization"),
    "ansible-passive-switchover": ("preflight", "primary_prep", "activation", "post_activation", "finalization"),
    "argocd-managed-switchover": ("preflight", "primary_prep", "activation", "post_activation", "finalization"),
    "python-restore-only": ("preflight", "activation", "post_activation", "finalization"),
    "ansible-restore-only": ("preflight", "activation", "post_activation", "finalization"),
    "checkpoint-resume": ("preflight", "primary_prep", "activation", "post_activation", "finalization"),
}


@dataclass(frozen=True)
class ComparisonRecord:
    capability: str
    scenario_id: str
    streams: tuple[str, ...]
    status: str
    required_fields: tuple[str, ...]
    differences: list[dict[str, Any]]
    evidence_paths: tuple[str, ...]

    def to_dict(self) -> dict:
        payload = asdict(self)
        payload["streams"] = list(self.streams)
        payload["required_fields"] = list(self.required_fields)
        payload["evidence_paths"] = list(self.evidence_paths)
        return payload


def compare_normalized_records(
    *,
    capability: str,
    scenario_id: str,
    python: dict[str, Any],
    ansible: dict[str, Any],
    required_fields: tuple[str, ...],
    evidence_paths: tuple[str, ...] = (),
) -> ComparisonRecord:
    differences: list[dict[str, Any]] = []
    for field in required_fields:
        if field not in python or field not in ansible:
            differences.append(
                {
                    "field": field,
                    "python": python.get(field, "<missing>"),
                    "ansible": ansible.get(field, "<missing>"),
                }
            )
            continue
        if python[field] != ansible[field]:
            differences.append({"field": field, "python": python[field], "ansible": ansible[field]})
    return ComparisonRecord(
        capability=capability,
        scenario_id=scenario_id,
        streams=("python", "ansible"),
        status="passed" if not differences else "failed",
        required_fields=required_fields,
        differences=differences,
        evidence_paths=evidence_paths,
    )


def runtime_parity_not_applicable(capability: str, scenario_id: str, reason: str) -> ComparisonRecord:
    return ComparisonRecord(
        capability=capability,
        scenario_id=scenario_id,
        streams=("python", "ansible"),
        status="not_applicable",
        required_fields=CAPABILITY_REQUIRED_FIELDS.get(capability, ()),
        differences=[{"reason": reason}],
        evidence_paths=(),
    )


def _sorted_list(value: Any) -> list:
    return sorted(value or [])


def _validate_preflight_summary(summary: Any, raw_status: str) -> None:
    if summary is None:
        return
    if not isinstance(summary, dict):
        raise ValueError("Preflight report 'summary' must be a mapping when present")

    summary_passed = summary.get("passed")
    if summary_passed is not None:
        if not isinstance(summary_passed, bool):
            raise ValueError(f"Preflight report summary.passed must be a bool: {summary_passed!r}")
        if (raw_status == "pass") != summary_passed:
            raise ValueError(f"Preflight report status {raw_status!r} conflicts with summary.passed={summary_passed!r}")

    critical_failures = summary.get("critical_failures")
    if critical_failures is not None:
        if isinstance(critical_failures, bool) or not isinstance(critical_failures, int) or critical_failures < 0:
            raise ValueError(
                f"Preflight report summary.critical_failures must be a non-negative int: {critical_failures!r}"
            )
        if raw_status == "pass" and critical_failures > 0:
            raise ValueError(
                f"Preflight report status 'pass' conflicts with summary.critical_failures={critical_failures}"
            )


def _validate_preflight_header(source: Any) -> tuple[str, list[Any]]:
    if not isinstance(source, dict):
        raise ValueError("Preflight report must be a mapping")

    raw_status = source.get("status")
    if not isinstance(raw_status, str) or raw_status not in _PREFLIGHT_REPORT_STATUSES:
        raise ValueError(f"Preflight report is missing a valid 'status' ('pass' or 'fail'): {raw_status!r}")

    _validate_preflight_summary(source.get("summary"), raw_status)

    raw_results = source.get("results")
    if not isinstance(raw_results, list):
        raise ValueError("Preflight report is missing a valid 'results' list")

    return raw_status, raw_results


def _validate_preflight_entry(entry: Any, index: int) -> tuple[str, str, str]:
    if not isinstance(entry, dict):
        raise ValueError(f"Preflight report results[{index}] must be a mapping")

    check_id = entry.get("id")
    if not isinstance(check_id, str) or not check_id.strip():
        raise ValueError(f"Preflight report results[{index}] is missing a non-empty string 'id'")

    status = entry.get("status")
    if not isinstance(status, str) or status not in _PREFLIGHT_RESULT_STATUSES:
        raise ValueError(f"Preflight report results[{index}] ({check_id}) has invalid status: {status!r}")

    severity = entry.get("severity")
    if not isinstance(severity, str) or severity not in _PREFLIGHT_SEVERITIES:
        raise ValueError(f"Preflight report results[{index}] ({check_id}) has invalid severity: {severity!r}")

    return check_id, status, severity


def _effective_preflight_status(raw_status: str, raw_critical_failed_ids: set[str]) -> str:
    if raw_status == "pass" and raw_critical_failed_ids:
        raise ValueError(
            "Preflight report status 'pass' conflicts with critical failed results: "
            f"{sorted(raw_critical_failed_ids)}"
        )
    if (
        raw_status == "fail"
        and raw_critical_failed_ids
        and all(
            _SHARED_PREFLIGHT_SEVERITY_OVERRIDES.get(check_id, "critical") != "critical"
            for check_id in raw_critical_failed_ids
        )
    ):
        return "pass"
    return raw_status


def normalize_preflight(source: dict[str, Any]) -> dict[str, Any]:
    raw_status, raw_results = _validate_preflight_header(source)

    seen_shared_ids: set[str] = set()
    check_ids: set[str] = set()
    skipped_check_ids: set[str] = set()
    failed_check_ids: set[str] = set()
    failed_critical_ids: set[str] = set()
    failed_warning_ids: set[str] = set()
    raw_critical_failed_ids: set[str] = set()

    for index, entry in enumerate(raw_results):
        check_id, result_status, raw_severity = _validate_preflight_entry(entry, index)
        is_failed = result_status in _PREFLIGHT_FAILED_STATUSES
        if is_failed and raw_severity == "critical":
            raw_critical_failed_ids.add(check_id)

        if check_id not in _SHARED_PREFLIGHT_IDS:
            continue
        if check_id in seen_shared_ids:
            raise ValueError(f"Preflight report contains duplicate shared result id: {check_id!r}")
        seen_shared_ids.add(check_id)

        if result_status == "skip":
            skipped_check_ids.add(check_id)
            continue

        if is_failed or check_id not in _SHARED_PREFLIGHT_OPTIONAL_PASS_IDS:
            check_ids.add(check_id)
        if not is_failed:
            continue

        failed_check_ids.add(check_id)
        effective_severity = _SHARED_PREFLIGHT_SEVERITY_OVERRIDES.get(check_id, raw_severity)
        if effective_severity == "critical":
            failed_critical_ids.add(check_id)
        elif effective_severity == "warning":
            failed_warning_ids.add(check_id)

    if _CLUSTERS_AFTER_BACKUP_ID in failed_check_ids and _BACKUP_COMPLETED_ID not in failed_check_ids:
        check_ids.discard(_BACKUP_COMPLETED_ID)

    normalized_status = _effective_preflight_status(raw_status, raw_critical_failed_ids)

    return {
        "status": normalized_status,
        "critical_failure_count": len(failed_critical_ids),
        "warning_failure_count": len(failed_warning_ids),
        "check_ids": sorted(check_ids),
        "skipped_check_ids": sorted(skipped_check_ids),
        "failed_check_ids": sorted(failed_check_ids),
        "failed_critical_check_ids": sorted(failed_critical_ids),
        "failed_warning_check_ids": sorted(failed_warning_ids),
    }


def normalize_argocd_management(source: dict[str, Any]) -> dict[str, Any]:
    paused_application_names = _sorted_list(source.get("paused_application_names"))
    return {
        "run_id_present": bool(source.get("run_id")),
        "paused_application_names": paused_application_names,
        "paused_application_count": len(paused_application_names),
        "run_id_preserved_for_retry": str(source.get("run_id_preserved_for_retry", "not_applicable")),
    }


def _phase_status(source: dict[str, Any]) -> str:
    if source.get("status"):
        return str(source["status"])
    phases = source.get("phases")
    if not isinstance(phases, dict):
        return "unknown"
    statuses = [phase.get("status") for phase in phases.values() if isinstance(phase, dict)]
    if not statuses:
        return "unknown"
    if any(status == "fail" for status in statuses):
        return "fail"
    if all(status == "pass" for status in statuses):
        return "pass"
    return "partial"


def normalize_operation_artifact(source: dict[str, Any], report_filename: str) -> dict[str, Any]:
    phases = source.get("phases") if isinstance(source.get("phases"), dict) else {}
    return {
        "schema_version": str(source.get("schema_version", "")),
        "status": _phase_status(source),
        "phase_ids": sorted(phases),
        "report_filename": report_filename,
    }


def normalize_decommission_artifact(source: dict[str, Any], report_filename: str) -> dict[str, Any]:
    return {
        "status": str(source.get("status", "unknown")),
        "report_filename": report_filename,
    }


def normalize_rbac_bootstrap_artifact(source: dict[str, Any], report_filename: str) -> dict[str, Any]:
    assets = _sorted_list(str(asset) for asset in source.get("assets_applied", []) if asset)
    return {
        "bootstrap_status": str(source.get("status", "unknown")),
        "manifest_assets": assets,
        "include_decommission": any("decommission" in str(asset) for asset in assets),
        "report_filename": report_filename,
    }


def _skipped_phases_for_resume(*, scenario_id: str | None, resume_start_phase: str | None) -> list[str]:
    if not scenario_id or not resume_start_phase:
        return []
    phase_order = PHASE_ORDER_BY_SCENARIO.get(scenario_id, ())
    if resume_start_phase not in phase_order:
        return []
    return list(phase_order[: phase_order.index(resume_start_phase)])


def normalize_checkpoint_artifact(source: dict[str, Any], *, scenario_id: str | None = None) -> dict[str, Any]:
    config = source.get("config") if isinstance(source.get("config"), dict) else {}
    operational_data = source.get("operational_data") if isinstance(source.get("operational_data"), dict) else {}
    resume_summary = config.get(STATE_KEY_RESUME_SUMMARY)
    if not isinstance(resume_summary, dict):
        resume_summary = operational_data.get(STATE_KEY_RESUME_SUMMARY)
    if not isinstance(resume_summary, dict):
        resume_summary = {}
    errors = source.get("errors") if isinstance(source.get("errors"), list) else []
    resume_start_phase = resume_summary.get(RESUME_START_PHASE_KEY)
    return {
        "resume_start_phase": resume_start_phase,
        "skipped_phases": _skipped_phases_for_resume(
            scenario_id=scenario_id,
            resume_start_phase=resume_start_phase,
        ),
        "checkpoint_error_count": len(errors),
        "identity_bound": bool(source.get("hub_identities") or source.get("operation_identity")),
    }


def normalize_report_artifact(source: dict[str, Any], report_path: str) -> dict[str, Any]:
    path = Path(report_path)
    return {
        "schema_version": str(source.get("schema_version", "")),
        "source_present": bool(source.get("source")),
        "safe_path_validated": ".." not in path.parts and bool(path.name),
    }


def write_runtime_parity_artifact(*, artifacts, comparisons: list[ComparisonRecord]) -> dict:
    if not comparisons:
        status = "not_applicable"
    elif all(item.status == "not_applicable" for item in comparisons):
        status = "not_applicable"
    elif all(item.status in {"passed", "not_applicable"} for item in comparisons):
        status = "passed"
    else:
        status = "failed"
    payload = {
        "schema_version": 1,
        "comparisons": [item.to_dict() for item in comparisons],
        "status": status,
    }
    artifacts.write_json(
        "runtime-parity.json",
        payload,
    )
    return payload
