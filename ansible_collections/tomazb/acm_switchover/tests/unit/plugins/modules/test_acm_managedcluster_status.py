"""Tests for the acm_managedcluster_status collection module."""

import pytest

from ansible_collections.tomazb.acm_switchover.plugins.modules.acm_managedcluster_status import (
    summarize_cluster,
)


def test_summarize_cluster_detects_joined_and_available():
    summary = summarize_cluster(
        {
            "metadata": {"name": "cluster-a"},
            "status": {
                "conditions": [
                    {"type": "ManagedClusterConditionAvailable", "status": "True"},
                    {"type": "ManagedClusterJoined", "status": "True"},
                ]
            },
        }
    )
    assert summary["name"] == "cluster-a"
    assert summary["joined"] is True
    assert summary["available"] is True


@pytest.mark.parametrize(
    ("cluster", "expected_name"),
    [
        ({"metadata": {"name": "cluster-a"}, "status": None}, "cluster-a"),
        ({"metadata": {"name": "cluster-a"}, "status": {"conditions": None}}, "cluster-a"),
        ({"metadata": {"name": "cluster-a"}}, "cluster-a"),
        ({"metadata": None, "status": {"conditions": None}}, "unknown"),
        ({"metadata": {"name": None}, "status": {"conditions": ["invalid"]}}, "unknown"),
        ({}, "unknown"),
        ({"metadata": {"name": "cluster-a"}, "status": "not-a-dict"}, "cluster-a"),
        ({"metadata": {"name": "cluster-a"}, "status": {"conditions": "not-a-list"}}, "cluster-a"),
    ],
)
def test_summarize_cluster_handles_null_and_missing_fields(cluster, expected_name):
    summary = summarize_cluster(cluster)
    assert summary == {
        "name": expected_name,
        "joined": False,
        "available": False,
    }


def test_summarize_cluster_ignores_non_dict_condition_items():
    summary = summarize_cluster(
        {
            "metadata": {"name": "cluster-a"},
            "status": {
                "conditions": [
                    None,
                    "malformed",
                    {"type": "ManagedClusterConditionAvailable", "status": "False"},
                    {"type": "ManagedClusterJoined", "status": "True"},
                ]
            },
        }
    )
    assert summary == {
        "name": "cluster-a",
        "joined": True,
        "available": False,
    }
