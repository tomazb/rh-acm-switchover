"""Integration tests for switchover execution roles."""


def test_execute_mode_primary_prep_without_a_live_cluster_refuses_before_its_plan(
    run_role_fixture,
):
    """Execute mode never takes pre-seeded fixtures for the #418 entry gate: without a live
    hub the MultiClusterHub read is unreadable and the role refuses before planning the pause.
    That a reachable hub on a pinned minor reaches the BackupSchedule PATCH is shown against a
    fake API in test_acm_minor_contract_gate_runtime.py."""
    completed = run_role_fixture(
        "primary_prep",
        "execute_primary_prep_mutation_plan.yml",
    )

    assert completed.returncode != 0
    assert "primary_prep refused before any further change" in completed.stdout
    assert "multiclusterhub_unreadable" in completed.stdout
    assert "Plan BackupSchedule pause operation" not in completed.stdout
    assert "Patch BackupSchedule to paused state" not in completed.stdout


def test_primary_prep_and_activation_fixture_pass(run_switchover_fixture):
    completed, report = run_switchover_fixture("passive_activation_success.yml")
    assert completed.returncode == 0
    assert report.get("phases", {}).get("primary_prep", {}).get("status") == "pass"
    assert report.get("phases", {}).get("activation", {}).get("status") == "pass"


def test_post_activation_dry_run_fixture_reports_skip(run_switchover_fixture):
    completed, report = run_switchover_fixture("post_activation_dry_run_skip.yml")
    assert completed.returncode == 0
    assert report["phases"]["post_activation"]["status"] == "skipped"
    assert report["phases"]["post_activation"]["reason"] == "dry_run"


def test_restore_activation_fixture_reports_delete_and_create_plan(
    run_switchover_fixture,
):
    completed, report = run_switchover_fixture("restore_activation_success.yml")
    assert completed.returncode == 0
    assert report["phases"]["activation"]["status"] == "pass"
    # A dry run predicts the journaled transaction and records nothing.
    assert report["phases"]["activation"]["operation"]["mutation_kind"] == "passive_restore"
    assert report["phases"]["activation"]["operation"]["journaled"] is False
    assert report["phases"]["activation"]["wait_target"]["name"] == "restore-acm-activate"
    assert "Would journal the passive_restore migration evidence" in completed.stdout


def test_stale_preflight_restore_facts_do_not_allow_failed_live_activation_restore(
    run_switchover_fixture,
):
    completed, report = run_switchover_fixture("stale_preflight_live_activation_failure.yml")
    assert completed.returncode != 0
    assert "Passive sync restore not ready: Failed" in completed.stdout
    assert "Freeze the controller-predicted Backups into a migration journal" not in completed.stdout
    assert report.get("phases", {}).get("activation") is None


def test_full_activation_fixture_reports_full_restore_plan(run_switchover_fixture):
    completed, report = run_switchover_fixture("full_activation_success.yml")
    assert completed.returncode == 0
    assert report["phases"]["activation"]["status"] == "pass"
    assert report["phases"]["activation"]["operation"]["mutation_kind"] == "full_restore"
    assert report["phases"]["activation"]["wait_target"]["name"] == "restore-acm-full"


def test_finalization_fixture_reports_enable_backup_operation(run_switchover_fixture):
    completed, report = run_switchover_fixture("finalization_backup_recovery.yml")
    assert completed.returncode == 0
    assert report["phases"]["finalization"]["status"] == "pass"
    assert report["phases"]["finalization"]["enable_backups"]["operation"]["action"] == "patch"


def test_finalization_plans_no_collision_repair_for_a_healthy_enabled_schedule(
    run_switchover_fixture,
):
    """#341 option B: a preview of a healthy, enabled BackupSchedule plans no delete and re-create."""
    completed, report = run_switchover_fixture("finalization_noop.yml")
    assert completed.returncode == 0
    assert report["phases"]["finalization"]["status"] == "pass"
    assert report["phases"]["finalization"]["enable_backups"]["operation"]["action"] == "none"
    repair = report["phases"]["finalization"]["backup_schedule_collision_repair"]
    assert repair["changed"] is False
    assert repair["planned_action"] == "none"
    assert "No BackupSchedule collision repair planned:" in repair["message"]
    assert "does not report BackupCollision" in repair["message"]


def test_switchover_invalid_report_dir_fails_without_writing_report(
    run_switchover_fixture,
):
    completed, report = run_switchover_fixture("invalid_report_dir.yml")
    assert completed.returncode != 0
    assert report == {}
    assert "Path traversal attempt" in completed.stdout or "Path traversal attempt" in completed.stderr


def test_switchover_playbook_rejects_restore_only_mode(run_switchover_fixture):
    completed, report = run_switchover_fixture("restore_only_rejected.yml")
    assert completed.returncode != 0
    assert report == {}
    assert "restore_only mode must use" in completed.stdout or "restore_only mode must use" in completed.stderr
    assert "Run primary prep" not in completed.stdout
