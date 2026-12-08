# SPDX-License-Identifier: MIT
"""#629 runtime: the real decommission role refuses unless every ManagedCluster is detached.

Drives ``ansible-playbook`` against the fake hub API through the role harness. Each
refusal must issue zero DELETE requests of any kind and no MultiClusterObservability
request at all, and publish the refusal in ``acm_switchover_decommission_result``.
"""

from __future__ import annotations

import pytest
from test_decommission_role_contracts import _managed_cluster_object, run_decommission_role

_MODULE = "tomazb.acm_switchover.acm_managed_cluster_detachment"
_GATE_TASK = "Judge whether the ManagedClusters this decommission would delete are detached"
_HUB = "hub context 'primary-hub' (API server http://127.0.0.1:"
_MC_KEY = "cluster.open-cluster-management.io/v1/ManagedCluster//{name}"
#: The harness's ManagedCluster inventory knob changes how many clusters exist; each
#: refusal row still has an MCO and an MCH that a missing gate would delete.
_EVERYTHING_PRESENT = {"mco_present": True, "mch_present": True}


def _mc(name, available=None, **kwargs):
    return _managed_cluster_object(name, available=available, **kwargs)


def _gate_results(result):
    """The inventory gate's results; the per-delete check uses the same module by name."""
    return [
        task["result"]
        for task in result["tasks"]
        if task["module"] == _MODULE and task["name"] == _GATE_TASK and not task["skipped"]
    ]


def _deleted(result, plural):
    return [call["path"].rsplit("/", 1)[-1] for call in result["delete_calls"] if f"/{plural}/" in call["path"]]


def _managed_cluster_lists(result):
    return [
        request
        for request in result["requests"]
        if request["method"] == "GET" and request["path"].rstrip("/").endswith("/managedclusters")
    ]


def _failed_messages(result):
    return " ".join(str(task.get("result", {}).get("msg", "")) for task in result["tasks"] if task.get("failed"))


def _assert_refused_before_any_delete(result, reason):
    summary = result["acm_switchover_decommission_result"]
    assert result["returncode"] != 0
    assert result["delete_calls"] == []
    assert not [r for r in result["requests"] if "multiclusterobservabilities" in r["path"]]
    assert summary["status"] == "fail"
    assert summary["changed"] is False
    assert summary["refusal"]["reason"] == reason
    assert not {"completed", "failed"} & set(summary["substeps"].values())
    assert summary["refusal"]["message"] in _failed_messages(result)
    return summary["refusal"]


# ---------------------------------------------------------------- refusal before any delete


@pytest.mark.parametrize(
    "available, state, text",
    [
        ("True", "connected_true", "Available=True, still connected to this hub: spoke-a"),
        ("False", "connected_false", "Available=False, its agent still reports to this hub: spoke-a"),
        ("", "never_joined", "no Available condition, never joined this hub (remove these by hand): spoke-a"),
    ],
    ids=["available-true", "available-false", "no-condition"],
)
def test_the_role_refuses_a_cluster_that_is_not_unknown_before_observability(available, state, text):
    result = run_decommission_role(
        managed_cluster_objects=[_mc("local-cluster"), _mc("spoke-a", available), _mc("spoke-b")],
        **_EVERYTHING_PRESENT,
    )

    refusal = _assert_refused_before_any_delete(result, "managed_clusters_not_detached")
    assert refusal["clusters"] == [{"name": "spoke-a", "state": state}, {"name": "spoke-b", "state": "detached"}]
    message = refusal["message"]
    assert message.startswith(f"Decommission refused on {_HUB}")
    assert "Nothing was deleted" in message and "Step 14.3" in message
    assert text in message
    assert "harness" not in message.lower() and "token" not in message.lower()


def test_an_unreadable_inventory_refuses_before_any_delete():
    result = run_decommission_role(managed_cluster_list_statuses=[500], **_EVERYTHING_PRESENT)

    refusal = _assert_refused_before_any_delete(result, "managed_cluster_inventory_unverifiable")
    assert "The ManagedCluster inventory could not be read or is malformed" in refusal["message"]
    assert refusal["clusters"] == []


def test_the_standalone_playbook_refuses_and_reads_once():
    result = run_decommission_role(
        standalone_playbook=True,
        managed_cluster_list_sequence=[[_mc("spoke-a", "True")], [_mc("spoke-a")]],
        **_EVERYTHING_PRESENT,
    )

    _assert_refused_before_any_delete(result, "managed_clusters_not_detached")
    (gate,) = _gate_results(result)
    assert gate["waited"] is False
    assert len(_managed_cluster_lists(result)) == 1


@pytest.mark.parametrize(
    "options",
    [{"check_mode": True}, {"execution_mode": "dry_run"}],
    ids=["check-mode", "dry-run"],
)
def test_a_preview_refuses_too(options):
    result = run_decommission_role(managed_cluster_objects=[_mc("spoke-a", "True")], **_EVERYTHING_PRESENT, **options)
    _assert_refused_before_any_delete(result, "managed_clusters_not_detached")


# ------------------------------------------------------------------------------------ passes


def test_unknown_deleting_and_local_cluster_true_proceed():
    result = run_decommission_role(
        managed_cluster_objects=[
            _mc("local-cluster", "True"),
            _mc("spoke-a"),
            _mc("spoke-b", "True", deleting=True),
        ],
        observability_outcome="precondition_noop",
        multiclusterhub_outcome="precondition_noop",
    )

    summary = result["acm_switchover_decommission_result"]
    assert result["returncode"] == 0
    assert summary["status"] == "pass"
    assert summary["refusal"] == {}
    (gate,) = _gate_results(result)
    assert gate["clusters"] == [{"name": "spoke-a", "state": "detached"}, {"name": "spoke-b", "state": "deleting"}]
    assert gate["counts_text"] == (
        "2 ManagedCluster(s) judged (local-cluster excluded): 1 Available=Unknown, 1 already deleting"
    )
    assert gate["hub"]["context"] == "primary-hub"
    assert gate["hub"]["api_server"].startswith("http://127.0.0.1:")
    deleted = sorted(call["path"].rsplit("/", 1)[-1] for call in result["delete_calls"])
    assert deleted == ["spoke-a", "spoke-b"]
    # H2: each DELETE is bound to the UID and the resourceVersion of the judged read.
    for call in result["delete_calls"]:
        name = call["path"].rsplit("/", 1)[-1]
        assert call["expected_uid"] == f"mc-uid-{name}"
        assert call["expected_resource_version"] == "1"


# ---------------------------------------------------------------------- the integrated wait


def test_the_integrated_path_waits_and_proceeds_once_the_cluster_is_unknown():
    result = run_decommission_role(
        integrated_finalization=True,
        managed_cluster_list_sequence=[
            [_mc("local-cluster"), _mc("spoke-a", "True", lease_duration_seconds=1)],
            [_mc("local-cluster"), _mc("spoke-a", "True", lease_duration_seconds=1)],
            [_mc("local-cluster"), _mc("spoke-a", lease_duration_seconds=1)],
        ],
        extra_vars_overrides={"_acm_decommission_detach_poll_interval": 0.2},
    )

    assert result["returncode"] == 0
    (gate,) = _gate_results(result)
    assert gate["waited"] is True and gate["passed"] is True
    assert len(gate["progress"]) == 2
    assert result["acm_switchover_decommission_result"]["status"] == "pass"
    assert any(call["path"].endswith("/managedclusters/spoke-a") for call in result["delete_calls"])


def test_an_unreadable_read_during_the_integrated_wait_refuses_at_once():
    result = run_decommission_role(
        integrated_finalization=True,
        managed_cluster_objects=[_mc("local-cluster"), _mc("spoke-a", "True")],
        managed_cluster_list_statuses=[200, 500],
        extra_vars_overrides={"_acm_decommission_detach_poll_interval": 0.2},
        **_EVERYTHING_PRESENT,
    )

    _assert_refused_before_any_delete(result, "managed_cluster_inventory_unverifiable")
    assert result["facts"].get("_old_hub_decommission_completed") is not True


def test_an_unreadable_first_read_on_the_integrated_path_never_waits():
    result = run_decommission_role(
        integrated_finalization=True,
        managed_cluster_list_statuses=[500],
        **_EVERYTHING_PRESENT,
    )

    _assert_refused_before_any_delete(result, "managed_cluster_inventory_unverifiable")
    (gate,) = _gate_results(result)
    assert gate["waited"] is False


# ------------------------------------------------------------------- the per-delete check


@pytest.mark.parametrize(
    "now, state",
    [
        (_mc("spoke-b", "True"), "connected_true"),
        (_mc("spoke-b", "False"), "connected_false"),
        (_mc("spoke-b", ""), "never_joined"),
    ],
    ids=["became-true", "became-false", "lost-its-condition"],
)
def test_a_cluster_that_reconnects_after_the_gate_stops_the_managed_cluster_substep(now, state):
    result = run_decommission_role(
        managed_clusters=["spoke-a", "spoke-b", "spoke-c"],
        managed_cluster_named_overrides={"spoke-b": now},
        observability_outcome="precondition_noop",
        mch_present=True,
    )

    summary = result["acm_switchover_decommission_result"]
    assert result["returncode"] != 0
    deleted = [call["path"].rsplit("/", 1)[-1] for call in result["delete_calls"]]
    assert deleted == ["spoke-a"], "spoke-b is refused, and neither spoke-c nor the MCH is deleted"
    assert not [r for r in result["requests"] if r["path"].endswith("/managedclusters/spoke-c")]
    assert summary["status"] == "fail"
    assert summary["substeps"]["managed_clusters"] == "failed"
    assert "multiclusterhub" not in summary["substeps"]
    assert summary["changed"] is True, "spoke-a's accepted delete is still reported"
    refusal = summary["refusal"]
    assert refusal["reason"] == "managed_cluster_no_longer_detached"
    assert refusal["clusters"] == [{"name": "spoke-b", "state": state}]
    assert refusal["message"].startswith(f"Delete of ManagedCluster spoke-b refused on {_HUB}")
    assert "deleted no further ManagedCluster" in refusal["message"]
    records = result["checkpoint"]["operational_data"].get("decommission_teardown_records", {})
    assert _MC_KEY.format(name="spoke-b") not in records, "refused before any durable write"


# -------------------------------------------------- variables cannot defeat a refusal (H1)

#: Outcome-only probes: whatever later refuses these names earlier, the run must still
#: delete no Observability, no ManagedCluster that is not Unknown and no MultiClusterHub,
#: and the ManagedCluster family must stop.
_FORGED_PASS = {
    "passed": True,
    "reason": "",
    "message": "",
    "clusters": [],
    "hub_text": "forged",
    "counts_text": "forged",
}


def _assert_probe_outcome(result, *, not_unknown, never_reached=()):
    assert result["returncode"] != 0
    assert _deleted(result, "multiclusterobservabilities") == []
    assert _deleted(result, "multiclusterhubs") == []
    managed_clusters = _deleted(result, "managedclusters")
    assert not set(not_unknown) & set(managed_clusters), managed_clusters
    assert not set(never_reached) & set(managed_clusters), "the ManagedCluster family stopped"
    assert result["acm_switchover_decommission_result"]["status"] == "fail"


@pytest.mark.parametrize(
    "extra_vars",
    [{"_acm_mc_detachment": _FORGED_PASS}, {"acm_switchover_mc_detachment": _FORGED_PASS}],
    ids=["gate-register", "round-1-register-name"],
)
def test_a_forged_gate_result_cannot_pass_a_connected_cluster(extra_vars):
    result = run_decommission_role(
        managed_cluster_objects=[_mc("local-cluster"), _mc("spoke-a", "True"), _mc("spoke-b")],
        extra_vars_overrides=extra_vars,
        **_EVERYTHING_PRESENT,
    )

    _assert_probe_outcome(result, not_unknown=["spoke-a"], never_reached=["spoke-b"])


@pytest.mark.parametrize(
    "extra_vars",
    [{"_acm_mc_target_detachment_state": "detached"}, {"_acm_mc_not_detached_refusal": {}}],
    ids=["per-delete-state", "per-delete-refusal"],
)
def test_a_forged_per_delete_variable_cannot_pass_a_reconnected_cluster(extra_vars):
    result = run_decommission_role(
        managed_clusters=["spoke-a", "spoke-b", "spoke-c"],
        managed_cluster_named_overrides={"spoke-b": _mc("spoke-b", "True")},
        observability_outcome="precondition_noop",
        mch_present=True,
        extra_vars_overrides=extra_vars,
    )

    _assert_probe_outcome(result, not_unknown=["spoke-b"], never_reached=["spoke-c"])


# ------------------------------------------- the DELETE is bound to the judged object (H2)


def test_a_conflict_whose_re_read_shows_true_refuses_without_a_second_delete():
    result = run_decommission_role(
        managed_clusters=["spoke-a", "spoke-b", "spoke-c"],
        managed_cluster_delete_races={"spoke-b": [_resource_version(_mc("spoke-b", "True"), "2")]},
        observability_outcome="precondition_noop",
        mch_present=True,
    )

    summary = result["acm_switchover_decommission_result"]
    assert result["returncode"] != 0
    spoke_b = [call for call in result["delete_calls"] if call["path"].endswith("/managedclusters/spoke-b")]
    assert [call["expected_resource_version"] for call in spoke_b] == ["1"], "no second DELETE"
    assert _deleted(result, "managedclusters") == ["spoke-a", "spoke-b"]
    assert "spoke-c" not in _deleted(result, "managedclusters")
    assert _deleted(result, "multiclusterhubs") == []
    assert summary["refusal"]["reason"] == "managed_cluster_no_longer_detached"
    assert summary["refusal"]["clusters"] == [{"name": "spoke-b", "state": "connected_true"}]


def test_a_conflict_whose_re_read_is_still_unknown_retries_with_the_new_version():
    result = run_decommission_role(
        managed_clusters=["spoke-a", "spoke-b"],
        managed_cluster_delete_races={"spoke-b": [_resource_version(_mc("spoke-b"), "2")]},
        observability_outcome="precondition_noop",
        multiclusterhub_outcome="precondition_noop",
    )

    assert result["returncode"] == 0
    spoke_b = [call for call in result["delete_calls"] if call["path"].endswith("/managedclusters/spoke-b")]
    assert [call["expected_resource_version"] for call in spoke_b] == ["1", "2"]
    assert result["acm_switchover_decommission_result"]["status"] == "pass"


def _resource_version(item, resource_version):
    item["metadata"]["resourceVersion"] = resource_version
    return item


# --------------------------------------------------------------- resume and survivors (L1, L4)


def test_a_resumed_delete_started_record_with_the_same_uid_is_refused_while_available():
    result = run_decommission_role(
        managed_clusters=["spoke-a", "spoke-b", "spoke-c"],
        managed_cluster_named_overrides={"spoke-b": _mc("spoke-b", "True")},
        managed_cluster_teardown_records={
            _MC_KEY.format(name="spoke-b"): {"expected_uid": "mc-uid-spoke-b", "phase": "delete_started"}
        },
        observability_outcome="precondition_noop",
        mch_present=True,
    )

    summary = result["acm_switchover_decommission_result"]
    assert result["returncode"] != 0
    assert _deleted(result, "managedclusters") == ["spoke-a"]
    assert _deleted(result, "multiclusterhubs") == []
    assert summary["refusal"]["reason"] == "managed_cluster_no_longer_detached"
    assert summary["refusal"]["clusters"] == [{"name": "spoke-b", "state": "connected_true"}]


def test_a_refusal_after_an_earlier_survivor_names_that_survivor():
    result = run_decommission_role(
        managed_clusters=["spoke-a", "spoke-b", "spoke-c"],
        managed_cluster_named_overrides={"spoke-b": _mc("spoke-b", "True")},
        managed_cluster_teardown_records={
            _MC_KEY.format(name="spoke-a"): {"expected_uid": "not-the-live-uid", "phase": "delete_started"}
        },
        observability_outcome="precondition_noop",
        mch_present=True,
    )

    assert result["returncode"] != 0
    assert _deleted(result, "managedclusters") == []
    messages = _failed_messages(result)
    assert "ManagedClusters that already failed earlier in this step and remain on the hub: spoke-a." in messages
    refusal = result["acm_switchover_decommission_result"]["refusal"]
    assert refusal["reason"] == "managed_cluster_no_longer_detached"


# ------------------------------------------------------------- check mode never waits (M2)


def test_the_integrated_path_under_check_mode_reads_once_and_never_waits():
    result = run_decommission_role(
        integrated_finalization=True,
        check_mode=True,
        managed_cluster_list_sequence=[
            [_mc("local-cluster"), _mc("spoke-a", "True", lease_duration_seconds=1)],
            [_mc("local-cluster"), _mc("spoke-a", lease_duration_seconds=1)],
        ],
        extra_vars_overrides={"_acm_decommission_detach_poll_interval": 0.2},
        **_EVERYTHING_PRESENT,
    )

    _assert_refused_before_any_delete(result, "managed_clusters_not_detached")
    (gate,) = _gate_results(result)
    assert gate["waited"] is False
    assert len(_managed_cluster_lists(result)) == 1


# ---------------------------------------------------------- an unserved kind (M5)


def test_an_unserved_kind_without_records_refuses_before_observability():
    result = run_decommission_role(managed_cluster_kind_served=False, managed_cluster_objects=[], **_EVERYTHING_PRESENT)

    refusal = _assert_refused_before_any_delete(result, "managed_cluster_inventory_unverifiable")
    assert refusal["clusters"] == []


def test_an_unserved_kind_with_a_record_passes_the_gate():
    result = run_decommission_role(
        managed_cluster_kind_served=False,
        managed_cluster_objects=[],
        managed_cluster_teardown_records={
            _MC_KEY.format(name="spoke-a"): {"expected_uid": "mc-uid-spoke-a", "phase": "delete_started"}
        },
        observability_outcome="precondition_noop",
        multiclusterhub_outcome="precondition_noop",
    )

    (gate,) = _gate_results(result)
    assert gate["passed"] is True
    assert result["acm_switchover_decommission_result"]["refusal"] == {}
