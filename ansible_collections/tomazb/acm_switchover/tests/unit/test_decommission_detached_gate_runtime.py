# SPDX-License-Identifier: MIT
"""#629 runtime: the real decommission role refuses unless every ManagedCluster is detached.

Drives ``ansible-playbook`` against the fake hub API through the role harness. Each
refusal must issue zero DELETE requests of any kind and no MultiClusterObservability
request at all, and publish the refusal in ``acm_switchover_decommission_result``.
"""

from __future__ import annotations

import shutil

import pytest
from test_decommission_role_contracts import ROLES_DIR, _managed_cluster_object, run_decommission_role

_MODULE = "tomazb.acm_switchover.acm_managed_cluster_detachment"
_GATE_TASK = "Judge whether the ManagedClusters this decommission would delete are detached"
_PRE_WAIT_TASK = "Wait read-only for the old hub to mark its ManagedClusters Unknown"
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
        (
            "",
            "never_joined",
            "no ManagedClusterConditionAvailable condition, so this hub cannot show them detached "
            "(before removing one by hand, confirm on that cluster that its klusterlet no longer "
            "reports to this hub): spoke-a",
        ),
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


#: What an earlier decommission in the same play leaves behind when every substep changed.
_EARLIER_INVOCATION_CHANGED = {
    "acm_switchover_mco_delete": {"changed": True, "would_change": True},
    "_acm_mco_changed": True,
    "_acm_mco_would_change": True,
    "_acm_mc_changed": True,
    "_acm_mc_would_change": True,
    "_acm_mch_changed": True,
    "_acm_mch_would_change": True,
}


def test_a_gate_refusal_never_publishes_change_flags_from_an_earlier_invocation():
    result = run_decommission_role(
        managed_cluster_objects=[_mc("spoke-a", "True")],
        earlier_invocation_facts=_EARLIER_INVOCATION_CHANGED,
        **_EVERYTHING_PRESENT,
    )

    _assert_refused_before_any_delete(result, "managed_clusters_not_detached")
    summary = result["acm_switchover_decommission_result"]
    assert summary["changed"] is False
    assert summary["would_change"] is False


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


# ------------------------------------------------------ the integrated read-only pre-wait
#
# P1: the integrated switchover waits for the old hub to mark its ManagedClusters Unknown
# BEFORE its fresh old-hub evidence check, so the evidence stays immediately before the
# decommission (R4-04). The pre-wait decides nothing: the decommission's own detached check
# reads once afterwards and decides. The decommission role itself never waits.

_POLL_FAST = {"_acm_old_hub_detach_poll_interval": 0.2}
_EVIDENCE_TASK = "Require the migration evidence before an old-hub action"


def _pre_wait_results(result):
    return [
        task["result"]
        for task in result["tasks"]
        if task["module"] == _MODULE and task["name"] == _PRE_WAIT_TASK and not task["skipped"]
    ]


def _first_index(result, name):
    return next(index for index, task in enumerate(result["tasks"]) if task["name"] == name and not task["skipped"])


def _collection_copy(tmp_path, edits):
    """A private collection copy with ``{relative path: (old, new)}`` applied once each.

    Only the copy changes, never the shipped collection, so concurrent workers never see it.
    """
    collection = ROLES_DIR.parent
    root = tmp_path / "collection-root"
    collection_copy = root / "ansible_collections" / "tomazb" / "acm_switchover"
    shutil.copytree(collection, collection_copy, ignore=shutil.ignore_patterns("tests", "__pycache__"))
    for relative, (old, new) in edits.items():
        path = collection_copy / relative
        text = path.read_text(encoding="utf-8")
        assert text.count(old) == 1, (relative, old)
        path.write_text(text.replace(old, new), encoding="utf-8")
    return root


def test_the_integrated_path_waits_then_proves_the_evidence_then_decides():
    result = run_decommission_role(
        integrated_finalization=True,
        managed_cluster_list_sequence=[
            [_mc("local-cluster"), _mc("spoke-a", "True", lease_duration_seconds=1)],
            [_mc("local-cluster"), _mc("spoke-a", "True", lease_duration_seconds=1)],
            [_mc("local-cluster"), _mc("spoke-a", lease_duration_seconds=1)],
        ],
        internal_vars=_POLL_FAST,
    )

    assert result["returncode"] == 0
    (pre_wait,) = _pre_wait_results(result)
    assert pre_wait["waited"] is True and pre_wait["passed"] is True
    assert len(pre_wait["progress"]) == 2
    (gate,) = _gate_results(result)
    assert gate["waited"] is False and gate["passed"] is True
    # The wait, then the fresh evidence check, then the gate, which comes before every delete.
    assert (
        _first_index(result, _PRE_WAIT_TASK) < _first_index(result, _EVIDENCE_TASK) < _first_index(result, _GATE_TASK)
    )
    # Three reads while waiting, the gate's one, then the ManagedCluster family's own.
    assert len(_managed_cluster_lists(result)) >= 4
    assert result["acm_switchover_decommission_result"]["status"] == "pass"
    assert any(call["path"].endswith("/managedclusters/spoke-a") for call in result["delete_calls"])


@pytest.mark.parametrize(
    "restore",
    [
        {"destination_restore_at_locator": True},
        # The locator is empty when the wait starts; the Restore appears while the old hub
        # serves the wait's second read, so only an evidence read after the wait sees it.
        {"destination_restore_appears_on_managed_cluster_list": 2},
    ],
    ids=["present-before-the-wait", "appears-during-the-wait"],
)
def test_a_restore_at_the_locator_after_the_cleanup_stops_before_any_delete(restore):
    result = run_decommission_role(
        integrated_finalization=True,
        **restore,
        managed_cluster_list_sequence=[
            [_mc("local-cluster"), _mc("spoke-a", "True", lease_duration_seconds=1)],
            [_mc("local-cluster"), _mc("spoke-a", lease_duration_seconds=1)],
        ],
        internal_vars=_POLL_FAST,
        **_EVERYTHING_PRESENT,
    )

    assert result["returncode"] != 0
    (pre_wait,) = _pre_wait_results(result)
    assert pre_wait["waited"] is True
    assert any(task["failed"] and task["name"] == _EVIDENCE_TASK for task in result["tasks"])
    assert result["delete_calls"] == []
    assert not [r for r in result["requests"] if "multiclusterobservabilities" in r["path"]]
    assert _gate_results(result) == []
    assert result["facts"].get("_old_hub_decommission_completed") is not True


def test_a_pre_wait_that_reaches_its_bound_ends_in_the_gates_recorded_refusal(tmp_path):
    # The copy drops the bound's 60 s margin, so a 1 s lease gives a 5 s bound.
    root = _collection_copy(
        tmp_path,
        {
            "plugins/module_utils/managed_cluster_detachment.py": (
                "WAIT_MARGIN_SECONDS = 60\n",
                "WAIT_MARGIN_SECONDS = 0\n",
            )
        },
    )
    result = run_decommission_role(
        integrated_finalization=True,
        collection_root=root,
        managed_cluster_objects=[_mc("local-cluster"), _mc("spoke-a", "True", lease_duration_seconds=1)],
        internal_vars={"_acm_old_hub_detach_poll_interval": 1},
        **_EVERYTHING_PRESENT,
    )

    (pre_wait,) = _pre_wait_results(result)
    assert pre_wait["waited"] is True and pre_wait["passed"] is False
    assert pre_wait["wait_bound_seconds"] == 5
    assert "within 5 s" in pre_wait["message"]
    assert not any(task["failed"] and task["name"] == _EVIDENCE_TASK for task in result["tasks"])
    refusal = _assert_refused_before_any_delete(result, "managed_clusters_not_detached")
    assert refusal["clusters"] == [{"name": "spoke-a", "state": "connected_true"}]
    # The gate's own single read refuses, with the ordinary text: it did not wait.
    (gate,) = _gate_results(result)
    assert gate["waited"] is False
    assert "within" not in refusal["message"]
    assert result["facts"].get("_old_hub_decommission_completed") is not True


@pytest.mark.parametrize(
    "statuses, outcome",
    [([200, 500], "pass"), ([200, 500, 500], "managed_cluster_inventory_unverifiable")],
    ids=["gate-read-ok", "gate-read-unreadable"],
)
def test_an_unreadable_read_stops_the_pre_wait_at_once_and_the_gate_decides(statuses, outcome):
    result = run_decommission_role(
        integrated_finalization=True,
        # A failed read serves no inventory, so the gate's read sees the second one.
        managed_cluster_list_sequence=[
            [_mc("local-cluster"), _mc("spoke-a", "True")],
            [_mc("local-cluster"), _mc("spoke-a")],
        ],
        managed_cluster_list_statuses=statuses,
        internal_vars=_POLL_FAST,
        **({} if outcome == "pass" else _EVERYTHING_PRESENT),
    )

    (pre_wait,) = _pre_wait_results(result)
    assert pre_wait["waited"] is True and pre_wait["passed"] is False
    assert pre_wait["reason"] == "managed_cluster_inventory_unverifiable"
    if outcome == "pass":
        assert result["returncode"] == 0
        assert result["acm_switchover_decommission_result"]["status"] == "pass"
        assert any(call["path"].endswith("/managedclusters/spoke-a") for call in result["delete_calls"])
    else:
        _assert_refused_before_any_delete(result, outcome)


def test_an_unreadable_first_read_never_waits_and_the_gate_decides():
    result = run_decommission_role(
        integrated_finalization=True,
        managed_cluster_list_statuses=[500, 500],
        internal_vars=_POLL_FAST,
        **_EVERYTHING_PRESENT,
    )

    (pre_wait,) = _pre_wait_results(result)
    assert pre_wait["waited"] is False
    _assert_refused_before_any_delete(result, "managed_cluster_inventory_unverifiable")
    (gate,) = _gate_results(result)
    assert gate["waited"] is False


def test_the_standalone_role_never_runs_the_pre_wait():
    result = run_decommission_role(
        managed_cluster_list_sequence=[[_mc("spoke-a", "True")], [_mc("spoke-a")]],
        **_EVERYTHING_PRESENT,
    )

    assert _pre_wait_results(result) == []
    _assert_refused_before_any_delete(result, "managed_clusters_not_detached")
    assert len(_managed_cluster_lists(result)) == 1


# ------------------------------------------------- an unexpected per-delete failure (P2)


def test_an_unexpected_error_in_the_per_delete_check_stops_the_managed_cluster_step(tmp_path):
    # The copy's module raises in its per-delete check for spoke-a only, so a rescue that
    # counted it as a survivor and went on would still reach spoke-b and DELETE it.
    root = _collection_copy(
        tmp_path,
        {
            "plugins/modules/acm_managed_cluster_detachment.py": (
                '    result = _base_result(context, api_server)\n    result.update(cluster=name, state="")\n',
                '    if name == "spoke-a":\n'
                '        raise RuntimeError("injected per-delete fault for spoke-a")\n'
                '    result = _base_result(context, api_server)\n    result.update(cluster=name, state="")\n',
            )
        },
    )
    result = run_decommission_role(
        managed_clusters=["spoke-a", "spoke-b"],
        observability_outcome="precondition_noop",
        multiclusterhub_outcome="precondition_noop",
        collection_root=root,
    )

    assert result["returncode"] != 0
    failed = [task["result"] for task in result["tasks"] if task["failed"] and task["module"] == _MODULE]
    assert [entry.get("reason") for entry in failed] == ["unexpected_error"]
    assert "injected" not in repr(failed)
    assert _deleted(result, "managedclusters") == []
    ran = [task["name"] for task in result["tasks"] if not task["skipped"]]
    assert "Propagate unexpected ManagedCluster teardown failures" in ran
    assert "Record this ManagedCluster as a survivor" not in ran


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


def test_a_forged_gate_result_cannot_pass_a_connected_cluster():
    """Under the register name of round 1, which no task reads any more and the collection accepts."""
    result = run_decommission_role(
        managed_cluster_objects=[_mc("local-cluster"), _mc("spoke-a", "True"), _mc("spoke-b")],
        extra_vars_overrides={"acm_switchover_mc_detachment": _FORGED_PASS},
        **_EVERYTHING_PRESENT,
    )

    _assert_probe_outcome(result, not_unknown=["spoke-a"], never_reached=["spoke-b"])


@pytest.mark.parametrize(
    "extra_vars",
    [
        {"_acm_mc_detachment": _FORGED_PASS},
        {"_acm_mc_target_detachment_state": "detached"},
        {"_acm_mc_not_detached_refusal": {}},
    ],
    ids=["gate-register", "per-delete-state", "per-delete-refusal"],
)
def test_a_forged_detachment_variable_is_refused_by_name_before_any_delete(extra_vars):
    """#517: an extra var outranks the register or fact these checks write, so its name is refused."""
    result = run_decommission_role(
        managed_cluster_objects=[_mc("local-cluster"), _mc("spoke-a", "True"), _mc("spoke-b")],
        extra_vars_overrides=extra_vars,
        **_EVERYTHING_PRESENT,
    )

    assert result["returncode"] != 0
    refused = [task for task in result["tasks"] if task["failed"]][0]
    assert refused["result"].get("acm_switchover_policy_refusal") == "ACM517_RESERVED_EXTRA_VARS", refused
    assert next(iter(extra_vars)) in refused["result"]["msg"]
    assert result["delete_calls"] == []
    assert result["acm_switchover_decommission_result"].get("status") != "pass"
    assert result["checkpoint_file"]["text_after"] == result["checkpoint_file"]["text_before"]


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


def test_the_integrated_path_under_check_mode_skips_the_pre_wait_and_reads_once():
    result = run_decommission_role(
        integrated_finalization=True,
        check_mode=True,
        managed_cluster_list_sequence=[
            [_mc("local-cluster"), _mc("spoke-a", "True", lease_duration_seconds=1)],
            [_mc("local-cluster"), _mc("spoke-a", lease_duration_seconds=1)],
        ],
        internal_vars=_POLL_FAST,
        **_EVERYTHING_PRESENT,
    )

    _assert_refused_before_any_delete(result, "managed_clusters_not_detached")
    assert _pre_wait_results(result) == []
    (gate,) = _gate_results(result)
    assert gate["waited"] is False
    assert len(_managed_cluster_lists(result)) == 1


# ---------------------------------------------------------- an unserved kind (M5)


@pytest.mark.parametrize(
    "record_key",
    [
        None,
        _MC_KEY.format(name="local-cluster"),
        # Decommission never writes a namespaced ManagedCluster key; only an edited
        # checkpoint can. The gate requires the empty namespace segment, as Python does.
        "cluster.open-cluster-management.io/v1/ManagedCluster/default/spoke-a",
    ],
    ids=["no-record", "only-local-cluster", "namespaced-key"],
)
def test_an_unserved_kind_without_a_cluster_scoped_record_refuses_before_observability(record_key):
    result = run_decommission_role(
        managed_cluster_kind_served=False,
        managed_cluster_objects=[],
        managed_cluster_teardown_records=(
            None if record_key is None else {record_key: {"expected_uid": "mc-uid-x", "phase": "delete_started"}}
        ),
        **_EVERYTHING_PRESENT,
    )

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
