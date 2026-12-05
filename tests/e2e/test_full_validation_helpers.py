"""Fast tests for full-validation helper failure and baseline safety handling."""

import json
from unittest.mock import patch

import pytest
from _pytest.outcomes import Failed

import tests.e2e.test_e2e_full_validation as full_validation_mod
from tests.e2e.full_validation_helpers import (
    RunResult,
    assert_hub_is_primary,
    get_argocd_apps,
    get_backup_schedule_phase,
    get_managed_cluster_count,
    wait_and_assert_hub_is_primary,
)


def _suite():
    return full_validation_mod.TestFullValidation()


def test_get_argocd_apps_fails_on_kubectl_error(mocker):
    """Auth/API failures must not be downgraded to an empty app list."""
    mocker.patch(
        "tests.e2e.full_validation_helpers.kubectl",
        return_value=RunResult(
            1,
            "",
            "error: You must be logged in to the server\n",
            ["kubectl", "--context", "hub-a", "get", "applications.argoproj.io"],
        ),
    )

    with pytest.raises(Failed, match="hub-a"):
        get_argocd_apps("hub-a")


def test_get_argocd_apps_fails_on_invalid_json(mocker):
    """Parse failures must stop the test instead of pretending no Argo CD apps exist."""
    mocker.patch(
        "tests.e2e.full_validation_helpers.kubectl",
        return_value=RunResult(
            0,
            "warning...{not-json}",
            "",
            ["kubectl", "--context", "hub-a", "get", "applications.argoproj.io"],
        ),
    )

    with pytest.raises(Failed, match="Invalid Argo CD Applications JSON"):
        get_argocd_apps("hub-a")


def test_get_backup_schedule_phase_distinguishes_not_found_from_errors(mocker):
    """BackupSchedule NotFound returns '', success returns phase, and API/auth/namespace errors raise RuntimeError (#452)."""
    mocker.patch(
        "tests.e2e.full_validation_helpers.kubectl",
        return_value=RunResult(
            1,
            "",
            'Error from server (NotFound): backupschedules.cluster.open-cluster-management.io "acm-hub-backup" not found\n',
            ["kubectl"],
        ),
    )
    assert get_backup_schedule_phase("hub-a") == ""

    mocker.patch(
        "tests.e2e.full_validation_helpers.kubectl",
        return_value=RunResult(
            1,
            "",
            'Error from server (NotFound): backupschedules.cluster.open-cluster-management.io "custom-bs" not found\n',
            ["kubectl"],
        ),
    )
    assert get_backup_schedule_phase("hub-a", name="custom-bs") == ""

    mocker.patch(
        "tests.e2e.full_validation_helpers.kubectl",
        return_value=RunResult(0, "Enabled\n", "", ["kubectl"]),
    )
    assert get_backup_schedule_phase("hub-a") == "Enabled"

    error_stderrs = [
        "error: You must be logged in to the server (Unauthorized)\n",
        'Error from server (NotFound): namespaces "open-cluster-management-backup" not found\n',
        "Unable to connect to the server: getting credentials: exec: executable aws-iam-authenticator not found\n",
        "Error from server (NotFound): the server could not find the requested resource\n",
        'Error from server (NotFound): backupschedules.cluster.open-cluster-management.io "other-schedule" not found\n',
    ]
    for stderr in error_stderrs:
        mocker.patch(
            "tests.e2e.full_validation_helpers.kubectl",
            return_value=RunResult(1, "", stderr, ["kubectl"]),
        )
        with pytest.raises(RuntimeError, match="Failed to query BackupSchedule"):
            get_backup_schedule_phase("hub-a")


def test_ensure_bs_on_primary_fails_fast_on_timeout_and_api_error(mocker):
    """_ensure_bs_on_primary must fail on timeout and refuse destructive recovery on initial kubectl error (#452)."""
    suite = _suite()
    full_validation_mod.TestFullValidation._primary = "primary-hub"
    full_validation_mod.TestFullValidation._secondary = "secondary-hub"

    mocker.patch(
        "tests.e2e.test_e2e_full_validation.get_backup_schedule_phase",
        side_effect=RuntimeError("kubectl auth error"),
    )
    kubectl_mock = mocker.patch("tests.e2e.test_e2e_full_validation.kubectl")

    with pytest.raises(RuntimeError, match="kubectl auth error"):
        suite._ensure_bs_on_primary()
    kubectl_mock.assert_not_called()

    clock = [0.0]
    sleep_calls = []

    def fake_monotonic():
        return clock[0]

    def fake_sleep(seconds):
        sleep_calls.append(seconds)
        clock[0] += seconds

    mocker.patch("tests.e2e.test_e2e_full_validation.time.monotonic", side_effect=fake_monotonic)
    mocker.patch("tests.e2e.test_e2e_full_validation.time.sleep", side_effect=fake_sleep)
    mocker.patch(
        "tests.e2e.test_e2e_full_validation.get_backup_schedule_phase",
        return_value="Paused",
    )
    with pytest.raises(Failed, match="did not become Enabled"):
        suite._ensure_bs_on_primary()
    assert len(sleep_calls) == 12
    assert sum(sleep_calls) == pytest.approx(120.0)


def test_ensure_bs_on_primary_enforces_120s_deadline_with_slow_polls(mocker):
    """_ensure_bs_on_primary must stop at the 120s wall-clock deadline even when polls themselves take time (#452)."""
    suite = _suite()
    full_validation_mod.TestFullValidation._primary = "primary-hub"
    full_validation_mod.TestFullValidation._secondary = "secondary-hub"

    clock = [0.0]
    poll_calls: list[tuple[float, float]] = []

    def fake_monotonic():
        return clock[0]

    def fake_sleep(seconds):
        clock[0] += seconds

    def fake_get_phase(_context, timeout=30):
        call_index = len(poll_calls)
        poll_calls.append((clock[0], timeout))
        if call_index > 0:
            clock[0] += 10.0
        # Enabled would only arrive on poll 7 (at 140s elapsed) if deadline were ignored.
        if call_index >= 7:
            return "Enabled"
        return "Paused"

    mocker.patch("tests.e2e.test_e2e_full_validation.time.monotonic", side_effect=fake_monotonic)
    mocker.patch("tests.e2e.test_e2e_full_validation.time.sleep", side_effect=fake_sleep)
    mocker.patch("tests.e2e.test_e2e_full_validation.kubectl")
    mocker.patch(
        "tests.e2e.test_e2e_full_validation.get_backup_schedule_phase",
        side_effect=fake_get_phase,
    )

    with pytest.raises(Failed, match="did not become Enabled"):
        suite._ensure_bs_on_primary()
    assert clock[0] <= 120.0
    assert len(poll_calls) == 7

    # Also verify an Enabled response returning right after the 120s deadline is rejected.
    clock[0] = 0.0
    late_calls = 0

    def fake_get_phase_past_deadline(_context, timeout=30):
        nonlocal late_calls
        late_calls += 1
        if late_calls == 1:
            return "Paused"
        clock[0] += 120.0
        return "Enabled"

    mocker.patch(
        "tests.e2e.test_e2e_full_validation.get_backup_schedule_phase",
        side_effect=fake_get_phase_past_deadline,
    )
    with pytest.raises(Failed, match="did not become Enabled"):
        suite._ensure_bs_on_primary()


def test_wait_and_assert_hub_is_primary_handles_transient_and_persistent_errors(mocker):
    """wait_and_assert_hub_is_primary recovers from transient query errors and fails cleanly on persistent errors (#452)."""
    clock = [0.0]

    def fake_time():
        return clock[0]

    def fake_sleep(seconds):
        clock[0] += seconds

    mocker.patch("tests.e2e.full_validation_helpers.time.time", side_effect=fake_time)
    mocker.patch("tests.e2e.full_validation_helpers.time.sleep", side_effect=fake_sleep)

    get_phase_mock = mocker.patch(
        "tests.e2e.full_validation_helpers.get_backup_schedule_phase",
        side_effect=[RuntimeError("transient error"), "Enabled"],
    )
    mc_count_mock = mocker.patch(
        "tests.e2e.full_validation_helpers.get_managed_cluster_count",
        return_value=1,
    )
    wait_and_assert_hub_is_primary("hub-a", timeout=60, poll=15)
    assert get_phase_mock.call_count == 2
    assert mc_count_mock.call_count == 1

    clock[0] = 0.0
    mocker.patch(
        "tests.e2e.full_validation_helpers.get_backup_schedule_phase",
        side_effect=RuntimeError("persistent auth error"),
    )
    mc_count_mock.reset_mock()
    with pytest.raises(Failed, match="persistent auth error"):
        wait_and_assert_hub_is_primary("hub-a", timeout=30, poll=15)
    mc_count_mock.assert_not_called()


def test_phase0_baseline_cleanup_aborts_before_cleaning_secondary_when_primary_unhealthy(mocker):
    """test_phase0_baseline_cleanup must never delete secondary BackupSchedule/Restores unless primary is Enabled (#452)."""
    suite = _suite()
    full_validation_mod.TestFullValidation._primary = "primary-hub"
    full_validation_mod.TestFullValidation._secondary = "secondary-hub"

    mocker.patch.object(suite, "_ensure_bs_on_primary", return_value=None)
    mocker.patch("tests.e2e.test_e2e_full_validation.get_backup_schedule_phase", return_value="Paused")
    clean_bs = mocker.patch.object(suite, "_cleanup_secondary_bs")
    clean_restore = mocker.patch.object(suite, "_cleanup_secondary_restore")
    mocker.patch("tests.e2e.test_e2e_full_validation.PhaseTracker.mark")

    with pytest.raises(AssertionError, match="Enabled"):
        suite.test_phase0_baseline_cleanup(None)

    clean_bs.assert_not_called()
    clean_restore.assert_not_called()


@pytest.mark.parametrize(
    "items",
    [
        [
            {"metadata": {"name": "restore-failed"}, "status": {"phase": "Failed"}},
            {"metadata": {"name": "restore-ok"}, "status": {"phase": "Finished"}},
        ],
        [
            {"metadata": {"name": "restore-ok"}, "status": {"phase": "Finished"}},
            {"metadata": {"name": "restore-null-status"}, "status": None},
            {"metadata": {"name": "restore-failed"}, "status": {"phase": "FinishedWithErrors"}},
        ],
    ],
    ids=["failed-first", "healthy-and-null-first"],
)
def test_cleanup_secondary_restore_deletes_only_failed_restores_by_name(mocker, items):
    """_cleanup_secondary_restore deletes individual failed Restores by name and never passes --all (#452)."""
    suite = _suite()
    full_validation_mod.TestFullValidation._secondary = "secondary-hub"
    calls = []

    def _fake_kubectl(_ctx, *args, **_kwargs):
        calls.append(args)
        if args[0] == "get":
            return RunResult(0, json.dumps({"items": items}), "", ["kubectl"])
        return RunResult(0, "", "", ["kubectl"])

    with patch("tests.e2e.test_e2e_full_validation.kubectl", side_effect=_fake_kubectl), patch(
        "tests.e2e.test_e2e_full_validation.time.sleep"
    ):
        suite._cleanup_secondary_restore()

    delete_calls = [c for c in calls if c[0] == "delete"]
    assert len(delete_calls) == 1
    assert "--all" not in delete_calls[0]
    assert "--" in delete_calls[0]
    assert delete_calls[0][-2:] == ("restore.cluster.open-cluster-management.io", "restore-failed")
    assert "restore-failed" in delete_calls[0]
    assert "restore-ok" not in delete_calls[0]
    assert "restore-null-status" not in delete_calls[0]


def test_cleanup_secondary_restore_fails_on_kubectl_error_or_bad_json(mocker):
    """_cleanup_secondary_restore must fail fast on query error, invalid JSON, or malformed payload shapes (#452)."""
    suite = _suite()
    full_validation_mod.TestFullValidation._secondary = "secondary-hub"

    kubectl_mock = mocker.patch(
        "tests.e2e.test_e2e_full_validation.kubectl",
        return_value=RunResult(1, "", "connection refused\n", ["kubectl"]),
    )
    with pytest.raises(Failed, match="Failed to list Restores"):
        suite._cleanup_secondary_restore()
    assert kubectl_mock.call_count == 1

    for bad_payload in ["{bad-json", "[]", "null", '{"items": "bad"}', '{"items": [{"status": "bad"}]}']:
        kubectl_mock = mocker.patch(
            "tests.e2e.test_e2e_full_validation.kubectl",
            return_value=RunResult(0, bad_payload, "", ["kubectl"]),
        )
        with pytest.raises(Failed, match="Invalid Restore inventory JSON"):
            suite._cleanup_secondary_restore()
        assert kubectl_mock.call_count == 1


def test_get_backup_schedule_phase_empty_status_and_timeout(mocker):
    """Existing BackupSchedule without .status.phase returns 'Unknown' and forwards timeout (#452)."""
    for stdout in ["", "   \n"]:
        kubectl_mock = mocker.patch(
            "tests.e2e.full_validation_helpers.kubectl",
            return_value=RunResult(0, stdout, "", ["kubectl"]),
        )
        assert get_backup_schedule_phase("hub-a", timeout=5.0) == "Unknown"
        assert kubectl_mock.call_args.kwargs["timeout"] == pytest.approx(5.0)


def test_ensure_bs_on_primary_unknown_phase_skips_destructive_recovery(mocker):
    """BackupSchedule without status ('Unknown') must never trigger ArgoCD patch or Restore delete (#452)."""
    suite = _suite()
    full_validation_mod.TestFullValidation._primary = "primary-hub"
    full_validation_mod.TestFullValidation._secondary = "secondary-hub"

    clock = [0.0]

    def fake_monotonic():
        return clock[0]

    def fake_sleep(seconds):
        clock[0] += seconds

    helper_kubectl_mock = mocker.patch(
        "tests.e2e.full_validation_helpers.kubectl",
        return_value=RunResult(0, "", "", ["kubectl"]),
    )
    suite_kubectl_mock = mocker.patch("tests.e2e.test_e2e_full_validation.kubectl")
    mocker.patch("tests.e2e.test_e2e_full_validation.time.monotonic", side_effect=fake_monotonic)
    mocker.patch("tests.e2e.test_e2e_full_validation.time.sleep", side_effect=fake_sleep)

    with pytest.raises(Failed, match="last phase: 'Unknown'"):
        suite._ensure_bs_on_primary()

    assert helper_kubectl_mock.call_count == 12
    suite_kubectl_mock.assert_not_called()


def test_ensure_bs_on_primary_bounds_polls_and_timeouts_to_120s_deadline(mocker):
    """Polling must stop at the 120s deadline and bound each query timeout to poll_remaining (#452)."""
    suite = _suite()
    full_validation_mod.TestFullValidation._primary = "primary-hub"
    full_validation_mod.TestFullValidation._secondary = "secondary-hub"

    # Case 1: 1-second reads must stop at t=120 without starting a poll at t=120.
    clock = [0.0]
    one_sec_polls: list[tuple[float, float]] = []

    def fake_monotonic():
        return clock[0]

    def fake_sleep(seconds):
        clock[0] += seconds

    def fake_get_one_sec(_context, timeout=30):
        idx = len(one_sec_polls)
        one_sec_polls.append((clock[0], timeout))
        if idx > 0:
            clock[0] += 1.0
        return "Paused"

    mocker.patch("tests.e2e.test_e2e_full_validation.time.monotonic", side_effect=fake_monotonic)
    mocker.patch("tests.e2e.test_e2e_full_validation.time.sleep", side_effect=fake_sleep)
    mocker.patch("tests.e2e.test_e2e_full_validation.kubectl")
    mocker.patch("tests.e2e.test_e2e_full_validation.get_backup_schedule_phase", side_effect=fake_get_one_sec)

    with pytest.raises(Failed, match="did not become Enabled"):
        suite._ensure_bs_on_primary()
    assert clock[0] <= 120.0
    assert all(poll_time < 120.0 for poll_time, _timeout in one_sec_polls[1:])

    # Case 2: 11-second reads pass remaining budget (5.0s at t=115) as timeout so real reads cannot overrun 120s.
    clock[0] = 0.0
    eleven_sec_polls: list[tuple[float, float]] = []

    def fake_get_eleven_sec(_context, timeout=30):
        idx = len(eleven_sec_polls)
        eleven_sec_polls.append((clock[0], timeout))
        if idx > 0:
            clock[0] += min(11.0, timeout)
        return "Paused"

    mocker.patch("tests.e2e.test_e2e_full_validation.get_backup_schedule_phase", side_effect=fake_get_eleven_sec)

    with pytest.raises(Failed, match="did not become Enabled"):
        suite._ensure_bs_on_primary()
    assert clock[0] <= 120.0
    assert eleven_sec_polls[-1][0] == pytest.approx(115.0)
    assert eleven_sec_polls[-1][1] == pytest.approx(5.0)
    assert all(timeout <= 30.0 for _poll_time, timeout in eleven_sec_polls[1:])


@pytest.mark.parametrize("bad_value", ["", [], False, 0])
@pytest.mark.parametrize("field_name", ["status", "metadata"])
def test_cleanup_secondary_restore_rejects_falsy_malformed_fields_before_delete(mocker, field_name, bad_value):
    """Falsy non-dict status/metadata on any item must fail before deleting earlier failed Restores (#452)."""
    suite = _suite()
    full_validation_mod.TestFullValidation._secondary = "secondary-hub"

    payload = json.dumps(
        {
            "items": [
                {"metadata": {"name": "restore-failed"}, "status": {"phase": "Failed"}},
                {
                    "metadata": bad_value if field_name == "metadata" else {"name": "restore-other"},
                    "status": bad_value if field_name == "status" else {"phase": "Finished"},
                },
            ]
        }
    )
    kubectl_mock = mocker.patch(
        "tests.e2e.test_e2e_full_validation.kubectl",
        return_value=RunResult(0, payload, "", ["kubectl"]),
    )

    with pytest.raises(Failed, match="Invalid Restore inventory JSON"):
        suite._cleanup_secondary_restore()
    assert kubectl_mock.call_count == 1


@pytest.mark.parametrize(
    "bad_name",
    [
        None,
        "",
        "   ",
        123,
        ["restore-a"],
        "--all",
        "--help",
        "-A",
        "restore/other",
        " restore-a ",
        "restore-ok\n",
        "UPPER",
        "a" * 254,
    ],
)
def test_cleanup_secondary_restore_rejects_invalid_failed_restore_name_before_delete(mocker, bad_name):
    """Failed Restores with missing, blank, or invalid Kubernetes metadata.name must fail before any delete (#452)."""
    suite = _suite()
    full_validation_mod.TestFullValidation._secondary = "secondary-hub"

    payload = json.dumps(
        {
            "items": [
                {"metadata": {"name": "restore-failed-ok"}, "status": {"phase": "Failed"}},
                {"metadata": {"name": bad_name}, "status": {"phase": "FinishedWithErrors"}},
            ]
        }
    )
    kubectl_mock = mocker.patch(
        "tests.e2e.test_e2e_full_validation.kubectl",
        return_value=RunResult(0, payload, "", ["kubectl"]),
    )

    with pytest.raises(Failed, match="Invalid Restore inventory JSON"):
        suite._cleanup_secondary_restore()
    assert kubectl_mock.call_count == 1


@pytest.mark.parametrize(
    "metadata_obj",
    [
        {},
        {"name": None},
        {"name": ""},
        {"name": "--all"},
        {"name": "--help"},
        {"name": "-A"},
        {"name": "restore-ok\n"},
    ],
    ids=["omitted-name", "null-name", "empty-name", "flag-all", "flag-help", "flag-A", "trailing-newline"],
)
def test_cleanup_secondary_restore_rejects_invalid_name_on_non_failed_item_before_delete(mocker, metadata_obj):
    """Any item with missing, null, or invalid metadata.name must fail before deleting earlier failed Restores (#452)."""
    suite = _suite()
    full_validation_mod.TestFullValidation._secondary = "secondary-hub"

    payload = json.dumps(
        {
            "items": [
                {"metadata": {"name": "restore-failed-ok"}, "status": {"phase": "Failed"}},
                {"metadata": metadata_obj, "status": {"phase": "Finished"}},
            ]
        }
    )
    kubectl_mock = mocker.patch(
        "tests.e2e.test_e2e_full_validation.kubectl",
        return_value=RunResult(0, payload, "", ["kubectl"]),
    )

    with pytest.raises(Failed, match="Invalid Restore inventory JSON"):
        suite._cleanup_secondary_restore()
    assert kubectl_mock.call_count == 1


def test_cleanup_secondary_restore_accepts_long_single_label_k8s_names(mocker):
    """Valid 64- and 253-character single-label Kubernetes resource names on siblings must not block cleanup (#452)."""
    suite = _suite()
    full_validation_mod.TestFullValidation._secondary = "secondary-hub"
    calls = []
    name_64 = "a" * 64
    name_253 = "a" + "b" * 252

    def _fake_kubectl(_ctx, *args, **_kwargs):
        calls.append(args)
        if args[0] == "get":
            return RunResult(
                0,
                json.dumps(
                    {
                        "items": [
                            {"metadata": {"name": name_64}, "status": {"phase": "Finished"}},
                            {"metadata": {"name": name_253}, "status": {"phase": "Finished"}},
                            {"metadata": {"name": "restore-failed"}, "status": {"phase": "Failed"}},
                        ]
                    }
                ),
                "",
                ["kubectl"],
            )
        return RunResult(0, "", "", ["kubectl"])

    with patch("tests.e2e.test_e2e_full_validation.kubectl", side_effect=_fake_kubectl), patch(
        "tests.e2e.test_e2e_full_validation.time.sleep"
    ):
        suite._cleanup_secondary_restore()

    delete_calls = [c for c in calls if c[0] == "delete"]
    assert len(delete_calls) == 1
    assert delete_calls[0][-2:] == ("restore.cluster.open-cluster-management.io", "restore-failed")


def test_cleanup_secondary_restore_fails_when_delete_fails(mocker):
    """_cleanup_secondary_restore must fail explicitly if deleting a failed Restore returns non-zero (#452)."""
    suite = _suite()
    full_validation_mod.TestFullValidation._secondary = "secondary-hub"

    def _fake_kubectl(_ctx, *args, **_kwargs):
        if args[0] == "get":
            return RunResult(
                0,
                json.dumps({"items": [{"metadata": {"name": "restore-failed"}, "status": {"phase": "Failed"}}]}),
                "",
                ["kubectl"],
            )
        return RunResult(
            1,
            "",
            'Error from server (Forbidden): restores.cluster.open-cluster-management.io "restore-failed" is forbidden\n',
            ["kubectl"],
        )

    mocker.patch("tests.e2e.test_e2e_full_validation.kubectl", side_effect=_fake_kubectl)
    sleep_mock = mocker.patch("tests.e2e.test_e2e_full_validation.time.sleep")

    with pytest.raises(Failed, match="Failed to delete Restore 'restore-failed'"):
        suite._cleanup_secondary_restore()
    sleep_mock.assert_not_called()


def test_get_managed_cluster_count_excludes_local_cluster(mocker):
    """Only non-local ManagedClusters count toward spoke totals."""
    payload = {
        "items": [
            {"metadata": {"name": "local-cluster"}},
            {"metadata": {"name": "spoke-1"}},
            {"metadata": {"name": "spoke-2"}},
        ]
    }
    mock_kubectl = mocker.patch(
        "tests.e2e.full_validation_helpers.kubectl",
        return_value=RunResult(
            0,
            json.dumps(payload),
            "",
            ["kubectl", "--context", "hub-a", "get", "managedclusters", "-o", "json"],
        ),
    )

    assert get_managed_cluster_count("hub-a") == 2
    mock_kubectl.assert_called_once_with("hub-a", "get", "managedclusters", "-o", "json")


def test_get_managed_cluster_count_returns_zero_for_only_local_cluster(mocker):
    """A hub with only local-cluster has 0 spoke ManagedClusters."""
    payload = {"items": [{"metadata": {"name": "local-cluster"}}]}
    mocker.patch(
        "tests.e2e.full_validation_helpers.kubectl",
        return_value=RunResult(0, json.dumps(payload), "", []),
    )

    assert get_managed_cluster_count("hub-a") == 0


@pytest.mark.parametrize(
    "kubectl_result",
    [
        RunResult(1, "", "error: unauthorized", []),
        RunResult(0, "{invalid-json", "", []),
        RunResult(0, json.dumps(["not-a-dict"]), "", []),
        RunResult(0, json.dumps({"items": "not-a-list"}), "", []),
        RunResult(0, json.dumps({"items": []}), "", []),
    ],
)
def test_get_managed_cluster_count_handles_errors_and_malformed_json(mocker, kubectl_result):
    """kubectl failures, empty lists, and malformed payloads fail safely to 0."""
    mocker.patch("tests.e2e.full_validation_helpers.kubectl", return_value=kubectl_result)

    assert get_managed_cluster_count("hub-a") == 0


def test_assert_hub_is_primary_rejects_hub_with_only_local_cluster(mocker):
    """An enabled BackupSchedule plus only local-cluster must not qualify as primary."""
    mocker.patch("tests.e2e.full_validation_helpers.get_backup_schedule_phase", return_value="Enabled")
    mocker.patch(
        "tests.e2e.full_validation_helpers.kubectl",
        return_value=RunResult(
            0,
            json.dumps({"items": [{"metadata": {"name": "local-cluster"}}]}),
            "",
            [],
        ),
    )

    with pytest.raises(AssertionError, match="non-local ManagedClusters"):
        assert_hub_is_primary("hub-a")


def test_assert_hub_is_primary_passes_with_non_local_cluster(mocker):
    """An enabled BackupSchedule plus at least one spoke satisfies primary check."""
    mocker.patch("tests.e2e.full_validation_helpers.get_backup_schedule_phase", return_value="Enabled")
    mocker.patch(
        "tests.e2e.full_validation_helpers.kubectl",
        return_value=RunResult(
            0,
            json.dumps({"items": [{"metadata": {"name": "local-cluster"}}, {"metadata": {"name": "spoke-1"}}]}),
            "",
            [],
        ),
    )

    assert_hub_is_primary("hub-a")


def test_wait_and_assert_hub_is_primary_rejects_local_only_until_spoke_joins(mocker):
    """wait_and_assert_hub_is_primary does not treat local-cluster alone as readiness."""
    mocker.patch("tests.e2e.full_validation_helpers.get_backup_schedule_phase", return_value="Enabled")
    mocker.patch("tests.e2e.full_validation_helpers.time.sleep")
    mocker.patch("tests.e2e.full_validation_helpers.time.time", side_effect=[0, 1, 2, 10])
    mocker.patch(
        "tests.e2e.full_validation_helpers.get_managed_cluster_count",
        return_value=0,
    )

    with pytest.raises(Failed, match="non-local ManagedClusters: 0"):
        wait_and_assert_hub_is_primary("hub-a", timeout=5, poll=1)

    mocker.patch(
        "tests.e2e.full_validation_helpers.time.time",
        side_effect=[0, 1, 2, 10],
    )
    mocker.patch(
        "tests.e2e.full_validation_helpers.get_managed_cluster_count",
        side_effect=[0, 1],
    )
    wait_and_assert_hub_is_primary("hub-a", timeout=5, poll=1)
