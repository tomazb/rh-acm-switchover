"""Parity contract: both form factors make the same Argo CD pause decision (#638).

One table of Applications and expected decisions runs through the Python and the
Collection helper. Reasons are literals, so the table does not follow a renamed constant.
"""

from __future__ import annotations

from copy import deepcopy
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
    controller_namespace: Any = None,
    applicationset: str | None = None,
) -> dict[str, Any]:
    metadata: dict[str, Any] = {"namespace": namespace, "name": name}
    if tracking_id is not None:
        metadata["annotations"] = {"argocd.argoproj.io/tracking-id": tracking_id}
    if labels is not None:
        metadata["labels"] = labels
    if applicationset is not None:
        metadata["ownerReferences"] = [{"kind": "ApplicationSet", "name": applicationset}]
    status: dict[str, Any] = {"resources": list(resources)}
    if controller_namespace is not None:
        status["controllerNamespace"] = controller_namespace
    return {
        "metadata": metadata,
        "spec": {"syncPolicy": {"automated": {} if automated is True else automated}},
        "status": status,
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
        [(PARENT, "child of auto-syncing Application gitops/root;")],
    ),
    "tracking-id-names-qualified-syncing-parent": (
        [
            _child(tracking_id=f"team-a_root:{SELF_TRACKING_ID}"),
            _app("root", OTHER_RESOURCE, namespace="team-a"),
            _app("root", OTHER_RESOURCE, namespace="team-b"),
        ],
        [(PARENT, "child of auto-syncing Application team-a/root;")],
    ),
    "tracking-id-names-parent-without-autosync": (
        [_child(tracking_id=f"root:{SELF_TRACKING_ID}"), _app("root", OTHER_RESOURCE, **OFF)],
        [],
    ),
    "tracking-id-names-undiscovered-parent": (
        [_child(tracking_id=f"root:{SELF_TRACKING_ID}")],
        [(PARENT, "names Application root (namespace unknown) as its parent")],
    ),
    "tracking-id-names-undiscovered-qualified-parent": (
        [_child(tracking_id=f"team-a_root:{SELF_TRACKING_ID}"), _app("root", OTHER_RESOURCE, **OFF)],
        [(PARENT, "names Application team-a/root as its parent")],
    ),
    # A plain name does not say which namespace: one syncing namesake is enough to block.
    "tracking-id-plain-name-in-two-namespaces": (
        [
            _child(tracking_id=f"root:{SELF_TRACKING_ID}"),
            _app("root", OTHER_RESOURCE, **OFF),
            _app("root", OTHER_RESOURCE, namespace="platform"),
        ],
        [(PARENT, "child of auto-syncing Application platform/root;")],
    ),
    "tracking-id-of-unrelated-child": ([_child(OTHER_RESOURCE, tracking_id=f"root:{SELF_TRACKING_ID}")], []),
    "tracking-id-of-child-without-autosync": ([_child(tracking_id=f"root:{SELF_TRACKING_ID}", **OFF)], []),
    # The plain name of the child is also the plain name of a control-plane parent called the same.
    "own-plain-name-without-controller-namespace": (
        [_child(tracking_id=f"child:{SELF_TRACKING_ID}")],
        [(PARENT, "names Application child (namespace unknown) as its parent")],
    ),
    "own-plain-name-of-undiscovered-control-plane-parent": (
        [_child(tracking_id=f"child:{SELF_TRACKING_ID}", controller_namespace="control")],
        [(PARENT, "names Application control/child as its parent")],
    ),
    # The child's own controller can differ from the one that wrote the claim.
    "own-plain-name-in-the-control-plane-namespace": (
        [_child(tracking_id=f"child:{SELF_TRACKING_ID}", controller_namespace="gitops")],
        [(PARENT, "names Application child (namespace unknown) as its parent")],
    ),
    "own-plain-name-beside-a-listed-self-of-another-controller": (
        [
            _child(
                ACM_RESOURCE, _lists("child"), tracking_id=f"child:{SELF_TRACKING_ID}", controller_namespace="control"
            )
        ],
        [(PARENT, "names Application control/child as its parent")],
    ),
    "own-plain-name-beside-a-namesake-without-autosync": (
        [
            _child(tracking_id=f"child:{SELF_TRACKING_ID}"),
            _app("child", OTHER_RESOURCE, namespace="control", **OFF),
        ],
        [],
    ),
    "own-plain-name-beside-a-syncing-namesake": (
        [_child(tracking_id=f"child:{SELF_TRACKING_ID}"), _app("child", OTHER_RESOURCE, namespace="control")],
        [(PARENT, "child of auto-syncing Application control/child;")],
    ),
    # A self-managed Application is in its own resource list.
    "self-managed-in-the-control-plane-namespace": (
        [_child(ACM_RESOURCE, _lists("child"), tracking_id=f"child:{SELF_TRACKING_ID}", controller_namespace="gitops")],
        [],
    ),
    "self-managed-without-controller-namespace": (
        [_child(ACM_RESOURCE, _lists("child"), tracking_id=f"child:{SELF_TRACKING_ID}")],
        [],
    ),
    "self-managed-in-another-namespace": (
        [
            _child(
                ACM_RESOURCE,
                _lists("child"),
                tracking_id=f"gitops_child:{SELF_TRACKING_ID}",
                controller_namespace="control",
            )
        ],
        [],
    ),
    "tracking-id-names-itself-qualified": ([_child(tracking_id=f"gitops_child:{SELF_TRACKING_ID}")], []),
    # With a known controller namespace a plain name means exactly one Application.
    "control-plane-parent-undiscovered": (
        [_child(tracking_id=f"root:{SELF_TRACKING_ID}", controller_namespace="control")],
        [(PARENT, "names Application control/root as its parent")],
    ),
    "control-plane-parent-syncing": (
        [
            _child(tracking_id=f"root:{SELF_TRACKING_ID}", controller_namespace="control"),
            _app("root", OTHER_RESOURCE, namespace="control"),
        ],
        [(PARENT, "child of auto-syncing Application control/root;")],
    ),
    "control-plane-parent-without-autosync-beside-a-syncing-namesake": (
        [
            _child(tracking_id=f"root:{SELF_TRACKING_ID}", controller_namespace="control"),
            _app("root", OTHER_RESOURCE, namespace="control", **OFF),
            _app("root", OTHER_RESOURCE, namespace="third"),
        ],
        [],
    ),
    "control-plane-parent-undiscovered-beside-a-namesake": (
        [
            _child(tracking_id=f"root:{SELF_TRACKING_ID}", controller_namespace="control"),
            _app("root", OTHER_RESOURCE, namespace="third", **OFF),
        ],
        [(PARENT, "names Application control/root as its parent")],
    ),
    "control-plane-parent-named-by-label": (
        [_child(labels={"argocd.argoproj.io/instance": "root"}, controller_namespace="control")],
        [(PARENT, "names Application control/root as its parent")],
    ),
    **{
        f"controller-namespace-{name}-is-ignored": (
            [
                _child(tracking_id=f"root:{SELF_TRACKING_ID}", controller_namespace=value),
                _app("root", OTHER_RESOURCE, namespace="third"),
            ],
            [(PARENT, "child of auto-syncing Application third/root;")],
        )
        for name, value in {"empty": "", "number": 7, "list": ["control"]}.items()
    },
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
        [(PARENT, "child of auto-syncing Application gitops/root;")],
    ),
    "label-names-parent-without-autosync": (
        [_child(labels={"argocd.argoproj.io/instance": "root"}), _app("root", OTHER_RESOURCE, **OFF)],
        [],
    ),
    "label-names-undiscovered-qualified-parent": (
        [_child(labels={"argocd.argoproj.io/instance": "team-a_root"})],
        [(PARENT, "names Application team-a/root as its parent")],
    ),
    "label-counts-beside-a-copied-tracking-id": (
        [
            _child(
                labels={"argocd.argoproj.io/instance": "root"},
                tracking_id="other:argoproj.io/Application:gitops/other",
            ),
            _app("root", OTHER_RESOURCE),
        ],
        [(PARENT, "child of auto-syncing Application gitops/root;")],
    ),
    # With annotation+label tracking the label is a copy cut to 63 characters.
    "label-yields-to-a-valid-tracking-id": (
        [
            _child(
                labels={"argocd.argoproj.io/instance": "r" * 63},
                tracking_id=f"{'r' * 70}:{SELF_TRACKING_ID}",
            ),
            _app("r" * 70, OTHER_RESOURCE, **OFF),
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


@FORM_FACTORS
def test_parent_messages_name_only_what_lets_the_run_continue(blockers_of):
    syncing, _expected = DECISIONS["listed-by-syncing-parent"]
    undiscovered, _expected = DECISIONS["tracking-id-names-undiscovered-parent"]

    ((_identity, _reason, syncing_message),) = blockers_of(syncing)
    assert "turn off auto-sync on the parent Application" in syncing_message
    assert "ignoreDifferences rule on the parent does not lift this block" in syncing_message

    ((_identity, _reason, undiscovered_message),) = blockers_of(undiscovered)
    assert "it is unknown whether the parent can turn the child's auto-sync back on" in undiscovered_message
    assert "turn off the child's auto-sync at its source" in undiscovered_message
