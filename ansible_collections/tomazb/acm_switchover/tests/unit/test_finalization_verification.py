"""Tests for finalization role backup and MCH verification hardening."""

import pathlib

import yaml
from yaml_contract_helpers import _flatten_tasks

from ansible_collections.tomazb.acm_switchover.plugins.plugin_utils.protected_inputs import RESERVED_PREFIXES

ROLES_DIR = pathlib.Path(__file__).resolve().parents[2] / "roles"
FINALIZATION_TASKS = ROLES_DIR / "finalization" / "tasks"


def _load_yaml(name: str) -> list[dict]:
    return yaml.safe_load((FINALIZATION_TASKS / name).read_text())


def _main_block_tasks() -> list[dict]:
    main_tasks = _load_yaml("main.yml")
    for task in main_tasks:
        if "block" in task:
            return task["block"]
    raise AssertionError("finalization/main.yml must contain a block of phase tasks")


def test_main_cleans_restores_before_enabling_backups():
    """finalization/main.yml must clean secondary restores before enabling backups."""
    includes = [task.get("ansible.builtin.include_tasks", "") for task in _main_block_tasks()]

    assert "cleanup_restores.yml" in includes, "main.yml must include cleanup_restores.yml"
    assert "enable_backups.yml" in includes, "main.yml must include enable_backups.yml"
    assert includes.index("cleanup_restores.yml") < includes.index(
        "enable_backups.yml"
    ), "cleanup_restores.yml must run before enable_backups.yml"


def test_cleanup_restores_refuses_unexpected_resources_before_delete():
    """Collection finalization must fail closed instead of deleting unrelated Restore resources."""
    text = (FINALIZATION_TASKS / "cleanup_restores.yml").read_text()

    assert "Refuse to delete unexpected Restore resources" in text
    assert "restore-acm-passive-sync" in text
    assert "restore-acm-full" in text
    assert "restore-acm-activate" in text
    assert "syncRestoreWithNewBackups" in text
    assert "_acm_secondary_unexpected_restore_names" in text


def test_cleanup_restores_deletes_only_classified_candidates():
    """Collection restore cleanup must delete only switchover-owned candidates and wait on those deletions."""
    text = (FINALIZATION_TASKS / "cleanup_restores.yml").read_text()

    assert "_acm_secondary_cleanup_candidate_restores | default([])" in text
    # #611: each candidate is deleted by identity, and only an accepted DELETE's UID is waited for.
    assert "include_tasks: delete_judged_restore.yml" in text
    assert "include_tasks: wait_deleted_restores_absent.yml" in text
    wait = (FINALIZATION_TASKS / "wait_deleted_restores_absent.yml").read_text()
    assert "_acm_deleted_restores[name]" in wait


def test_main_repairs_backup_schedule_collision_before_continuity_checks():
    """Collection finalization must mirror Python's BackupSchedule delete/recreate collision repair."""
    includes = [task.get("ansible.builtin.include_tasks", "") for task in _main_block_tasks()]

    assert "repair_backup_schedule_collision.yml" in includes
    assert includes.index("verify_backups.yml") > includes.index("repair_backup_schedule_collision.yml")
    assert includes.index("enable_backups.yml") < includes.index("repair_backup_schedule_collision.yml")


def test_repair_backup_schedule_collision_deletes_and_recreates_schedule():
    """Collision repair must delete and recreate the current BackupSchedule outside dry-run."""
    path = FINALIZATION_TASKS / "repair_backup_schedule_collision.yml"
    assert path.exists(), "finalization must define BackupSchedule collision repair tasks"
    text = path.read_text()
    tasks = _flatten_tasks(yaml.safe_load(text))

    delete_tasks = [
        task
        for task in tasks
        if task.get("tomazb.acm_switchover.acm_uid_guarded_delete", {}).get("kind") == "BackupSchedule"
        and task["tomazb.acm_switchover.acm_uid_guarded_delete"].get("expected_uid")
    ]
    # Never a name-only delete of a BackupSchedule (CodeRabbit r4771278162).
    assert not [
        task
        for task in tasks
        if task.get("kubernetes.core.k8s", {}).get("kind") == "BackupSchedule"
        and task.get("kubernetes.core.k8s", {}).get("state") == "absent"
    ]
    # #341: the re-create is the create-only, read-back-proven write the restoration also uses.
    write_tasks = _flatten_tasks(yaml.safe_load((FINALIZATION_TASKS / "write_backup_schedule_proven.yml").read_text()))
    assert "write_backup_schedule_proven.yml" in text
    create_tasks = [
        task
        for task in write_tasks
        if task.get("tomazb.acm_switchover.acm_restore_guarded_mutation", {}).get("kind") == "BackupSchedule"
        and task["tomazb.acm_switchover.acm_restore_guarded_mutation"].get("action") == "create"
    ]
    # Create-only at the API boundary: no task may create-or-update a BackupSchedule (Astra 9818b022).
    assert not [
        task
        for task in tasks + write_tasks
        if task.get("kubernetes.core.k8s", {}).get("kind") == "BackupSchedule"
        and task.get("kubernetes.core.k8s", {}).get("state") in ("present", "patched")
    ]

    assert delete_tasks, "collision repair must delete the current BackupSchedule"
    assert create_tasks, "collision repair must recreate the BackupSchedule"
    assert "rescue:" in text
    assert "Restore BackupSchedule after failed collision repair" in text
    assert "default('dry_run') == 'execute'" in text
    assert "restore_only_no_backup_schedule" in text


def test_repair_backup_schedule_collision_preserves_body_before_delete():
    """Collision repair must save a reusable body before deleting the schedule."""
    text = (FINALIZATION_TASKS / "repair_backup_schedule_collision.yml").read_text()
    assert text.index("Save BackupSchedule body for collision repair") < text.index(
        "Delete BackupSchedule for collision repair"
    )
    assert "_backup_schedule_collision_repair_body" in text


def test_repair_backup_schedule_collision_rescue_fails_loudly_if_restore_fails():
    """A failed rescue restore must not be hidden after collision repair delete/recreate fails."""
    tasks = _load_yaml("repair_backup_schedule_collision.yml")
    recreate_block = next(task for task in tasks if task.get("name") == "Recreate BackupSchedule for collision repair")
    rescue_text = str(recreate_block.get("rescue", []))

    assert "ignore_errors" not in rescue_text
    assert "Capture BackupSchedule collision repair failure" in rescue_text
    assert "Fail after BackupSchedule collision repair and restore failure" in rescue_text
    assert "_backup_schedule_collision_repair_failure" in rescue_text
    assert "_backup_schedule_collision_repair_body" in rescue_text


def test_repair_backup_schedule_collision_validates_cardinality_in_dry_run():
    """Dry-run must still fail fast when BackupSchedule cardinality is unsafe."""
    tasks = _load_yaml("repair_backup_schedule_collision.yml")
    missing_name = "Fail fast when normal finalization has no BackupSchedule to repair"
    multiple_name = "Refuse to repair when multiple BackupSchedules exist"
    missing_task = next(task for task in tasks if task.get("name") == missing_name)
    multiple_task = next(task for task in tasks if task.get("name") == multiple_name)

    assert "dry_run" not in str(missing_task.get("when", ""))
    assert "dry_run" not in str(multiple_task.get("when", ""))


def test_the_preview_decision_that_lifts_the_missing_schedule_refusal_is_reserved():
    """#636: the refusal also protects an executing run, so extra vars must not decide it."""
    tasks = _load_yaml("repair_backup_schedule_collision.yml")
    decision = next(
        task["ansible.builtin.set_fact"]
        for task in tasks
        if task.get("name") == "Decide whether this preview plans to create the missing BackupSchedule"
    )
    (name,) = decision
    missing = next(
        task
        for task in tasks
        if task.get("name") == "Fail fast when normal finalization has no BackupSchedule to repair"
    )

    assert name.startswith(RESERVED_PREFIXES)
    assert f"not ({name} | bool)" in missing["when"]


def test_main_resets_auto_import_after_backup_and_mch_verification():
    """Finalization auto-import reset must match Python's post-verification ordering."""
    includes = [task.get("ansible.builtin.include_tasks", "") for task in _main_block_tasks()]

    assert "verify_backups.yml" in includes, "main.yml must verify backups"
    assert "verify_mch.yml" in includes, "main.yml must verify MCH health"
    assert "reset_auto_import.yml" in includes, "main.yml must reset auto-import strategy"
    assert includes.index("verify_backups.yml") < includes.index("reset_auto_import.yml")
    assert includes.index("verify_mch.yml") < includes.index("reset_auto_import.yml")
    assert includes.index("reset_auto_import.yml") < includes.index("handle_old_hub.yml")


def test_main_restores_backup_baseline_from_checkpoint():
    """finalization/main.yml must reload persisted backup baseline on resume."""
    text = (FINALIZATION_TASKS / "main.yml").read_text()
    assert "operational_data" in text
    assert "backup_schedule_enabled_at" in text
    assert "(_checkpoint_enter | default({})).get('facts', {})" in text
    assert "default(omit)" not in text, "main.yml must not persist nested omit placeholders into checkpoint data"


def test_main_restores_saved_backup_schedule_from_checkpoint():
    """finalization/main.yml must reload saved BackupSchedule state on resume."""
    text = (FINALIZATION_TASKS / "main.yml").read_text()
    assert (
        "saved_backup_schedule" in text
    ), "main.yml must rehydrate saved_backup_schedule from checkpoint operational_data"


def test_verify_backups_routes_current_creation_and_health_to_the_domain_owner():
    """Strict producer behavior is exercised in test_backup_continuity; this protects wiring."""
    tasks = _load_yaml("verify_backups.yml")
    timeout_task = next(
        task
        for task in tasks
        if "_acm_secondary_backup_verify_timeout_seconds" in task.get("ansible.builtin.set_fact", {})
    )
    timeout_expr = timeout_task["ansible.builtin.set_fact"]["_acm_secondary_backup_verify_timeout_seconds"]
    assert "+ 600" in timeout_expr and "veleroSchedule" in timeout_expr
    proof_task = next(task for task in tasks if "tomazb.acm_switchover.acm_backup_continuity" in task)
    args = proof_task["tomazb.acm_switchover.acm_backup_continuity"]
    assert args["inputs"] == {
        "enabled_at_present": True,
        "enabled_at": "{{ acm_switchover_backup_schedule_enabled_at }}",
    }
    assert "_acm_secondary_backup_verify_timeout_seconds" in args["timeout"]
    assert args["context"] == "{{ acm_switchover_hubs.secondary.context }}"
    assert args["kubeconfig"] == "{{ acm_switchover_hubs.secondary.kubeconfig }}"
    assert not any(key in args for key in ("resources", "inventory", "proof"))
    publisher = next(
        task["ansible.builtin.set_fact"]["acm_switchover_verify_backups_result"]
        for task in tasks
        if task.get("name") == "Publish backup verification result"
    )
    assert proof_task["register"] + ".proof.name" in publisher["backup_name"]
    assert proof_task["register"] + ".proof.phase" in publisher["backup_phase"]


def test_enable_backups_only_records_baseline_for_real_runs():
    """enable_backups.yml must not record a checkpoint baseline during dry-run."""
    text = (FINALIZATION_TASKS / "enable_backups.yml").read_text()
    assert "acm_switchover_backup_schedule_enabled_at" in text
    assert (
        "default('dry_run') == 'execute'" in text
    ), "enable_backups.yml must guard baseline timestamp recording for real execution only"


def test_enable_backups_can_recreate_saved_schedule():
    """enable_backups.yml must support recreating a saved BackupSchedule when none exists."""
    text = (FINALIZATION_TASKS / "enable_backups.yml").read_text()
    assert "saved_schedule" in text, "enable_backups.yml must pass saved_schedule into acm_backup_schedule"
    assert (
        "operation.action == 'create'" in text
    ), "enable_backups.yml must create a BackupSchedule when planning returns create"
    assert (
        "acm_finalization_backup_schedules_info" in text
    ), "enable_backups.yml must refresh schedule facts after create/patch so later verification sees current state"


def test_verify_backups_skips_restore_only_when_no_backup_schedule_exists():
    """restore-only finalization must not fail because BackupSchedule is intentionally absent."""
    text = (FINALIZATION_TASKS / "verify_backups.yml").read_text()
    assert "restore_only" in text, "verify_backups.yml must branch explicitly for restore-only mode"
    assert (
        "status: skipped" in text
    ), "verify_backups.yml must publish a skipped result when restore-only has no BackupSchedule to verify"


def test_verify_backups_publish_preserves_existing_skip_result():
    """Only the current invocation skip decision prevents publishing pass from unset proof."""
    tasks = _load_yaml("verify_backups.yml")
    publish_task = next(
        task
        for task in tasks
        if task.get("name") == "Publish backup verification result"
        and "acm_switchover_verify_backups_result" in task.get("ansible.builtin.set_fact", {})
    )

    when = publish_task.get("when", [])
    if isinstance(when, str):
        when = [when]
    when_text = " ".join(str(item) for item in when)

    assert "not (acm_switchover_backup_verification_skipped | bool)" in when_text
    clear = tasks[0]["ansible.builtin.set_fact"]
    assert clear["acm_switchover_backup_verification_skipped"] is False
    skips = [
        t
        for t in tasks
        if t.get("ansible.builtin.set_fact", {}).get("acm_switchover_backup_verification_skipped") is True
    ]
    assert len(skips) == 2
    assert all(
        t["ansible.builtin.set_fact"]["acm_switchover_verify_backups_result"]["status"] == "skipped" for t in skips
    )


def test_reset_auto_import_deletes_import_controller_configmap_when_sync_was_set():
    """Reset must remove the temporary ConfigMap instead of patching ImportOnly."""
    tasks = _load_yaml("reset_auto_import.yml")
    text = (FINALIZATION_TASKS / "reset_auto_import.yml").read_text()

    read_tasks = [task for task in tasks if task.get("kubernetes.core.k8s_info", {}).get("kind") == "ConfigMap"]
    delete_tasks = [task for task in tasks if task.get("kubernetes.core.k8s", {}).get("kind") == "ConfigMap"]

    assert read_tasks, "reset_auto_import.yml must read current autoImportStrategy before deleting"
    assert delete_tasks, "reset_auto_import.yml must delete import-controller-config when reset is needed"
    delete_task = delete_tasks[0]
    module_args = delete_task["kubernetes.core.k8s"]
    assert module_args["name"] == "import-controller-config"
    assert module_args["namespace"] == "multicluster-engine"
    assert module_args["state"] == "absent"
    assert "ImportAndSync" in str(delete_task.get("when", ""))
    assert "{{" not in str(delete_task.get("when", ""))
    assert "autoImportStrategy: ImportOnly" not in text
    assert "state: patched" not in text


def test_verify_mch_requires_running_phase_and_healthy_pods():
    """verify_mch.yml must require a Running MCH and healthy ACM pods."""
    tasks = _load_yaml("verify_mch.yml")

    mch_tasks = [task for task in tasks if task.get("kubernetes.core.k8s_info", {}).get("kind") == "MultiClusterHub"]
    assert mch_tasks, "verify_mch.yml must query MultiClusterHub resources"
    mch_wait_task = mch_tasks[0]
    assert "retries" in mch_wait_task, "verify_mch.yml must wait for MCH readiness"
    assert "delay" in mch_wait_task, "verify_mch.yml must poll for MCH readiness"
    assert "Running" in str(
        mch_wait_task.get("until", "")
    ), "verify_mch.yml must wait for MultiClusterHub phase Running"

    pod_tasks = [task for task in tasks if task.get("kubernetes.core.k8s_info", {}).get("kind") == "Pod"]
    assert pod_tasks, "verify_mch.yml must verify ACM pod health"
    pod_wait_task = pod_tasks[0]
    assert pod_wait_task["kubernetes.core.k8s_info"]["namespace"] == "open-cluster-management"
    assert "retries" in pod_wait_task, "verify_mch.yml must wait for ACM pods to recover"
    assert "delay" in pod_wait_task, "verify_mch.yml must poll ACM pod health"
    until = str(pod_wait_task.get("until", ""))
    assert "Running" in until and "Succeeded" in until, "verify_mch.yml must only accept Running/Succeeded ACM pods"
    text = (FINALIZATION_TASKS / "verify_mch.yml").read_text()
    assert "status: skipped" in text, "verify_mch.yml must skip verification in dry-run"
    assert "Ready" in text, "verify_mch.yml must require pod readiness, not only pod phase"
    assert "CrashLoopBackOff" in text, "verify_mch.yml must reject crash-looping ACM pods"
