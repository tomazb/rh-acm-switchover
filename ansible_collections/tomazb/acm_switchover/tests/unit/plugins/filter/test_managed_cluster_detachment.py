# SPDX-License-Identifier: MIT
"""#629: the per-delete ManagedCluster detachment filters."""

from __future__ import annotations

import pytest
from ansible.errors import AnsibleFilterError

from ansible_collections.tomazb.acm_switchover.plugins.filter.managed_cluster_detachment import (
    FilterModule,
    acm_mc_delete_refusal,
    acm_mc_detachment_state,
)


def _mc(available, *, deleting=False):
    item: dict = {"metadata": {"name": "spoke-a", "uid": "u"}}
    if deleting:
        item["metadata"]["deletionTimestamp"] = "2026-12-08T10:00:00Z"
    if available is not None:
        item["status"] = {"conditions": [{"type": "ManagedClusterConditionAvailable", "status": available}]}
    return item


@pytest.mark.parametrize(
    "item, state",
    [
        (_mc("Unknown"), "detached"),
        (_mc("True", deleting=True), "deleting"),
        (_mc("True"), "connected_true"),
        (_mc("False"), "connected_false"),
        (_mc(None), "never_joined"),
        (_mc("maybe"), "unverifiable"),
        ({"metadata": {"name": "spoke-a"}, "status": {"conditions": "bad"}}, "unverifiable"),
        ("not-a-mapping", "unverifiable"),
        (None, "unverifiable"),
    ],
)
def test_the_per_delete_state(item, state):
    assert acm_mc_detachment_state(item) == state


@pytest.mark.parametrize("state", ["connected_true", "connected_false", "never_joined", "unverifiable"])
def test_the_refusal_names_the_cluster_and_the_hub_and_stops_the_family(state):
    message = acm_mc_delete_refusal(state, "spoke-a", "old-hub", "https://api.old.example:6443")

    assert message.startswith(
        "Delete of ManagedCluster spoke-a refused on hub context 'old-hub' (API server https://api.old.example:6443)"
    )
    assert "deleted no further ManagedCluster" in message


@pytest.mark.parametrize("name", ["", None, 3])
def test_the_refusal_requires_a_name(name):
    with pytest.raises(AnsibleFilterError):
        acm_mc_delete_refusal("connected_true", name, "old-hub", None)


def test_both_filters_are_registered():
    assert set(FilterModule().filters()) == {"acm_mc_detachment_state", "acm_mc_delete_refusal"}
