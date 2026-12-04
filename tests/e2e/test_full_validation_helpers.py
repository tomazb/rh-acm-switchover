"""Fast tests for full-validation helper failure handling."""

import json

import pytest
from _pytest.outcomes import Failed

from tests.e2e.full_validation_helpers import (
    RunResult,
    assert_hub_is_primary,
    get_argocd_apps,
    get_managed_cluster_count,
    wait_and_assert_hub_is_primary,
)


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
