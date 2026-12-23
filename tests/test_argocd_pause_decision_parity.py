"""Parity contract: both form factors make the same Argo CD pause decision (#638).

One table of Applications and expected decisions runs through the Python and the
Collection helper. Reasons are literals, so the table does not follow a renamed constant.
A second, generated table walks the parent evidence. Both helpers can be wrong together, so
its expected messages come from the rules in _expected_parent_message.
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


def _python_blockers(apps: list[dict[str, Any]], *, whole_hub: bool = True) -> list[tuple[str, str, str]]:
    return [
        (f"{blocker.namespace}/{blocker.name}", blocker.reason, blocker.message)
        for blocker in python_argocd.find_argocd_pause_blockers(apps, whole_hub=whole_hub)
    ]


def _collection_blockers(apps: list[dict[str, Any]], *, whole_hub: bool = True) -> list[tuple[str, str, str]]:
    return [
        (f"{blocker['namespace']}/{blocker['name']}", blocker["reason"], blocker["message"])
        for blocker in collection_argocd.find_argocd_pause_blockers(apps, whole_hub=whole_hub)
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
        [(PARENT, "auto-syncing Application gitops/root (lists the child in status.resources) may manage it")],
    ),
    "listed-by-syncing-parent-in-another-namespace": (
        [_child(), _app("root", _lists("child"), namespace="platform")],
        [(PARENT, "auto-syncing Application platform/root (lists the child in status.resources) may manage it")],
    ),
    "listed-by-parent-that-is-paused-too": (
        [_child(), _app("root", _lists("child"), ACM_RESOURCE)],
        [(PARENT, "auto-syncing Application gitops/root (lists the child in status.resources) may manage it")],
    ),
    "listed-by-two-syncing-parents": (
        [_child(), _app("zeta", _lists("child")), _app("alpha", _lists("child"))],
        [
            (
                PARENT,
                "gitops/alpha (lists the child in status.resources), gitops/zeta (lists the child in status.resources) may",
            )
        ],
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
        [(PARENT, "gitops/root (named by the child's argocd.argoproj.io/tracking-id annotation) may manage it")],
    ),
    "tracking-id-names-qualified-syncing-parent": (
        [
            _child(tracking_id=f"team-a_root:{SELF_TRACKING_ID}"),
            _app("root", OTHER_RESOURCE, namespace="team-a"),
            _app("root", OTHER_RESOURCE, namespace="team-b"),
        ],
        [
            (
                PARENT,
                "auto-syncing Application team-a/root (named by the child's argocd.argoproj.io/tracking-id annotation) may",
            )
        ],
    ),
    # The list of a parent decides nothing once its auto-sync is off.
    "tracking-id-names-parent-without-autosync-that-lists-the-child": (
        [_child(tracking_id=f"root:{SELF_TRACKING_ID}"), _app("root", _lists("child"), **OFF)],
        [],
    ),
    "tracking-id-names-parent-without-autosync-that-does-not-list-the-child": (
        [_child(tracking_id=f"root:{SELF_TRACKING_ID}"), _app("root", OTHER_RESOURCE, **OFF)],
        [],
    ),
    # A list never clears a child: a copied annotation or another cluster gives the same entry.
    "parent-without-autosync-lists-the-child-beside-a-syncing-namesake": (
        [
            _child(tracking_id=f"root:{SELF_TRACKING_ID}"),
            _app("root", _lists("child"), **OFF),
            _app("root", OTHER_RESOURCE, namespace="platform"),
        ],
        [
            (
                PARENT,
                "auto-syncing Application platform/root (named by the child's argocd.argoproj.io/tracking-id annotation) may",
            )
        ],
    ),
    "tracking-id-does-not-name-the-parent-without-autosync-that-lists-the-child": (
        [_child(tracking_id=f"root:{SELF_TRACKING_ID}"), _app("other", _lists("child"), **OFF)],
        [(PARENT, "names the parent root, which was not found on this hub")],
    ),
    "tracking-id-names-undiscovered-parent": (
        [_child(tracking_id=f"root:{SELF_TRACKING_ID}")],
        [(PARENT, "names the parent root, which was not found on this hub")],
    ),
    "tracking-id-names-undiscovered-qualified-parent": (
        [_child(tracking_id=f"team-a_root:{SELF_TRACKING_ID}"), _app("root", OTHER_RESOURCE, **OFF)],
        [(PARENT, "names the parent team-a/root, which was not found on this hub")],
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
        [(PARENT, "gitops/root (named by the child's argocd.argoproj.io/instance label) may manage it")],
    ),
    "label-counts-beside-a-copied-tracking-id": (
        [
            _child(
                labels={"argocd.argoproj.io/instance": "root"},
                tracking_id="other:argoproj.io/Application:gitops/other",
            ),
            _app("root", OTHER_RESOURCE),
        ],
        [(PARENT, "gitops/root (named by the child's argocd.argoproj.io/instance label) may manage it")],
    ),
    # With annotation+label tracking the label is a copy, cut to 63 characters and to the last letter or digit.
    **{
        f"label-is-the-{case}-of-the-tracking-id": (
            [
                _child(labels={"argocd.argoproj.io/instance": label}, tracking_id=f"{instance}:{SELF_TRACKING_ID}"),
                _app(instance.rpartition("_")[2], OTHER_RESOURCE, **OFF),
            ],
            [(PARENT, f"names the parent {label}, which was not found on this hub")] if refused else [],
        )
        for case, instance, label, refused in (
            ("63-character-cut", "r" * 70, "r" * 63, False),
            ("63-character-cut-without-its-trailing-dash", "r" * 62 + "-" + "r" * 7, "r" * 62, False),
            ("63-character-cut-with-a-namespace", "gitops_" + "r" * 63, "gitops_" + "r" * 56, False),
            ("shorter-prefix", "r" * 70, "r" * 62, True),
            ("prefix-of-a-short-name", "root", "roo", True),
            ("uncut-prefix-of-63-characters", "r" * 63, "r" * 62, True),
        )
    },
    # Two marks that name different parents are two claims.
    "own-tracking-id-beside-a-label-for-an-undiscovered-parent": (
        [_child(labels={"argocd.argoproj.io/instance": "active"}, tracking_id=f"child:{SELF_TRACKING_ID}")],
        [(PARENT, "names the parent active, which was not found on this hub")],
    ),
    # The default key of label tracking. Helm sets it too, so without that Application it says nothing.
    "generic-label-names-syncing-application": (
        [_child(labels={"app.kubernetes.io/instance": "root"}), _app("root", OTHER_RESOURCE)],
        [(PARENT, "gitops/root (named by the child's app.kubernetes.io/instance label) may manage it")],
    ),
    "generic-label-names-application-without-autosync": (
        [_child(labels={"app.kubernetes.io/instance": "root"}), _app("root", OTHER_RESOURCE, **OFF)],
        [],
    ),
    "generic-label-names-no-application": ([_child(labels={"app.kubernetes.io/instance": "helm-release"})], []),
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


CARRIERS = {
    "tracking-id": "argocd.argoproj.io/tracking-id annotation",
    "label": "argocd.argoproj.io/instance label",
    "generic-label": "app.kubernetes.io/instance label",
}
# id: {carrier: instance in it}
MARKS: dict[str, dict[str, str]] = {
    "none": {},
    **{
        f"{carrier}={instance}": {carrier: instance}
        for carrier in CARRIERS
        for instance in ("root", "child", "gitops_root", "platform_root", "gitops_child")
    },
    # Two claims: qualified and plain, on the hub or not, the same parent or another one.
    **{
        f"tracking-id={tracked_by},label={label}": {"tracking-id": tracked_by, "label": label}
        for tracked_by, label in product(("root", "platform_root", "gone", "platform_gone"), repeat=2)
    },
    "tracking-id=gone,generic-label=root": {"tracking-id": "gone", "generic-label": "root"},
    "label=gone,generic-label=root": {"label": "gone", "generic-label": "root"},
}
LISTS = "lists the child"
NAMESAKE_STATES = (None, *product(("off", "syncing"), (LISTS, "does not")))


def _marked_child(marks: dict[str, str]) -> dict[str, Any]:
    tracked_by = marks.get("tracking-id")
    return _child(
        tracking_id=None if tracked_by is None else f"{tracked_by}:{SELF_TRACKING_ID}",
        labels={
            CARRIERS[carrier].split()[0]: instance for carrier, instance in marks.items() if carrier != "tracking-id"
        },
    )


def _expected_parent_message(
    marks: dict[str, str], found: dict[tuple[str, str], tuple[str, str]], whole_hub: bool
) -> str | None:
    """The rules of #638, stated on the row and not on the Applications built from it."""

    def names(instance: str, identity: tuple[str, str]) -> bool:
        return instance in (identity[1], "_".join(identity))

    problems, remedies = [], []
    # 1. An auto-syncing Application that lists the child, or that any mark can mean, blocks.
    parents = []
    for identity, (sync, shown) in sorted(found.items()):
        why = [f"named by the child's {CARRIERS[carrier]}" for carrier in marks if names(marks[carrier], identity)]
        why = sorted(why + (["lists the child in status.resources"] if shown == LISTS else []))
        if sync == "syncing" and why:
            parents.append(f"{'/'.join(identity)} ({', '.join(why)})")
    if parents:
        problems.append(
            f"auto-syncing Application {', '.join(parents)} may manage it and turn its auto-sync back on after the pause"
        )
        remedies.append(
            "turn off auto-sync on each auto-syncing Application named here (an ignoreDifferences rule is not enough)"
        )
    # 2. Without a claim there is nothing more to check. The generic label is no claim.
    # The tracking ID and the Argo CD label are a claim each; the same name in both is one claim.
    claims: dict[str, list[str]] = {}
    for carrier in ("tracking-id", "label"):
        if carrier in marks:
            claims.setdefault(marks[carrier], []).append(CARRIERS[carrier].split()[0])
    # 3. A qualified claim needs its Application. 4. A plain claim needs the whole hub too.
    unresolved = [
        claim
        for claim in claims
        if not any(names(claim, identity) for identity in (("gitops", "child"), *found))
        or ("_" not in claim and not whole_hub)
    ]
    parents_named = " and ".join(claim.replace("_", "/") for claim in unresolved)
    carriers = " and ".join(key for claim in unresolved for key in claims[claim])
    one, two = len(unresolved) == 1, len(unresolved) == 2
    if one or two:
        problems.append(
            f"its Argo CD tracking metadata names the parent{'s' if two else ''} {parents_named}, which "
            + (
                f"{'was' if one else 'were'} not found on this hub"
                if whole_hub
                else "discovery limited to one namespace cannot identify"
            )
        )
        if_gone = "that parent no longer manages" if one else "those parents no longer manage"
        remedies.append(
            f"turn off the child's auto-sync at its source, or, if {if_gone} the child, remove {carriers} from it"
            if whole_hub
            else "unset acm_switchover_argocd.namespace, so that the next check covers the whole hub, or turn off the "
            "child's auto-sync at its source"
        )
    if not problems:
        return None
    return (
        f"Application gitops/child is not safe to pause: {'; and '.join(problems)}. "
        f"Remediate: {'; and '.join(remedies)}. Then retry the switchover."
    )


def _rows(marks: dict[str, str]):
    """Yield {identity: state} of the two Applications the marks can mean besides the child."""
    own_name = any(instance.endswith("child") for instance in marks.values())
    namesakes = (
        (("control", "child"), ("platform", "child")) if own_name else (("gitops", "root"), ("platform", "root"))
    )
    for states in product(NAMESAKE_STATES, repeat=2):
        yield {identity: state for identity, state in zip(namesakes, states) if state is not None}


def _inventory(marks: dict[str, str], found: dict[tuple[str, str], tuple[str, str]]) -> list[dict[str, Any]]:
    apps = [_marked_child(marks)]
    for (namespace, name), (sync, shown) in found.items():
        resources = [OTHER_RESOURCE, _lists("child")] if shown == LISTS else [OTHER_RESOURCE]
        apps.append(_app(name, *resources, namespace=namespace, automated=True if sync == "syncing" else None))
    return apps


def _in_one_namespace(found: dict[tuple[str, str], tuple[str, str]]) -> dict[tuple[str, str], tuple[str, str]]:
    return {identity: state for identity, state in found.items() if identity[0] == "gitops"}


@FORM_FACTORS
@pytest.mark.parametrize("whole_hub", [True, False], ids=["whole-hub", "one-namespace"])
@pytest.mark.parametrize("case", MARKS)
def test_parent_decision_for_every_combination_of_evidence(case, whole_hub, blockers_of):
    """marks x two namesakes x discovery: decision and full message."""
    marks = MARKS[case]
    wrong = []
    for on_hub in _rows(marks):
        found = on_hub if whole_hub else _in_one_namespace(on_hub)
        message = _expected_parent_message(marks, found, whole_hub)
        expected = [] if message is None else [("gitops/child", PARENT, message)]
        blockers = blockers_of(_inventory(marks, found), whole_hub=whole_hub)
        decisions = [blocker for blocker in blockers if blocker[0] == "gitops/child"]
        if decisions != expected:
            wrong.append((found, decisions, expected))
    assert not wrong, f"{len(wrong)} wrong decisions, first: {wrong[0]}"


@FORM_FACTORS
@pytest.mark.parametrize("first_check_whole_hub", [True, False], ids=["whole-hub", "one-namespace"])
@pytest.mark.parametrize("case", MARKS)
def test_doing_what_the_message_says_lifts_the_block(case, first_check_whole_hub, blockers_of):
    """One message is enough, except that a check of one namespace can only ask for the whole hub."""
    for on_hub in _rows(MARKS[case]):
        marks, on_hub, whole_hub = dict(MARKS[case]), dict(on_hub), first_check_whole_hub
        for _attempt in range(1 if first_check_whole_hub else 2):
            found = on_hub if whole_hub else _in_one_namespace(on_hub)
            for _identity, _reason, message in blockers_of(_inventory(marks, found), whole_hub=whole_hub):
                for identity, (_sync, shown) in found.items():
                    if f"{'/'.join(identity)} (" in message:
                        on_hub[identity] = ("off", shown)
                removed = message.partition(" the child, remove ")[2]
                marks = {
                    carrier: instance
                    for carrier, instance in marks.items()
                    if CARRIERS[carrier].split()[0] not in removed
                }
                whole_hub = whole_hub or "unset acm_switchover_argocd.namespace" in message
        found = on_hub if whole_hub else _in_one_namespace(on_hub)
        assert blockers_of(_inventory(marks, found), whole_hub=whole_hub) == []


@FORM_FACTORS
@pytest.mark.parametrize("parent_syncs", [None, False, True], ids=["no-namesake", "namesake-off", "namesake-syncs"])
@pytest.mark.parametrize("length", [61, 62, 63])
def test_a_label_that_is_the_namespace_of_the_tracking_id_is_also_a_plain_name(blockers_of, length, parent_syncs):
    """Argo CD cuts <namespace>_<name> to 63 characters, which can leave the namespace: the name of another parent."""
    namespace = "n" * length
    child = _app(
        "child",
        ACM_RESOURCE,
        namespace=namespace,
        tracking_id=f"{namespace}_old:argoproj.io/Application:{namespace}/child",
        labels={"argocd.argoproj.io/instance": namespace},
    )
    visible = [child, _app("old", OTHER_RESOURCE, namespace=namespace, **OFF)]
    on_hub = list(visible)
    if parent_syncs is not None:
        on_hub.append(_app(namespace, OTHER_RESOURCE, namespace="gitops", automated=parent_syncs or None))

    [(identity, reason, message)] = blockers_of(visible, whole_hub=False)
    assert (identity, reason) == (f"{namespace}/child", PARENT)
    assert f"names the parent {namespace}, which discovery limited to one namespace cannot identify" in message
    assert "unset acm_switchover_argocd.namespace" in message

    messages = [message for _identity, _reason, message in blockers_of(on_hub, whole_hub=True)]
    if parent_syncs:
        assert f"auto-syncing Application gitops/{namespace} (named by the child's" in messages[0]
    elif parent_syncs is None and length == 61:
        # Not the shortened tracking ID, which is <namespace>_o here, so it is a second claim.
        assert f"names the parent {namespace}, which was not found on this hub" in messages[0]
    else:
        assert messages == []
