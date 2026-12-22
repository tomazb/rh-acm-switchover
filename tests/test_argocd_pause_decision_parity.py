"""Parity contract: both form factors make the same Argo CD pause decision (#638).

One table of Applications and expected decisions runs through the Python and the
Collection helper. Reasons are literals, so the table does not follow a renamed constant.
A second, generated table walks every combination of parent evidence. Both helpers can be
wrong together, so its expected messages come from the rules in _expected_parent_message.
"""

from __future__ import annotations

from copy import deepcopy
from itertools import product
from typing import Any

import pytest

from ansible_collections.tomazb.acm_switchover.plugins.module_utils import argocd as collection_argocd
from lib import argocd as python_argocd

pytestmark = pytest.mark.unit

UNKNOWN_IMPACT = "unknown-acm-impact"
APPLICATIONSET = "applicationset-managed"
PARENT = "parent-application-managed"

ACM_RESOURCE = {
    "group": "cluster.open-cluster-management.io",
    "kind": "BackupSchedule",
    "namespace": "open-cluster-management-backup",
    "name": "schedule",
}
OTHER_RESOURCE = {"group": "apps", "kind": "Deployment", "namespace": "web", "name": "frontend"}
SELF_TRACKING_ID = "argoproj.io/Application:gitops/child"


def _app(
    name: str,
    *resources: Any,
    namespace: str = "gitops",
    automated: Any = True,
    tracking_id: Any = None,
    labels: dict[str, str] | None = None,
    applicationset: str | None = None,
) -> dict[str, Any]:
    metadata: dict[str, Any] = {"namespace": namespace, "name": name}
    if tracking_id is not None:
        metadata["annotations"] = {"argocd.argoproj.io/tracking-id": tracking_id}
    if labels is not None:
        metadata["labels"] = labels
    if applicationset is not None:
        metadata["ownerReferences"] = [{"kind": "ApplicationSet", "name": applicationset}]
    return {
        "metadata": metadata,
        "spec": {"syncPolicy": {"automated": {} if automated is True else automated}},
        "status": {"resources": list(resources)},
    }


def _child(*resources: Any, **options: Any) -> dict[str, Any]:
    return _app("child", *(resources or (ACM_RESOURCE,)), **options)


def _lists(name: str, namespace: str = "gitops", **overrides: Any) -> dict[str, Any]:
    entry = {"group": "argoproj.io", "kind": "Application", "namespace": namespace, "name": name}
    return {**entry, **overrides}


def _python_blockers(apps: list[dict[str, Any]]) -> list[tuple[str, str, str]]:
    return [
        (f"{blocker.namespace}/{blocker.name}", blocker.reason, blocker.message)
        for blocker in python_argocd.find_argocd_pause_blockers(apps)
    ]


def _collection_blockers(apps: list[dict[str, Any]]) -> list[tuple[str, str, str]]:
    return [
        (f"{blocker['namespace']}/{blocker['name']}", blocker["reason"], blocker["message"])
        for blocker in collection_argocd.find_argocd_pause_blockers(apps)
    ]


FORM_FACTORS = pytest.mark.parametrize(
    "blockers_of", [_python_blockers, _collection_blockers], ids=["python", "collection"]
)

OFF: dict[str, Any] = {"automated": None}
MALFORMED = {
    "null-entry": None,
    "string-entry": "BackupSchedule",
    "list-entry": ["BackupSchedule"],
    "kind-missing": {"namespace": "web", "name": "frontend"},
    "kind-null": {"kind": None, "namespace": "web"},
    "kind-empty": {"kind": " ", "namespace": "web"},
    "kind-list": {"kind": ["BackupSchedule"], "namespace": "web"},
    "namespace-number": {"kind": "Deployment", "namespace": 7},
}

# id: (Applications, expected [(reason, text the message must contain)] for gitops/child)
DECISIONS: dict[str, tuple[list[dict[str, Any]], list[tuple[str, str]]]] = {
    "acm-application-without-parent": ([_child()], []),
    "unrelated-application": ([_child(OTHER_RESOURCE)], []),
    # Argo CD has no status.observedGeneration: the field decides nothing.
    "observed-generation-is-not-a-signal": (
        [
            {
                **_child(OTHER_RESOURCE),
                "metadata": {"namespace": "gitops", "name": "child", "generation": 7},
                "status": {"observedGeneration": 6, "resources": [OTHER_RESOURCE]},
            }
        ],
        [],
    ),
    "resources-empty": (
        [{**_child(), "status": {"resources": []}}],
        [(UNKNOWN_IMPACT, "missing, empty, or malformed")],
    ),
    "resources-missing": ([{**_child(), "status": {}}], [(UNKNOWN_IMPACT, "missing, empty, or malformed")]),
    **{
        f"malformed-{name}-beside-unrelated": (
            [_child(OTHER_RESOURCE, entry)],
            [(UNKNOWN_IMPACT, "missing, empty, or malformed")],
        )
        for name, entry in MALFORMED.items()
    },
    **{
        f"malformed-{name}-beside-acm": (
            [_child(entry, ACM_RESOURCE)],
            [(UNKNOWN_IMPACT, "missing, empty, or malformed")],
        )
        for name, entry in MALFORMED.items()
    },
    **{
        f"malformed-{name}-without-autosync": ([_child(OTHER_RESOURCE, entry, **OFF)], [])
        for name, entry in MALFORMED.items()
    },
    # Evidence (a): a discovered Application lists the child.
    "listed-by-syncing-parent": (
        [_child(), _app("root", _lists("child"))],
        [(PARENT, "child of auto-syncing Application gitops/root;")],
    ),
    "listed-by-syncing-parent-in-another-namespace": (
        [_child(), _app("root", _lists("child"), namespace="platform")],
        [(PARENT, "child of auto-syncing Application platform/root;")],
    ),
    "listed-by-parent-that-is-paused-too": (
        [_child(), _app("root", _lists("child"), ACM_RESOURCE)],
        [(PARENT, "child of auto-syncing Application gitops/root;")],
    ),
    "listed-by-two-syncing-parents": (
        [_child(), _app("zeta", _lists("child")), _app("alpha", _lists("child"))],
        [(PARENT, "child of auto-syncing Application gitops/alpha, gitops/zeta;")],
    ),
    "listed-by-parent-without-autosync": ([_child(), _app("root", _lists("child"), **OFF)], []),
    "listed-by-parent-with-autosync-disabled": (
        [_child(), _app("root", _lists("child"), automated={"enabled": False, "selfHeal": True})],
        [],
    ),
    "same-name-listed-in-another-namespace": ([_child(), _app("root", _lists("child", "other"))], []),
    "same-name-listed-as-another-kind": ([_child(), _app("root", _lists("child", kind="AppProject"))], []),
    "same-name-listed-in-another-group": ([_child(), _app("root", _lists("child", group="app.k8s.io"))], []),
    "lists-itself": ([_child(ACM_RESOURCE, _lists("child"))], []),
    "syncing-parent-of-unrelated-child": ([_child(OTHER_RESOURCE), _app("root", _lists("child"))], []),
    "syncing-parent-of-child-without-autosync": ([_child(**OFF), _app("root", _lists("child"))], []),
    # Evidence (b): the child's own tracking ID.
    "tracking-id-names-syncing-parent": (
        [_child(tracking_id=f"root:{SELF_TRACKING_ID}"), _app("root", OTHER_RESOURCE)],
        [(PARENT, "Auto-syncing Application gitops/root may be that parent.")],
    ),
    "tracking-id-names-qualified-syncing-parent": (
        [
            _child(tracking_id=f"team-a_root:{SELF_TRACKING_ID}"),
            _app("root", OTHER_RESOURCE, namespace="team-a"),
            _app("root", OTHER_RESOURCE, namespace="team-b"),
        ],
        [(PARENT, "child of auto-syncing Application team-a/root;")],
    ),
    "tracking-id-names-parent-without-autosync-that-lists-the-child": (
        [_child(tracking_id=f"root:{SELF_TRACKING_ID}"), _app("root", _lists("child"), **OFF)],
        [],
    ),
    "tracking-id-names-parent-without-autosync-that-does-not-list-the-child": (
        [_child(tracking_id=f"root:{SELF_TRACKING_ID}"), _app("root", OTHER_RESOURCE, **OFF)],
        [(PARENT, "The parent is unknown.")],
    ),
    # Its list shows that this Application manages the child, not that the claim is outdated.
    "tracking-id-does-not-name-the-parent-without-autosync-that-lists-the-child": (
        [_child(tracking_id=f"root:{SELF_TRACKING_ID}"), _app("other", _lists("child"), **OFF)],
        [(PARENT, "The parent is unknown.")],
    ),
    "tracking-id-names-undiscovered-parent": (
        [_child(tracking_id=f"root:{SELF_TRACKING_ID}")],
        [(PARENT, "The parent is unknown.")],
    ),
    "tracking-id-names-undiscovered-qualified-parent": (
        [_child(tracking_id=f"team-a_root:{SELF_TRACKING_ID}"), _app("root", OTHER_RESOURCE, **OFF)],
        [(PARENT, "names Application team-a/root as its parent")],
    ),
    "tracking-id-of-unrelated-child": ([_child(OTHER_RESOURCE, tracking_id=f"root:{SELF_TRACKING_ID}")], []),
    "tracking-id-of-child-without-autosync": ([_child(tracking_id=f"root:{SELF_TRACKING_ID}", **OFF)], []),
    "tracking-id-copied-from-another-name": (
        [_child(tracking_id="root:argoproj.io/Application:gitops/other"), _app("root", OTHER_RESOURCE)],
        [],
    ),
    "tracking-id-copied-from-another-namespace": (
        [_child(tracking_id="root:argoproj.io/Application:other/child"), _app("root", OTHER_RESOURCE)],
        [],
    ),
    "tracking-id-copied-from-another-kind": (
        [_child(tracking_id="root:apps/Deployment:gitops/child"), _app("root", OTHER_RESOURCE)],
        [],
    ),
    "tracking-id-without-application": ([_child(tracking_id=f":{SELF_TRACKING_ID}")], []),
    "tracking-id-not-a-string": ([_child(tracking_id=7)], []),
    # Evidence (b): the child's own instance label.
    "label-names-syncing-parent": (
        [_child(labels={"argocd.argoproj.io/instance": "root"}), _app("root", OTHER_RESOURCE)],
        [(PARENT, "Auto-syncing Application gitops/root may be that parent.")],
    ),
    "label-counts-beside-a-copied-tracking-id": (
        [
            _child(
                labels={"argocd.argoproj.io/instance": "root"},
                tracking_id="other:argoproj.io/Application:gitops/other",
            ),
            _app("root", OTHER_RESOURCE),
        ],
        [(PARENT, "Auto-syncing Application gitops/root may be that parent.")],
    ),
    # With annotation+label tracking the label is a copy cut to 63 characters.
    "label-yields-to-a-valid-tracking-id": (
        [
            _child(
                labels={"argocd.argoproj.io/instance": "r" * 63},
                tracking_id=f"{'r' * 70}:{SELF_TRACKING_ID}",
            ),
            _app("r" * 70, _lists("child"), **OFF),
        ],
        [],
    ),
    "generic-instance-label-is-not-evidence": (
        [_child(labels={"app.kubernetes.io/instance": "root"}), _app("root", OTHER_RESOURCE)],
        [],
    ),
    # Precedence: one blocker per Application.
    "applicationset-before-parent": (
        [_child(applicationset="parent-set"), _app("root", _lists("child"))],
        [(APPLICATIONSET, "ApplicationSet parent-set")],
    ),
    "applicationset-before-malformed": (
        [_child(ACM_RESOURCE, None, applicationset="parent-set")],
        [(APPLICATIONSET, "ApplicationSet parent-set")],
    ),
    "unknown-impact-before-parent": (
        [_child(ACM_RESOURCE, None), _app("root", _lists("child"))],
        [(UNKNOWN_IMPACT, "missing, empty, or malformed")],
    ),
}


@FORM_FACTORS
@pytest.mark.parametrize("case", DECISIONS)
def test_pause_decision(blockers_of, case):
    apps, expected = DECISIONS[case]
    original = deepcopy(apps)

    decisions = [(reason, message) for identity, reason, message in blockers_of(apps) if identity == "gitops/child"]

    assert [reason for reason, _message in decisions] == [reason for reason, _text in expected]
    for (_reason, message), (_expected_reason, text) in zip(decisions, expected):
        assert text in message
        assert "stale" not in message
    assert apps == original


@pytest.mark.parametrize("case", DECISIONS)
def test_both_form_factors_report_the_same_blockers_and_messages(case):
    apps, _expected = DECISIONS[case]

    assert _python_blockers(apps) == _collection_blockers(apps)


@pytest.mark.parametrize("case", DECISIONS)
def test_both_form_factors_select_the_same_targets(case):
    apps, _expected = DECISIONS[case]

    python_targets = [
        (impact.namespace, impact.name, impact.resource_count, python_argocd.is_autosync_enabled(impact.app))
        for impact in python_argocd.find_acm_touching_apps(apps)
    ]
    collection_targets = [
        (item["namespace"], item["name"], item["acm_resource_count"], item["autosync_enabled"])
        for item in collection_argocd.filter_acm_applications(apps)
    ]

    assert python_targets == collection_targets


@pytest.mark.parametrize("side", [python_argocd, collection_argocd], ids=["python", "collection"])
@pytest.mark.parametrize(
    ("sync_policy", "expected"),
    [
        ({}, False),
        ({"automated": None}, False),
        ({"automated": {"enabled": False}}, False),
        ({"automated": {"enabled": False, "prune": True, "selfHeal": True}}, False),
        ({"automated": {}}, True),
        ({"automated": {"prune": True}}, True),
        ({"automated": {"enabled": None}}, True),
        ({"automated": {"enabled": True}}, True),
        ({"automated": {"enabled": "false"}}, True),
        ({"automated": {"enabled": 0}}, True),
        ({"automated": {"enabled": {}}}, True),
    ],
)
def test_autosync_state(side, sync_policy, expected):
    assert side.is_autosync_enabled({"spec": {"syncPolicy": sync_policy}}) is expected


# How an Application's resource list shows another one. Argo CD also lists every live object that
# carries its plain name in the tracking metadata, whichever Argo CD instance wrote it. Such an
# entry is not in the source and waits for pruning, so it repeats the claim and proves nothing.
IN_SOURCE = "in source"
PRUNING = "pending prune"
NOT_LISTED = "not listed"
NO_LIST = "no list"
ABSENT = "absent"
CHILD = ("gitops", "child")

# claim: (instance in the tracking metadata, parent it names, the two Applications with that name)
ROOTS = (("gitops", "root"), ("platform", "root"))
NAMESAKES_OF_CHILD = (("control", "child"), ("platform", "child"))
CLAIMS: dict[str, tuple[str | None, tuple[str | None, str] | None, tuple[tuple[str, str], ...]]] = {
    "none": (None, None, ROOTS),
    "plain": ("root", (None, "root"), ROOTS),
    "plain-own-name": ("child", (None, "child"), NAMESAKES_OF_CHILD),
    "qualified": ("gitops_root", ("gitops", "root"), ROOTS),
    "qualified-other-namespace": ("platform_root", ("platform", "root"), ROOTS),
    "qualified-itself": ("gitops_child", CHILD, NAMESAKES_OF_CHILD),
}
NAMESAKE_STATES = (ABSENT, *product(("off", "syncing"), (IN_SOURCE, PRUNING, NOT_LISTED, NO_LIST)))


def _list_showing_child(shown: str) -> list[dict[str, Any]]:
    return {
        IN_SOURCE: [OTHER_RESOURCE, _lists("child")],
        PRUNING: [OTHER_RESOURCE, _lists("child", status="OutOfSync", requiresPruning=True)],
        NOT_LISTED: [OTHER_RESOURCE],
        NO_LIST: [],
    }[shown]


def _expected_parent_message(
    claim: tuple[str | None, str] | None, own_list: str, found: dict[tuple[str, str], tuple[str, str]]
) -> str | None:
    """The four rules of #638, stated on the row and not on the Applications built from it."""
    syncing = [identity for identity, (sync, _shown) in found.items() if sync == "syncing"]
    # 1. An auto-syncing Application that lists the child blocks. 2. So does the one a qualified claim names.
    parents = [identity for identity in syncing if found[identity][1] in (IN_SOURCE, PRUNING) or identity == claim]
    if parents:
        return (
            f"Application gitops/child is a child of auto-syncing Application {_joined(parents)}; the parent can turn "
            "the child's auto-sync back on after the pause. Remediate: turn off auto-sync on the parent Application, "
            "then retry the switchover. An ignoreDifferences rule on the parent does not lift this block, because "
            "the tool cannot see its effect."
        )
    if claim is None:
        return None
    # 2. A qualified claim names one Application: itself, one found with auto-sync off, or one not found.
    if claim[0] is not None:
        if claim == CHILD or claim in found:
            return None
        return (
            f"Application gitops/child names Application {_joined([claim])} as its parent in its Argo CD tracking "
            "metadata, but discovery on this hub did not return that parent, so it is unknown whether the parent can "
            "turn the child's auto-sync back on after the pause. Remediate: turn off the child's auto-sync at its "
            "source, or remove the tracking metadata if that parent no longer manages it, then retry the switchover."
        )
    # 3. A plain claim is resolved when an Application with that name has the child in its source.
    lists_of_that_name = [shown for _sync, shown in found.values()] + ([own_list] if claim[1] == "child" else [])
    if IN_SOURCE in lists_of_that_name:
        return None
    # 4. Otherwise it blocks, and an auto-syncing namesake is only a possible parent.
    known = f"Auto-syncing Application {_joined(syncing)} may be that parent." if syncing else "The parent is unknown."
    return (
        f"Application gitops/child names {claim[1]} as its parent in its Argo CD tracking metadata, without a "
        "namespace, and no resource list on this hub shows that an Application with that name has the child in its "
        f"source. {known} A parent that syncs automatically can turn the child's auto-sync back on after the pause. "
        "Remediate: turn off the parent's auto-sync and refresh it, so that discovery returns it with the child in "
        "its resource list; or turn off the child's auto-sync at its source; or remove the tracking metadata if no "
        "Application manages the child any more. Then retry the switchover."
    )


def _joined(identities: list[Any]) -> str:
    return ", ".join(sorted("/".join(identity) for identity in identities))


@pytest.mark.parametrize("scoped", [False, True], ids=["full", "scoped"])
@pytest.mark.parametrize("carrier", ["tracking-id", "label"])
@pytest.mark.parametrize("claim_name", CLAIMS)
def test_parent_decision_for_every_combination_of_evidence(claim_name, carrier, scoped):
    """claim x the child's own list x two namesakes x discovery: decision and full message, in both helpers."""
    instance, claim, namesakes = CLAIMS[claim_name]
    options: dict[str, Any] = {}
    if instance is not None:
        options = {
            "tracking-id": {"tracking_id": f"{instance}:{SELF_TRACKING_ID}"},
            "label": {"labels": {"argocd.argoproj.io/instance": instance}},
        }[carrier]
    wrong = []
    for own_list, *states in product((IN_SOURCE, PRUNING, NOT_LISTED), NAMESAKE_STATES, NAMESAKE_STATES):
        found = {
            identity: state
            for identity, state in zip(namesakes, states)
            if state != ABSENT and (not scoped or identity[0] == "gitops")
        }
        apps = [_child(ACM_RESOURCE, *_list_showing_child(own_list), **options)]
        for (namespace, name), (sync, shown) in found.items():
            namesake_options = OFF if sync == "off" else {}
            apps.append(_app(name, *_list_showing_child(shown), namespace=namespace, **namesake_options))

        message = _expected_parent_message(claim, own_list, found)
        expected = [] if message is None else [("gitops/child", PARENT, message)]
        for blockers_of in (_python_blockers, _collection_blockers):
            decisions = [blocker for blocker in blockers_of(apps) if blocker[0] == "gitops/child"]
            if decisions != expected:
                wrong.append((blockers_of.__name__, own_list, found, decisions, expected))
    assert not wrong, f"{len(wrong)} wrong decisions, first: {wrong[0]}"
