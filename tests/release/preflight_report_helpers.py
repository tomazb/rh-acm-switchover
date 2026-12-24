"""Shared helpers for building real Python and Collection preflight reports in release tests."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from lib.report_artifacts import build_operation_report

_REPO_ROOT = Path(__file__).resolve().parents[2]


@lru_cache(maxsize=1)
def _collection_build_preflight_report():
    """Load acm_preflight_report.build_preflight_report without importing ansible."""
    path = _REPO_ROOT / "ansible_collections/tomazb/acm_switchover/plugins/modules/acm_preflight_report.py"
    source = path.read_text(encoding="utf-8")
    ansible_import = "from ansible.module_utils.basic import AnsibleModule\n"
    assert source.count(ansible_import) == 1
    namespace: dict[str, Any] = {"__name__": "acm_preflight_report"}
    exec(compile(source.replace(ansible_import, "\n"), "acm_preflight_report", "exec"), namespace)
    return namespace["build_preflight_report"]


def build_real_python_preflight_report(
    results: list[dict[str, Any]],
    *,
    status: str | None = None,
    errors: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Build a real Python preflight report via lib.report_artifacts.build_operation_report."""
    if status is None:
        has_critical_failure = any(not item.get("passed", False) and item.get("critical", True) for item in results)
        status = "fail" if has_critical_failure else "pass"
    args = SimpleNamespace(
        primary_context="hub-a",
        secondary_context="hub-b",
        method="passive",
        old_hub_action="secondary",
        restore_only=False,
        decommission=False,
    )
    state_snapshot = {
        "current_phase": "preflight",
        "completed_steps": [],
        "errors": errors if errors is not None else [],
        "config": {"preflight_results": results},
    }
    return build_operation_report("preflight", status, "python-cli", args, state_snapshot)


def build_real_collection_preflight_report(results: list[dict[str, Any]]) -> dict[str, Any]:
    """Build a real Collection preflight report via acm_preflight_report.build_preflight_report."""
    return _collection_build_preflight_report()(
        phase="preflight",
        results=results,
        hubs={"primary": {"context": "hub-a"}, "secondary": {"context": "hub-b"}},
    )


def collection_preflight_result(
    check_id: str,
    *,
    severity: str = "critical",
    status: str = "pass",
    message: str = "ok",
) -> dict[str, Any]:
    """Build one Collection preflight result entry matching the role task schema."""
    return {
        "id": check_id,
        "severity": severity,
        "status": status,
        "message": message,
        "details": {},
        "recommended_action": None,
    }
