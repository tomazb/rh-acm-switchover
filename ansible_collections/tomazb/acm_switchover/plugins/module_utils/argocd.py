"""Shared Argo CD helpers for ACM switchover collection."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, Optional

from ansible_collections.tomazb.acm_switchover.plugins.module_utils.constants import (
    ARGOCD_ACM_KINDS,
    ARGOCD_ACM_NAMESPACE_PATTERN,
    ARGOCD_ACM_NAMESPACES,
)

ACM_NAMESPACES = ARGOCD_ACM_NAMESPACES
ACM_NAMESPACE_REGEX = re.compile(ARGOCD_ACM_NAMESPACE_PATTERN)
ACM_KINDS = ARGOCD_ACM_KINDS
PAUSE_BLOCK_REASON_APPLICATIONSET_MANAGED = "applicationset-managed"
PAUSE_BLOCK_REASON_PARENT_APPLICATION_MANAGED = "parent-application-managed"
PAUSE_BLOCK_REASON_UNKNOWN_ACM_IMPACT = "unknown-acm-impact"

ARGOCD_APP_GROUP = "argoproj.io"

# Marks Argo CD writes on a child Application, naming its parent. The second label is the default
# key of label tracking. Helm charts set it too, so it can raise a suspicion, but the parent it
# names does not have to exist.
ARGOCD_TRACKING_ID_ANNOTATION = "argocd.argoproj.io/tracking-id"
ARGOCD_INSTANCE_LABEL = "argocd.argoproj.io/instance"
GENERIC_INSTANCE_LABEL = "app.kubernetes.io/instance"
_INSTANCE_LABELS = (ARGOCD_INSTANCE_LABEL, GENERIC_INSTANCE_LABEL)


@dataclass(frozen=True)
class _ApplicationClassification:
    """What the pause decisions need to know about one Application."""

    app: dict
    identity: tuple[str, str]
    autosync_enabled: bool
    acm_resource_count: int
    # False when status.resources is missing, empty, or has a malformed entry.
    acm_impact_known: bool
    # (namespace, name) of each Application in status.resources.
    listed_applications: frozenset[tuple[str, str]]
    # Annotation or label -> (namespace, name) of the parent it names; namespace None when not given.
    parent_marks: dict[str, tuple[Optional[str], str]]


def _app_identity(app: dict) -> tuple[str, str]:
    metadata = app.get("metadata", {}) or {}
    return metadata.get("namespace", ""), metadata.get("name", "")


def _sync_policy(app: dict) -> dict:
    return dict((app.get("spec", {}) or {}).get("syncPolicy") or {})


def is_autosync_enabled(app: dict) -> bool:
    """Return True when the Application syncs automatically.

    ``automated: {enabled: false}`` is off. An absent or null ``enabled`` is on, as in Argo CD,
    and so is any other value, because the CRD allows only a boolean there.
    """
    automated = _sync_policy(app).get("automated")
    if automated is None:
        return False
    return not (isinstance(automated, dict) and automated.get("enabled") is False)


def _status_resources(app: dict) -> Optional[list]:
    resources = (app.get("status", {}) or {}).get("resources")
    if not isinstance(resources, list) or not resources:
        return None
    return resources


def _resource_touches_acm(resource: dict) -> bool:
    """Return True if this status.resources[] entry touches ACM (namespace or kind)."""
    kind = resource.get("kind")
    namespace = resource.get("namespace")
    if isinstance(kind, str) and kind in ACM_KINDS:
        return True
    if not isinstance(namespace, str):
        return False
    return namespace.strip() in ACM_NAMESPACES or ACM_NAMESPACE_REGEX.match(namespace.strip()) is not None


def _resource_is_malformed(resource: Any) -> bool:
    """Return True if this status.resources[] entry cannot be judged."""
    if not isinstance(resource, dict):
        return True
    kind = resource.get("kind")
    namespace = resource.get("namespace")
    if not isinstance(kind, str) or not kind.strip():
        return True
    return namespace is not None and not isinstance(namespace, str)


def _parent_marks(app: dict) -> dict[str, tuple[Optional[str], str]]:
    """Return the parent Application that each tracking mark on this Application names.

    The tracking ID is ``<app>:<group>/<kind>:<namespace>/<name>`` and counts only when the
    part after the first colon is this Application: a copied annotation is not evidence.
    ``<app>`` is ``<name>``, or ``<namespace>_<name>`` for an Application outside the
    control-plane namespace (Argo CD v2.13.1, v3.1.0, v3.2.0: util/argo/resource_tracking.go
    and InstanceName). Kubernetes names contain no underscore. A plain ``<name>`` does not say
    which Argo CD instance wrote it.
    """
    metadata = app.get("metadata") or {}
    namespace, name = _app_identity(app)
    annotations = metadata.get("annotations")
    labels = metadata.get("labels")
    tracking_id = annotations.get(ARGOCD_TRACKING_ID_ANNOTATION) if isinstance(annotations, dict) else None
    marks = {key: labels.get(key) for key in _INSTANCE_LABELS} if isinstance(labels, dict) else {}
    if isinstance(tracking_id, str):
        tracked_by, _separator, tracked_object = tracking_id.partition(":")
        if tracked_object == f"{ARGOCD_APP_GROUP}/Application:{namespace}/{name}":
            marks[ARGOCD_TRACKING_ID_ANNOTATION] = tracked_by

    parents: dict[str, tuple[Optional[str], str]] = {}
    for key, instance in marks.items():
        if isinstance(instance, str) and instance:
            parent_namespace, separator, parent_name = instance.partition("_")
            parents[key] = (parent_namespace, parent_name) if separator else (None, instance)
    return parents


def _classify_application(app: dict) -> _ApplicationClassification:
    """Evaluate one Application once, for blocker detection and target selection alike."""
    resources = _status_resources(app) or []
    entries = [resource for resource in resources if isinstance(resource, dict)]
    return _ApplicationClassification(
        app=app,
        identity=_app_identity(app),
        autosync_enabled=is_autosync_enabled(app),
        acm_resource_count=sum(1 for resource in entries if _resource_touches_acm(resource)),
        acm_impact_known=bool(resources) and not any(_resource_is_malformed(resource) for resource in resources),
        listed_applications=frozenset(
            (resource["namespace"], resource["name"])
            for resource in entries
            if resource.get("group") == ARGOCD_APP_GROUP
            and resource.get("kind") == "Application"
            and isinstance(resource.get("namespace"), str)
            and isinstance(resource.get("name"), str)
        ),
        parent_marks=_parent_marks(app),
    )


def is_acm_touching_application(app: dict) -> bool:
    """Return True if any resource in the Application's status touches an ACM namespace or kind."""
    return count_acm_resources(app) > 0


def count_acm_resources(app: dict) -> int:
    """Return the number of Application status resources that touch ACM."""
    return _classify_application(app).acm_resource_count


def filter_acm_applications(applications: list[dict]) -> list[dict]:
    """Return only applications that manage ACM resources.

    The decision rests on the resource list Argo CD last reported in ``status.resources``. An
    Application whose source changed since then is judged by the old list.
    """
    filtered = []
    for application in map(_classify_application, applications):
        if application.acm_resource_count > 0:
            annotated = dict(application.app)
            annotated["acm_resource_count"] = application.acm_resource_count
            annotated["autosync_enabled"] = application.autosync_enabled
            annotated["namespace"], annotated["name"] = application.identity
            filtered.append(annotated)
    return filtered


def _applicationset_owner_name(app: dict) -> str:
    for ref in app.get("metadata", {}).get("ownerReferences", []):
        if ref.get("kind") == "ApplicationSet":
            return ref.get("name") or "<unknown>"
    return "<unknown>"


def _unknown_impact_message(namespace: str, name: str) -> str:
    return (
        f"Application {namespace}/{name} has auto-sync enabled but status.resources is missing, empty, or malformed, "
        "so the tool cannot determine whether it touches ACM resources. Refresh or sync the Application "
        "until Argo CD reports its resources, or inspect and pause it manually before retrying."
    )


def _applicationset_message(namespace: str, name: str, parent: str) -> str:
    return (
        f"Application {namespace}/{name} is managed by ApplicationSet {parent}; patching the child Application "
        "can be reverted by the ApplicationSet controller. Remediate: pause/update the ApplicationSet or its "
        "generator/template, then retry the switchover."
    )


def _parent_claims(marks: dict[str, tuple[Optional[str], str]]) -> dict[str, list[str]]:
    """Return each parent the child claims to have, as Argo CD writes it, with the marks that name it.

    The tracking ID and the Argo CD label can name different parents, for example after a change of the
    tracking method, and Argo CD follows the one that its tracking method reads. So each is a claim.
    The label is a copy only when it is the instance of the tracking ID, which Argo CD cuts to 63
    characters and then to the last letter or digit (v2.14.10, v3.2.0: SetAppInstance in
    util/argo/resource_tracking.go). The generic label is no claim: Helm sets it too.
    """
    instances = {key: "_".join(part for part in parent if part is not None) for key, parent in marks.items()}
    tracked_by = instances.get(ARGOCD_TRACKING_ID_ANNOTATION)
    label = instances.get(ARGOCD_INSTANCE_LABEL)
    if tracked_by is not None and len(tracked_by) > 63 and label == tracked_by[:63].rstrip("-_."):
        label = tracked_by
    claims: dict[str, list[str]] = {}
    for key, instance in ((ARGOCD_TRACKING_ID_ANNOTATION, tracked_by), (ARGOCD_INSTANCE_LABEL, label)):
        if instance is not None:
            claims.setdefault(instance, []).append(key)
    return claims


def _names(parent: tuple[Optional[str], str], identity: tuple[str, str]) -> bool:
    """Return True if a mark can mean the Application with this identity: a plain name means every namesake."""
    return parent[1] == identity[1] and parent[0] in (None, identity[0])


def _parent_evidence(child: _ApplicationClassification, other: _ApplicationClassification) -> str:
    """Return why another Application may manage this child, or an empty string."""
    evidence = [
        f"named by the child's {key} {'annotation' if key == ARGOCD_TRACKING_ID_ANNOTATION else 'label'}"
        for key, parent in child.parent_marks.items()
        if _names(parent, other.identity)
    ]
    if child.identity in other.listed_applications:
        evidence.append("lists the child in status.resources")
    return ", ".join(sorted(evidence))


def _parent_application_message(
    child: _ApplicationClassification, applications: list[_ApplicationClassification], whole_hub: bool
) -> Optional[str]:
    """Return why a parent Application makes pausing this child unsafe, or None.

    A resource list or a mark can only raise a suspicion, because an unrelated Application can have
    both. What clears a child is the inventory of the whole hub, in which no Application that may
    be its parent syncs. One message gives every reason, so that following it is enough.
    """
    problems = []
    remedies = []
    evidence = {
        "/".join(other.identity): _parent_evidence(child, other)
        for other in applications
        if other.autosync_enabled and other.identity != child.identity
    }
    parents = ", ".join(f"{parent} ({why})" for parent, why in sorted(evidence.items()) if why)
    if parents:
        problems.append(
            f"auto-syncing Application {parents} may manage it and turn its auto-sync back on after the pause"
        )
        remedies.append(
            "turn off auto-sync on each auto-syncing Application named here (an ignoreDifferences rule is not enough)"
        )

    unresolved = {}
    for instance, marks in _parent_claims(child.parent_marks).items():
        named = [child.parent_marks[mark] for mark in marks]
        # A shortened label can be the namespace alone, which is a plain name too.
        plain = [name for namespace, name in named if namespace is None]
        # The child counts: an Application can manage itself.
        if not any(_names(named[0], application.identity) for application in applications):
            unresolved[instance.replace("_", "/", 1)] = marks
        elif plain and not whole_hub:
            unresolved[plain[0]] = marks
    if unresolved:
        many = len(unresolved) > 1
        claimed = f"its Argo CD tracking metadata names the parent{'s' if many else ''} {' and '.join(unresolved)}"
        if not whole_hub:
            problems.append(f"{claimed}, which discovery limited to one namespace cannot identify")
            remedies.append(
                "unset acm_switchover_argocd.namespace, so that the next check covers the whole hub, "
                "or turn off the child's auto-sync at its source"
            )
        else:
            problems.append(f"{claimed}, which {'were' if many else 'was'} not found on this hub")
            remedies.append(
                "turn off the child's auto-sync at its source, or, if "
                f"{'those parents no longer manage' if many else 'that parent no longer manages'} the child, remove "
                f"{' and '.join(key for marks in unresolved.values() for key in marks)} from it"
            )
    if not problems:
        return None
    return (
        f"Application {'/'.join(child.identity)} is not safe to pause: {'; and '.join(problems)}. "
        f"Remediate: {'; and '.join(remedies)}. Then retry the switchover."
    )


def find_argocd_pause_blockers(applications: list[dict], *, whole_hub: bool) -> list[dict]:
    """Return Applications of one hub that make managed auto-sync pause unsafe.

    ``whole_hub`` says whether the list has every Application of the hub. A caller that cannot
    promise that passes False.
    """
    classified = [_classify_application(app) for app in applications]
    blockers = []
    for application in classified:
        namespace, name = application.identity

        # Block ApplicationSet-managed ACM apps regardless of current autosync state —
        # the ApplicationSet controller can re-enable autosync even after a manual patch.
        if has_applicationset_owner(application.app) and application.acm_resource_count > 0:
            reason = PAUSE_BLOCK_REASON_APPLICATIONSET_MANAGED
            message = _applicationset_message(namespace, name, _applicationset_owner_name(application.app))
        elif not application.autosync_enabled:
            continue
        elif not application.acm_impact_known:
            reason = PAUSE_BLOCK_REASON_UNKNOWN_ACM_IMPACT
            message = _unknown_impact_message(namespace, name)
        elif application.acm_resource_count > 0:
            reason = PAUSE_BLOCK_REASON_PARENT_APPLICATION_MANAGED
            message = _parent_application_message(application, classified, whole_hub)
        else:
            continue

        if message is not None:
            blockers.append({"namespace": namespace, "name": name, "reason": reason, "message": message})
    return blockers


def has_applicationset_owner(app: dict) -> bool:
    """Return True if app is owned by an ApplicationSet (patching may be reverted by the controller)."""
    for ref in app.get("metadata", {}).get("ownerReferences", []):
        if ref.get("kind") == "ApplicationSet":
            return True
    return False
