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

# Tracking metadata Argo CD writes on a child Application, naming its parent. The label is the
# custom key from the Argo CD documentation. The default key, app.kubernetes.io/instance, is
# not used: Helm charts set it too, so it does not prove a parent.
ARGOCD_APP_GROUP = "argoproj.io"
ARGOCD_TRACKING_ID_ANNOTATION = "argocd.argoproj.io/tracking-id"
ARGOCD_INSTANCE_LABEL = "argocd.argoproj.io/instance"


@dataclass(frozen=True)
class _ApplicationClassification:
    """What the pause decisions need to know about one Application."""

    app: dict
    identity: tuple[str, str]
    autosync_enabled: bool
    acm_resource_count: int
    # False when status.resources is missing, empty, or has a malformed entry.
    acm_impact_known: bool
    # (namespace, name) of each Application in this Application's status.resources.
    listed_applications: frozenset[tuple[str, str]]
    # (namespace, name) of the parent in the tracking metadata; namespace None when not given.
    claimed_parent: Optional[tuple[Optional[str], str]]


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


def _claimed_parent(app: dict, listed_applications: frozenset) -> Optional[tuple[Optional[str], str]]:
    """Return the parent Application named by this Application's own tracking metadata.

    The tracking ID is ``<app>:<group>/<kind>:<namespace>/<name>`` and counts only when the
    part after the first colon is this Application: a copied annotation is not evidence. The
    label is read only without a valid tracking ID, because Argo CD treats it as informational
    (and truncates it) when it writes both. ``<app>`` is ``<name>``, or ``<namespace>_<name>``
    for an Application outside the control-plane namespace (Argo CD v2.13.1, v3.1.0, v3.2.0:
    util/argo/resource_tracking.go and InstanceName). Kubernetes names contain no underscore.

    A plain ``<name>`` is resolved with ``status.controllerNamespace``, which Argo CD reports since
    v2.8. That is the controller of the child, and another Argo CD instance can have written the
    claim, so it does not prove that the Application manages itself: a self-managed Application is
    also in its own resource list. The namespace is None when it is not known.
    """
    metadata = app.get("metadata") or {}
    namespace, name = _app_identity(app)
    annotations = metadata.get("annotations")
    labels = metadata.get("labels")
    tracking_id = annotations.get(ARGOCD_TRACKING_ID_ANNOTATION) if isinstance(annotations, dict) else None
    label = labels.get(ARGOCD_INSTANCE_LABEL) if isinstance(labels, dict) else None

    instance = label
    if isinstance(tracking_id, str):
        tracked_by, _, tracked_object = tracking_id.partition(":")
        if tracked_by and tracked_object == f"{ARGOCD_APP_GROUP}/Application:{namespace}/{name}":
            instance = tracked_by
    if not isinstance(instance, str) or not instance:
        return None
    parent_namespace, separator, parent_name = instance.partition("_")
    if separator:
        return parent_namespace, parent_name
    controller_namespace = (app.get("status") or {}).get("controllerNamespace")
    if not isinstance(controller_namespace, str) or not controller_namespace:
        return None, instance
    claim = (controller_namespace, instance)
    return (None, instance) if claim == (namespace, name) and claim not in listed_applications else claim


def _classify_application(app: dict) -> _ApplicationClassification:
    """Evaluate one Application once, for blocker detection and target selection alike."""
    resources = _status_resources(app) or []
    entries = [resource for resource in resources if isinstance(resource, dict)]
    listed_applications = frozenset(
        (resource["namespace"], resource["name"])
        for resource in entries
        if resource.get("group") == ARGOCD_APP_GROUP
        and resource.get("kind") == "Application"
        and isinstance(resource.get("namespace"), str)
        and isinstance(resource.get("name"), str)
    )
    return _ApplicationClassification(
        app=app,
        identity=_app_identity(app),
        autosync_enabled=is_autosync_enabled(app),
        acm_resource_count=sum(1 for resource in entries if _resource_touches_acm(resource)),
        acm_impact_known=bool(resources) and not any(_resource_is_malformed(resource) for resource in resources),
        listed_applications=listed_applications,
        claimed_parent=_claimed_parent(app, listed_applications),
    )


def _claim_names(claim: Optional[tuple[Optional[str], str]], identity: tuple[str, str]) -> bool:
    """Return True if a claimed parent can be the Application with this identity.

    A claim whose namespace is not known matches the name in every namespace.
    """
    return claim is not None and claim[1] == identity[1] and claim[0] in (None, identity[0])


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


def _syncing_parent_message(namespace: str, name: str, parents: str) -> str:
    return (
        f"Application {namespace}/{name} is a child of auto-syncing Application {parents}; the parent can turn "
        "the child's auto-sync back on after the pause. Remediate: turn off auto-sync on the parent Application, "
        "then retry the switchover. An ignoreDifferences rule on the parent does not lift this block, because "
        "the tool cannot see its effect."
    )


def _undiscovered_parent_message(namespace: str, name: str, parent: str) -> str:
    return (
        f"Application {namespace}/{name} names Application {parent} as its parent in its Argo CD tracking metadata, "
        "but discovery on this hub did not return that parent, so it is unknown whether the parent can turn the "
        "child's auto-sync back on after the pause. Remediate: turn off the child's auto-sync at its source, or "
        "remove the tracking metadata if that parent no longer manages it, then retry the switchover."
    )


def _parent_application_message(
    child: _ApplicationClassification, applications: list[_ApplicationClassification]
) -> Optional[str]:
    """Return why a parent Application makes pausing this child unsafe, or None."""
    namespace, name = child.identity
    claim = child.claimed_parent
    others = [application for application in applications if application.identity != child.identity]
    syncing_parents = sorted(
        "/".join(application.identity)
        for application in others
        if application.autosync_enabled
        and (child.identity in application.listed_applications or _claim_names(claim, application.identity))
    )
    if syncing_parents:
        return _syncing_parent_message(namespace, name, ", ".join(syncing_parents))
    # Its own name alone does not show that an Application manages itself: a parent in the
    # control-plane namespace can have the same name.
    manages_itself = claim == child.identity or (claim == (None, name) and child.identity in child.listed_applications)
    if claim is None or manages_itself or any(_claim_names(claim, application.identity) for application in others):
        return None
    parent = f"{claim[0]}/{claim[1]}" if claim[0] else f"{claim[1]} (namespace unknown)"
    return _undiscovered_parent_message(namespace, name, parent)


def find_argocd_pause_blockers(applications: list[dict]) -> list[dict]:
    """Return Applications of one hub that make managed auto-sync pause unsafe."""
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
            message = _parent_application_message(application, classified)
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
