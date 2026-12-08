"""Tests for the acm_backup_schedule collection module."""

from __future__ import annotations

import pytest

from ansible_collections.tomazb.acm_switchover.plugins.modules.acm_backup_schedule import (
    backup_schedule_pause_mode,
    build_backup_schedule_operation,
    main,
)


def _run_module(
    monkeypatch,
    *,
    acm_version: str = "2.13.2",
    intent: str = "pause",
    schedules: list[dict] | None = None,
    saved_schedule: dict | None = None,
    check_mode: bool = False,
) -> dict:
    captured: dict = {}

    class FakeModule:
        def __init__(self, *args, **kwargs):
            self.params = {
                "acm_version": acm_version,
                "intent": intent,
                "schedules": schedules or [],
                "saved_schedule": saved_schedule or {},
            }
            self.check_mode = check_mode

        def exit_json(self, **kwargs):
            captured["exit"] = kwargs
            raise SystemExit(0)

        def fail_json(self, **kwargs):
            captured["fail"] = kwargs
            raise SystemExit(1)

    monkeypatch.setattr(
        "ansible_collections.tomazb.acm_switchover.plugins.modules.acm_backup_schedule.AnsibleModule",
        FakeModule,
    )

    try:
        main()
    except SystemExit:
        pass
    return captured


@pytest.mark.parametrize("acm_version", ["2.12.0", "2.14.2", "2.17.4", "5.0", "5.0.1", " 5.0.1 ", "5.0.0-rc1"])
def test_pause_mode_uses_spec_paused_for_acm_212_plus(acm_version):
    assert backup_schedule_pause_mode(acm_version) == "pause"


@pytest.mark.parametrize("acm_version", ["2.11.0", "2.11.6", "2.11.999", "2.10.4"])
def test_pause_mode_refuses_a_version_without_spec_paused(acm_version):
    with pytest.raises(ValueError, match="no BackupSchedule spec.paused support"):
        backup_schedule_pause_mode(acm_version)


@pytest.mark.parametrize("intent", ["pause", "enable"])
@pytest.mark.parametrize("acm_version", ["2.11.0", "2.11.9", "2.10.4"])
def test_a_version_below_2_12_fails_with_no_plan(intent, acm_version):
    with pytest.raises(ValueError, match="no BackupSchedule spec.paused support"):
        build_backup_schedule_operation(acm_version, intent, [{"metadata": {"name": "s"}, "spec": {}}], {"spec": {}})


def test_no_operation_ever_plans_a_delete():
    for version in ("2.12.0", "2.14.2", "2.17.4", "5.0.1"):
        for intent in ("pause", "enable"):
            for paused in (True, False):
                schedules = [{"metadata": {"name": "s"}, "spec": {"paused": paused}}]
                operation = build_backup_schedule_operation(version, intent, schedules)
                assert operation["action"] in {"none", "patch"} and operation["mode"] == "pause"


@pytest.mark.parametrize("intent", ["pause", "enable"])
def test_run_module_fails_below_2_12_and_returns_no_plan(monkeypatch, intent):
    """Review Focus 5: a direct module call on ACM 2.11 fails clearly and plans nothing."""
    result = _run_module(
        monkeypatch,
        acm_version="2.11.0",
        intent=intent,
        schedules=[{"metadata": {"name": "acm-hub-backup"}, "spec": {"paused": False}}],
        saved_schedule={"metadata": {"name": "acm-hub-backup"}, "spec": {}},
    )

    assert "exit" not in result
    assert set(result["fail"]) == {"msg"}
    assert result["fail"]["msg"] == (
        "ACM 2.11.0 has no BackupSchedule spec.paused support and is not a supported version; "
        "no BackupSchedule operation is planned."
    )


def test_build_pause_operation_for_spec_paused_mode():
    operation = build_backup_schedule_operation(
        acm_version="2.13.2",
        intent="pause",
        schedules=[{"metadata": {"name": "acm-hub-backup"}, "spec": {"paused": False}}],
    )
    assert operation["action"] == "patch"
    assert operation["patch"]["spec"]["paused"] is True


def test_build_rejects_multiple_backup_schedules():
    with pytest.raises(ValueError, match="Multiple BackupSchedules"):
        build_backup_schedule_operation(
            acm_version="2.13.2",
            intent="pause",
            schedules=[
                {"metadata": {"name": "schedule-a"}, "spec": {"paused": False}},
                {"metadata": {"name": "schedule-b"}, "spec": {"paused": True}},
            ],
        )


def test_build_returns_none_when_schedules_empty():
    for intent in ("pause", "enable"):
        operation = build_backup_schedule_operation(
            acm_version="2.13.2",
            intent=intent,
            schedules=[],
        )
        assert operation["action"] == "none"


def test_build_enable_creates_saved_schedule_when_missing_on_secondary():
    operation = build_backup_schedule_operation(
        acm_version="2.14.2",
        intent="enable",
        schedules=[],
        saved_schedule={
            "apiVersion": "cluster.open-cluster-management.io/v1beta1",
            "kind": "BackupSchedule",
            "metadata": {
                "name": "acm-hub-backup",
                "namespace": "open-cluster-management-backup",
            },
            "spec": {"veleroSchedule": "*/30 * * * *", "paused": True},
        },
    )
    assert operation["action"] == "create"
    assert operation["body"]["metadata"]["name"] == "acm-hub-backup"
    assert operation["body"]["spec"]["paused"] is False


def test_build_returns_none_when_already_paused():
    operation = build_backup_schedule_operation(
        acm_version="2.13.2",
        intent="pause",
        schedules=[{"spec": {"paused": True}}],
    )
    assert operation["action"] == "none"


def test_build_returns_none_when_already_enabled():
    operation = build_backup_schedule_operation(
        acm_version="2.13.2",
        intent="enable",
        schedules=[{"spec": {"paused": False}}],
    )
    assert operation["action"] == "none"


def test_build_enable_patches_paused_schedule():
    operation = build_backup_schedule_operation(
        acm_version="2.13.2",
        intent="enable",
        schedules=[{"spec": {"paused": True}}],
    )
    assert operation["action"] == "patch"
    assert operation["patch"]["spec"]["paused"] is False


@pytest.mark.parametrize("acm_version", ["2.14.3-rc1", "2.14.3+build", "2.14.3-rc1+build"])
def test_pause_mode_uses_spec_paused_for_suffixed_modern_versions(acm_version):
    """Suffixed modern versions should be classified by their numeric prefix."""
    assert backup_schedule_pause_mode(acm_version) == "pause"


def test_pause_mode_raises_on_unparseable_version():
    """Truly unparseable versions should fail closed."""
    with pytest.raises(ValueError, match="Invalid ACM version format"):
        backup_schedule_pause_mode("not-a-version")


def test_pause_mode_raises_on_single_segment_version():
    """Single segment versions should raise ValueError."""
    with pytest.raises(ValueError, match="Invalid ACM version format"):
        backup_schedule_pause_mode("2")


def test_pause_mode_raises_on_empty_version():
    """Empty version should raise ValueError."""
    with pytest.raises(ValueError, match="Invalid ACM version format"):
        backup_schedule_pause_mode("")


def test_run_module_check_mode_reports_would_change_for_planned_pause(monkeypatch):
    schedules = [{"metadata": {"name": "acm-hub-backup"}, "spec": {"paused": False}}]

    result = _run_module(monkeypatch, schedules=schedules, check_mode=True)

    assert result["exit"]["changed"] is True
    assert result["exit"]["operation"]["action"] == "patch"
    assert result["exit"]["operation"]["patch"] == {"spec": {"paused": True}}
    assert schedules == [{"metadata": {"name": "acm-hub-backup"}, "spec": {"paused": False}}]


def test_run_module_pause_when_already_paused_is_idempotent(monkeypatch):
    result = _run_module(
        monkeypatch,
        schedules=[{"metadata": {"name": "acm-hub-backup"}, "spec": {"paused": True}}],
    )

    assert result["exit"] == {
        "changed": False,
        "operation": {"action": "none", "mode": "pause"},
    }


def test_run_module_enable_when_already_enabled_is_idempotent(monkeypatch):
    result = _run_module(
        monkeypatch,
        intent="enable",
        schedules=[{"metadata": {"name": "acm-hub-backup"}, "spec": {"paused": False}}],
    )

    assert result["exit"] == {
        "changed": False,
        "operation": {"action": "none", "mode": "pause"},
    }


# -- #341 option B: collision repair decision -------------------------------------------------


@pytest.mark.parametrize(
    "status,action",
    [({"phase": "BackupCollision"}, "recreate"), ({"phase": "Enabled"}, "none"), ({}, "none")],
    ids=["collision", "enabled", "no-phase"],
)
def test_repair_collision_intent_reports_the_classified_action(monkeypatch, status, action):
    result = _run_module(
        monkeypatch,
        intent="repair_collision",
        schedules=[{"metadata": {"name": "schedule-rhacm"}, "spec": {}, "status": status}],
    )

    assert result["exit"]["operation"]["action"] == action
    assert result["exit"]["changed"] is (action == "recreate")


def test_repair_collision_intent_reports_a_missing_schedule(monkeypatch):
    result = _run_module(monkeypatch, intent="repair_collision", schedules=[])

    assert result["exit"]["operation"]["action"] == "missing"


@pytest.mark.parametrize(
    "schedule,code",
    [
        (
            {"metadata": {"name": "s"}, "spec": {"paused": True}, "status": {"phase": "Paused"}},
            "backup_schedule_paused",
        ),
        ({"metadata": {"name": "s"}, "spec": {}, "status": "BackupCollision"}, "backup_schedule_status_malformed"),
    ],
    ids=["paused", "malformed"],
)
def test_repair_collision_intent_fails_closed(monkeypatch, schedule, code):
    result = _run_module(monkeypatch, intent="repair_collision", schedules=[schedule])

    assert code in result["fail"]["msg"]
