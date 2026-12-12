"""#629: the Python and collection detached-ManagedCluster classifiers agree on every case.

One table of inventories runs through ``lib/managed_cluster_detachment.py`` and the
collection's ``plugins/module_utils/managed_cluster_detachment.py``. For each case both
must reach the same states, the same wait bound and the same pass/refuse answer, or both
must refuse the inventory as malformed. The operator messages are compared the same way.

Only the collection's pure ``module_utils`` is imported, never the Ansible module, so the
root lane stays import-safe without ansible-core.
"""

from __future__ import annotations

import pytest

import lib.managed_cluster_detachment as python_side
from ansible_collections.tomazb.acm_switchover.plugins.module_utils import managed_cluster_detachment as collection_side

AVAILABLE = "ManagedClusterConditionAvailable"


def _mc(name, available="Unknown", *, deleting=None, lease=None, status=None, extra_conditions=()):
    """One ManagedCluster as both strict readers return it (camelCase, plain mappings)."""
    item = {
        "apiVersion": "cluster.open-cluster-management.io/v1",
        "kind": "ManagedCluster",
        "metadata": {"name": name, "uid": f"uid-{name}"},
    }
    if deleting is not None:
        item["metadata"]["deletionTimestamp"] = deleting
    if lease is not None:
        item["spec"] = {"leaseDurationSeconds": lease}
    if status is not None:
        item["status"] = status
    elif available is not None:
        conditions = [{"type": "HubAcceptedManagedCluster", "status": "True"}, *extra_conditions]
        conditions.append({"type": AVAILABLE, "status": available})
        item["status"] = {"conditions": conditions}
    return item


MALFORMED = "malformed"
DEFAULT_BOUND = 5 * 60 + 60
CAP = 1800

#: (id, inventory, expected states | MALFORMED, expected wait bound)
CASES = [
    ("empty-inventory", [], (), DEFAULT_BOUND),
    ("local-cluster-only", [_mc("local-cluster", "True")], (), DEFAULT_BOUND),
    (
        "all-unknown",
        [_mc("spoke-b"), _mc("spoke-a")],
        (("spoke-a", "detached"), ("spoke-b", "detached")),
        DEFAULT_BOUND,
    ),
    (
        "local-cluster-true-is-not-judged",
        [_mc("local-cluster", "True"), _mc("spoke-a")],
        (("spoke-a", "detached"),),
        DEFAULT_BOUND,
    ),
    ("available-true", [_mc("spoke-a", "True")], (("spoke-a", "connected_true"),), DEFAULT_BOUND),
    ("available-false", [_mc("spoke-a", "False")], (("spoke-a", "connected_false"),), DEFAULT_BOUND),
    ("no-status", [_mc("spoke-a", None)], (("spoke-a", "never_joined"),), DEFAULT_BOUND),
    ("no-conditions", [_mc("spoke-a", status={})], (("spoke-a", "never_joined"),), DEFAULT_BOUND),
    ("empty-conditions", [_mc("spoke-a", status={"conditions": []})], (("spoke-a", "never_joined"),), DEFAULT_BOUND),
    (
        "other-conditions-only",
        [_mc("spoke-a", status={"conditions": [{"type": "HubAcceptedManagedCluster", "status": "True"}]})],
        (("spoke-a", "never_joined"),),
        DEFAULT_BOUND,
    ),
    (
        "deleting-true-does-not-block",
        [_mc("spoke-a", "True", deleting="2026-12-08T10:00:00Z")],
        (("spoke-a", "deleting"),),
        DEFAULT_BOUND,
    ),
    (
        "deleting-without-condition-does-not-block",
        [_mc("spoke-a", None, deleting="2026-12-08T10:00:00Z")],
        (("spoke-a", "deleting"),),
        DEFAULT_BOUND,
    ),
    (
        "every-state-sorted",
        [
            _mc("e-deleting", "True", deleting="2026-12-08T10:00:00Z"),
            _mc("d-unknown"),
            _mc("c-never", None),
            _mc("b-false", "False"),
            _mc("a-true", "True"),
            _mc("local-cluster", "True"),
        ],
        (
            ("a-true", "connected_true"),
            ("b-false", "connected_false"),
            ("c-never", "never_joined"),
            ("d-unknown", "detached"),
            ("e-deleting", "deleting"),
        ),
        DEFAULT_BOUND,
    ),
    ("lease-slowest-wins", [_mc("a", lease=120), _mc("b", lease=30)], (("a", "detached"), ("b", "detached")), 660),
    ("lease-zero-is-60", [_mc("a", lease=0)], (("a", "detached"),), DEFAULT_BOUND),
    ("lease-negative-is-60", [_mc("a", lease=-5)], (("a", "detached"),), DEFAULT_BOUND),
    ("lease-string-is-60", [_mc("a", lease="600")], (("a", "detached"),), DEFAULT_BOUND),
    ("lease-bool-is-60", [_mc("a", lease=True)], (("a", "detached"),), DEFAULT_BOUND),
    ("lease-float-is-60", [_mc("a", lease=600.0)], (("a", "detached"),), DEFAULT_BOUND),
    ("lease-of-local-cluster-ignored", [_mc("local-cluster", "True", lease=900), _mc("a")], (("a", "detached"),), 360),
    ("lease-at-the-cap", [_mc("a", "True", lease=348)], (("a", "connected_true"),), CAP),
    ("lease-above-the-cap-is-capped", [_mc("a", "True", lease=349)], (("a", "connected_true"),), CAP),
    ("huge-lease-is-capped", [_mc("a", "False", lease=86400)], (("a", "connected_false"),), CAP),
    (
        "deleting-with-fraction-and-offset",
        [_mc("spoke-a", "True", deleting="2026-12-08T10:00:00.123456+02:00")],
        (("spoke-a", "deleting"),),
        DEFAULT_BOUND,
    ),
    (
        "deleting-lowercase-separators",
        [_mc("spoke-a", "True", deleting="2026-12-08t10:00:00z")],
        (("spoke-a", "deleting"),),
        DEFAULT_BOUND,
    ),
    ("member-not-mapping", ["spoke-a"], MALFORMED, None),
    ("member-without-metadata", [{"kind": "ManagedCluster"}], MALFORMED, None),
    ("metadata-not-mapping", [{"metadata": "spoke-a"}], MALFORMED, None),
    ("name-null", [{"metadata": {"name": None}}], MALFORMED, None),
    ("name-empty", [{"metadata": {"name": ""}}], MALFORMED, None),
    ("name-whitespace", [{"metadata": {"name": "   "}}], MALFORMED, None),
    ("name-not-string", [{"metadata": {"name": 7}}], MALFORMED, None),
    ("one-bad-member-spoils-all", [_mc("spoke-a"), {}], MALFORMED, None),
    ("status-not-mapping", [_mc("spoke-a", status="Ready")], MALFORMED, None),
    ("conditions-not-list", [_mc("spoke-a", status={"conditions": {"type": AVAILABLE}})], MALFORMED, None),
    ("condition-not-mapping", [_mc("spoke-a", status={"conditions": ["Available"]})], MALFORMED, None),
    (
        "two-available-conditions",
        [_mc("spoke-a", "Unknown", extra_conditions=({"type": AVAILABLE, "status": "True"},))],
        MALFORMED,
        None,
    ),
    ("available-status-unexpected", [_mc("spoke-a", "Maybe")], MALFORMED, None),
    ("available-status-lowercase", [_mc("spoke-a", "unknown")], MALFORMED, None),
    (
        "available-status-missing",
        [_mc("spoke-a", status={"conditions": [{"type": AVAILABLE}]})],
        MALFORMED,
        None,
    ),
    ("deletion-timestamp-empty", [_mc("spoke-a", deleting="")], MALFORMED, None),
    ("deletion-timestamp-not-string", [_mc("spoke-a", deleting=17)], MALFORMED, None),
    ("deletion-timestamp-word", [_mc("spoke-a", "True", deleting="yesterday")], MALFORMED, None),
    ("deletion-timestamp-date-only", [_mc("spoke-a", "True", deleting="2026-12-08")], MALFORMED, None),
    ("deletion-timestamp-no-zone", [_mc("spoke-a", "True", deleting="2026-12-08T10:00:00")], MALFORMED, None),
    ("deletion-timestamp-bad-month", [_mc("spoke-a", "True", deleting="2026-13-08T10:00:00Z")], MALFORMED, None),
    ("deletion-timestamp-bad-day", [_mc("spoke-a", "True", deleting="2026-02-30T10:00:00Z")], MALFORMED, None),
    ("deletion-timestamp-bad-hour", [_mc("spoke-a", "True", deleting="2026-12-08T24:00:00Z")], MALFORMED, None),
    ("deletion-timestamp-bad-offset", [_mc("spoke-a", "True", deleting="2026-12-08T10:00:00+24:00")], MALFORMED, None),
    ("deletion-timestamp-padded", [_mc("spoke-a", "True", deleting=" 2026-12-08T10:00:00Z")], MALFORMED, None),
    ("deletion-timestamp-trailing", [_mc("spoke-a", "True", deleting="2026-12-08T10:00:00Zjunk")], MALFORMED, None),
    (
        "deletion-timestamp-non-ascii-digits",
        [_mc("spoke-a", "True", deleting="\uff12\uff10\uff12\uff16-12-08T10:00:00Z")],
        MALFORMED,
        None,
    ),
    ("deletion-timestamp-mapping", [_mc("spoke-a", "True", deleting={"seconds": 1})], MALFORMED, None),
    (
        "malformed-local-cluster-status-is-not-judged",
        [_mc("local-cluster", status="x"), _mc("a")],
        (("a", "detached"),),
        360,
    ),
]


def _outcome(side, items):
    try:
        judgement = side.judge_managed_clusters(items)
    except side.MalformedManagedClusterInventory:
        return MALFORMED
    return (
        judgement.states,
        judgement.wait_bound_seconds,
        judgement.passed,
        judgement.blocking,
        judgement.counts(),
        side.format_counts(judgement),
        judgement.waitable,
    )


@pytest.mark.unit
@pytest.mark.parametrize("case_id, items, expected_states, expected_bound", CASES, ids=[case[0] for case in CASES])
def test_both_classifiers_judge_every_case_identically(case_id, items, expected_states, expected_bound):
    python_outcome = _outcome(python_side, items)
    collection_outcome = _outcome(collection_side, items)

    assert python_outcome == collection_outcome, case_id
    if expected_states == MALFORMED:
        assert python_outcome == MALFORMED
        return
    states, bound, passed, blocking, _counts, _text, waitable = python_outcome
    assert states == expected_states
    assert bound == expected_bound
    assert bound <= CAP
    assert passed is all(state in ("detached", "deleting") for _name, state in expected_states)
    assert blocking == tuple(pair for pair in expected_states if pair[1] not in ("detached", "deleting"))
    assert waitable is all(state in ("connected_true", "connected_false") for _name, state in blocking)


#: (id, inventory, whether a gate may wait for it)
WAITABLE_CASES = [
    ("passing-inventory", [_mc("a")], True),
    ("only-true", [_mc("a", "True"), _mc("b")], True),
    ("true-and-false", [_mc("a", "True"), _mc("b", "False")], True),
    ("never-joined-alone", [_mc("a", None)], False),
    ("never-joined-beside-true", [_mc("a", "True"), _mc("b", None)], False),
]


@pytest.mark.unit
@pytest.mark.parametrize("case_id, items, expected", WAITABLE_CASES, ids=[case[0] for case in WAITABLE_CASES])
def test_both_wait_only_while_every_blocker_is_a_connected_agent(case_id, items, expected):
    python_judgement = python_side.judge_managed_clusters(items)
    collection_judgement = collection_side.judge_managed_clusters(items)

    assert python_judgement.waitable is collection_judgement.waitable is expected


#: The judgeable cases; a malformed inventory has its own message, compared below.
JUDGEABLE_CASES = [case for case in CASES if case[2] != MALFORMED]


@pytest.mark.unit
@pytest.mark.parametrize(
    "case_id, items, expected_states, expected_bound", JUDGEABLE_CASES, ids=[case[0] for case in JUDGEABLE_CASES]
)
def test_both_refusal_messages_are_identical(case_id, items, expected_states, expected_bound):
    python_judgement = python_side.judge_managed_clusters(items)
    collection_judgement = collection_side.judge_managed_clusters(items)
    for waited in (None, expected_bound):
        assert python_side.format_gate_refusal(
            "old-hub", "https://api.old.example:6443", python_judgement, waited_seconds=waited
        ) == collection_side.format_gate_refusal(
            "old-hub", "https://api.old.example:6443", collection_judgement, waited_seconds=waited
        )


#: One named read as the per-delete check sees it, and the state it must report.
DELETE_CASES = [
    ("detached", _mc("a"), "detached"),
    ("deleting", _mc("a", "True", deleting="2026-12-08T10:00:00Z"), "deleting"),
    ("deleting-not-rfc3339", _mc("a", "Unknown", deleting="soon"), "unverifiable"),
    ("deleting-impossible-date", _mc("a", "Unknown", deleting="2026-02-30T10:00:00Z"), "unverifiable"),
    ("true", _mc("a", "True"), "connected_true"),
    ("false", _mc("a", "False"), "connected_false"),
    ("never-joined", _mc("a", None), "never_joined"),
    ("malformed-status", _mc("a", status=[]), "unverifiable"),
    ("malformed-available", _mc("a", "maybe"), "unverifiable"),
    ("not-a-mapping", None, "unverifiable"),
    ("no-metadata", {"status": {}}, "unverifiable"),
]


@pytest.mark.unit
@pytest.mark.parametrize("case_id, item, expected", DELETE_CASES, ids=[case[0] for case in DELETE_CASES])
def test_both_per_delete_classifiers_agree(case_id, item, expected):
    assert python_side.classify_for_delete(item) == collection_side.classify_for_delete(item) == expected
    message = python_side.format_delete_refusal("old-hub", "https://api.old.example:6443", "a", expected)
    assert message == collection_side.format_delete_refusal("old-hub", "https://api.old.example:6443", "a", expected)


@pytest.mark.unit
def test_a_cluster_with_no_available_condition_is_refused_for_what_was_observed():
    """A missing condition shows only that this hub cannot report the cluster as available."""
    message = python_side.format_delete_refusal("old-hub", "https://api.old.example:6443", "a", "never_joined")

    assert (
        "no ManagedClusterConditionAvailable condition, so this hub cannot show it detached; before removing it "
        "by hand, confirm on that cluster that its klusterlet no longer reports to this hub"
    ) in message
    assert "never joined" not in message


HUB_CASES = [
    ("old-hub", "https://api.old.example:6443", "hub context 'old-hub' (API server https://api.old.example:6443)"),
    (
        "old-hub",
        "https://user:secret@api.old.example:6443/",
        "hub context 'old-hub' (API server https://api.old.example:6443)",
    ),
    (
        "old-hub",
        "https://api.old.example:6443/path?token=secret#frag",
        "hub context 'old-hub' (API server https://api.old.example:6443)",
    ),
    (
        "old-hub",
        "https://api.old.example:6443/secret-token-in-path/",
        "hub context 'old-hub' (API server https://api.old.example:6443)",
    ),
    ("old-hub", "https://[fd00::1]:6443", "hub context 'old-hub' (API server https://[fd00::1]:6443)"),
    ("old-hub", "api.old.example:6443", "hub context 'old-hub' (API server unknown)"),
    ("old-hub", None, "hub context 'old-hub' (API server unknown)"),
    ("old-hub", 6443, "hub context 'old-hub' (API server unknown)"),
    ("old-hub", "unknown", "hub context 'old-hub' (API server unknown)"),
    (None, "https://api.old.example:6443", "hub context 'unknown' (API server https://api.old.example:6443)"),
    ("  ", "", "hub context 'unknown' (API server unknown)"),
]


@pytest.mark.unit
@pytest.mark.parametrize("context, api_server, expected", HUB_CASES)
def test_both_name_the_hub_identically_and_never_print_userinfo_path_or_query(context, api_server, expected):
    assert python_side.format_hub(context, api_server) == collection_side.format_hub(context, api_server) == expected
    assert "secret" not in expected
    assert python_side.format_inventory_refusal(context, api_server) == collection_side.format_inventory_refusal(
        context, api_server
    )


@pytest.mark.unit
def test_the_shared_constants_are_identical():
    for name in (
        "AVAILABLE_CONDITION_TYPE",
        "STATE_DETACHED",
        "STATE_DELETING",
        "STATE_CONNECTED_TRUE",
        "STATE_CONNECTED_FALSE",
        "STATE_NEVER_JOINED",
        "STATE_UNVERIFIABLE",
        "STATES",
        "PASSING_STATES",
        "REASON_NOT_DETACHED",
        "REASON_INVENTORY_UNVERIFIABLE",
        "REASON_NO_LONGER_DETACHED",
        "DEFAULT_LEASE_DURATION_SECONDS",
        "LEASE_DURATION_TIMES",
        "WAIT_MARGIN_SECONDS",
        "POLL_INTERVAL_SECONDS",
        "WAIT_BOUND_CAP_SECONDS",
        "WAITABLE_STATES",
    ):
        assert getattr(python_side, name) == getattr(collection_side, name), name
    assert python_side.PASSING_STATES == {"detached", "deleting"}
    assert (python_side.LEASE_DURATION_TIMES, python_side.DEFAULT_LEASE_DURATION_SECONDS) == (5, 60)
    assert python_side.WAIT_BOUND_CAP_SECONDS == 1800
    assert python_side.WAITABLE_STATES == {"connected_true", "connected_false"}


@pytest.mark.unit
def test_the_twins_are_byte_identical_below_their_headers():
    import pathlib

    root = pathlib.Path(__file__).resolve().parents[1]
    python_text = (root / "lib" / "managed_cluster_detachment.py").read_text(encoding="utf-8")
    collection_text = (
        root / "ansible_collections/tomazb/acm_switchover/plugins/module_utils/managed_cluster_detachment.py"
    ).read_text(encoding="utf-8")
    marker = "from __future__ import annotations"
    python_body = python_text[python_text.index(marker) :]
    collection_body = collection_text[collection_text.index(marker) :].replace(
        "from ansible_collections.tomazb.acm_switchover.plugins.module_utils.constants import",
        "from lib.constants import",
    )
    assert python_body == collection_body


@pytest.mark.unit
def test_a_refusal_names_every_blocking_cluster_the_runbook_step_and_the_checks():
    items = [_mc("a-true", "True"), _mc("b-false", "False"), _mc("c-never", None), _mc("d-ok")]
    judgement = python_side.judge_managed_clusters(items)

    message = python_side.format_gate_refusal("old-hub", "https://api.old.example:6443", judgement)

    assert "hub context 'old-hub' (API server https://api.old.example:6443)" in message
    assert "Nothing was deleted" in message
    assert "Available=True, still connected to this hub: a-true" in message
    assert "Available=False, its agent still reports to this hub: b-false" in message
    assert (
        "no ManagedClusterConditionAvailable condition, so this hub cannot show them detached (before removing "
        "one by hand, confirm on that cluster that its klusterlet no longer reports to this hub): c-never"
    ) in message
    assert "never joined" not in message
    assert "d-ok" not in message
    assert "Step 14.3" in message
    assert "uninstalls its workloads" in message
    assert "Check that this is the old hub and that these clusters are Available on the new hub" in message
    waited = python_side.format_gate_refusal("old-hub", None, judgement, waited_seconds=360)
    assert "within 360 s" in waited
