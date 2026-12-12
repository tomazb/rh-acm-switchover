"""Contract tests for preflight backup selection fallbacks."""

from pathlib import Path

import yaml

BACKUP_TASK_DIR = Path(__file__).resolve().parents[2] / "roles" / "preflight" / "tasks" / "validate_backups"


def _schedule_storage_tasks_by_name() -> dict[str, str]:
    tasks = yaml.safe_load((BACKUP_TASK_DIR / "schedule_storage.yml").read_text(encoding="utf-8"))
    return {
        task["name"]: task["ansible.builtin.set_fact"]["acm_switchover_validation_results"]
        for task in tasks
        if isinstance(task, dict) and "name" in task and "ansible.builtin.set_fact" in task
    }


def test_primary_backup_selector_falls_back_without_creation_timestamp():
    text = (BACKUP_TASK_DIR / "artifacts.yml").read_text(encoding="utf-8")

    assert "primary_backups_with_timestamps" in text
    assert "primary_backups | selectattr('metadata.creationTimestamp', 'defined') | list" in text
    assert "else (primary_backups | first | default({}))" in text


def test_secondary_backup_selector_falls_back_without_creation_timestamp():
    text = (BACKUP_TASK_DIR / "artifacts.yml").read_text(encoding="utf-8")

    assert "secondary_backups_with_timestamps" in text
    assert "secondary_backups | selectattr('metadata.creationTimestamp', 'defined') | list" in text
    assert "else (secondary_backups | first | default({}))" in text


def test_managed_cluster_backup_selector_falls_back_without_creation_timestamp():
    text = (BACKUP_TASK_DIR / "managed_cluster_backups.yml").read_text(encoding="utf-8")

    assert "backups_with_timestamps" in text
    assert "backups | selectattr('metadata.creationTimestamp', 'defined') | list" in text
    assert "else (backups | last | default({}))" in text


def test_backup_schedule_preflight_enforces_single_schedule_contract():
    """Preflight BackupSchedule checks must require == 1, fail on >1, and preserve False on 0 (#478)."""
    tasks = _schedule_storage_tasks_by_name()
    presence_expr = tasks["Record BackupSchedule presence"]
    msa_expr = tasks["Record BackupSchedule managed service account configuration"]

    assert "== 1" in presence_expr
    assert "> 1" in presence_expr
    assert "multiple primary hub BackupSchedule resources found" in presence_expr
    assert "schedule_names" in presence_expr

    assert "== 1" in msa_expr
    assert "> 1" in msa_expr
    assert "multiple BackupSchedule resources found; cannot validate useManagedServiceAccount" in msa_expr
    msa_detail = msa_expr.split('"useManagedServiceAccount":', 1)[1].split('"recommended_action":', 1)[0]
    assert "None" in msa_detail
    assert "> 1" in msa_detail
    assert "== 1" not in msa_detail
