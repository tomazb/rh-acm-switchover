"""
Argo CD detection and management for ACM switchover.

Supports both operator install (argocds.argoproj.io) and vanilla Argo CD
(applications.argoproj.io only). Pause/resume auto-sync only for Applications
that touch ACM namespaces/kinds to prevent GitOps drift during switchover.
"""

import logging
import re
import uuid
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from kubernetes.client.rest import ApiException

from lib.constants import (
    ACM_NAMESPACE,
    BACKUP_NAMESPACE,
    GLOBAL_SET_NAMESPACE,
    LOCAL_CLUSTER_NAME,
    MCE_NAMESPACE,
    OBSERVABILITY_NAMESPACE,
)
from lib.exceptions import ValidationError
from lib.kube_client import KubeClient
from lib.strict_read import StrictReadStatus
from lib.utils import dry_run_skip
from lib.validation import (
    K8S_NAME_MAX_LENGTH,
    K8S_NAME_PATTERN,
    K8S_NAMESPACE_MAX_LENGTH,
    K8S_NAMESPACE_PATTERN,
    InputValidator,
)

logger = logging.getLogger("acm_switchover")

# Argo CD Application CRD
ARGOCD_APP_GROUP = "argoproj.io"
ARGOCD_APP_VERSION = "v1alpha1"
ARGOCD_APP_PLURAL = "applications"
ARGOCD_INSTANCE_CRD_PLURAL = "argocds"

# Annotation key for our pause marker (must match the Ansible argocd_manage role)
ARGOCD_PAUSED_BY_ANNOTATION = "acm-switchover.argoproj.io/paused-by"

# Tracking metadata Argo CD writes on a child Application, naming its parent. The label is the
# custom key from the Argo CD documentation. The default key, app.kubernetes.io/instance, is
# not used: Helm charts set it too, so it does not prove a parent.
ARGOCD_TRACKING_ID_ANNOTATION = "argocd.argoproj.io/tracking-id"
ARGOCD_INSTANCE_LABEL = "argocd.argoproj.io/instance"

# ACM namespace regex (must match scripts/lib-common.sh)
# Built from lib.constants to stay in sync with canonical namespace definitions.
ARGOCD_ACM_NS_REGEX = re.compile(
    r"^("
    + re.escape(ACM_NAMESPACE)
    + r"($|-.*)|"
    + re.escape(BACKUP_NAMESPACE)
    + r"$|"
    + re.escape(OBSERVABILITY_NAMESPACE)
    + r"$|"
    + re.escape(GLOBAL_SET_NAMESPACE)
    + r"$|"
    + re.escape(MCE_NAMESPACE)
    + r"$|"
    + re.escape(LOCAL_CLUSTER_NAME)
    + r")$"
)

# ACM kinds that matter for switchover (must match scripts/lib-common.sh)
ARGOCD_ACM_KINDS = frozenset(
    {
        "MultiClusterHub",
        "MultiClusterEngine",
        "MultiClusterObservability",
        "ManagedCluster",
        "ManagedClusterSet",
        "ManagedClusterSetBinding",
        "Placement",
        "PlacementBinding",
        "Policy",
        "PolicySet",
        "BackupSchedule",
        "Restore",
        "DataProtectionApplication",
        "ClusterDeployment",
    }
)


@dataclass
class ArgocdDiscoveryResult:
    """Result of Argo CD installation detection."""

    has_applications_crd: bool
    has_argocds_crd: bool
    argocd_instances: List[Dict[str, str]] = field(default_factory=list)
    install_type: str = "none"  # "operator" | "vanilla" | "unknown" | "none"


@dataclass
class AppImpact:
    """An Application that touches ACM resources."""

    namespace: str
    name: str
    resource_count: int
    app: Dict[str, Any]


@dataclass
class ArgocdPauseBlocker:
    """An Application that makes managed Argo CD pause unsafe."""

    namespace: str
    name: str
    reason: str
    message: str
    app: Optional[Dict[str, Any]] = None


@dataclass(frozen=True)
class _ApplicationClassification:
    """What the pause decisions need to know about one Application."""

    app: Dict[str, Any]
    identity: tuple[str, str]
    autosync_enabled: bool
    acm_resource_count: int
    # False when status.resources is missing, empty, or has a malformed entry.
    acm_impact_known: bool
    # (namespace, name) of each Application in status.resources, and whether the source has it.
    listed_applications: dict[tuple[str, str], bool]
    # (namespace, name) of the parent in the tracking metadata; namespace None when not given.
    claimed_parent: Optional[tuple[Optional[str], str]]


@dataclass
class PauseResult:
    """Result of pausing one Application."""

    namespace: str
    name: str
    original_sync_policy: Dict[str, Any]
    patched: bool
    patch_applied: Optional[bool] = False
    skip_reason: Optional[str] = None
    error: Optional[str] = None


@dataclass
class ResumeResult:
    """Result of resuming one Application."""

    namespace: str
    name: str
    restored: bool
    skip_reason: Optional[str] = None
    # Observation only, never a patch decision: whether the live Application had
    # auto-sync enabled when it was read. None means not observed (fetch failed).
    autosync_enabled: Optional[bool] = None


RESUME_SKIP_REASON_MARKER_MISSING = "marker missing or already resumed"
RESUME_SKIP_REASON_MARKER_MISMATCH = "marker mismatch (paused by different run)"
PAUSE_SKIP_REASON_AUTOSYNC_DISABLED = "auto-sync not enabled"
PAUSE_BLOCK_REASON_APPLICATIONSET_MANAGED = "applicationset-managed"
PAUSE_BLOCK_REASON_PARENT_APPLICATION_MANAGED = "parent-application-managed"
PAUSE_BLOCK_REASON_UNKNOWN_ACM_IMPACT = "unknown-acm-impact"


@dataclass
class ResumeSummary:
    """Aggregated result of restoring a batch of paused Applications.

    In dry-run nothing is patched and nothing leaves the register: ``restored``
    then counts simulated restores, and ``dry_run`` tells callers to phrase the
    outcome accordingly.
    """

    restored: int = 0
    already_resumed: int = 0
    failed: int = 0
    remaining_in_register: int = 0
    dry_run: bool = False

    @property
    def projected_remaining(self) -> int:
        """Entries that would be left in the register once this run's outcome is applied.

        Outside dry-run this is ``remaining_in_register`` itself, because
        restored and already-resumed entries are removed as they succeed. In
        dry-run nothing leaves the register, so subtract what a real run would
        have removed instead of reporting a count that contradicts ``restored``.
        """
        if not self.dry_run:
            return self.remaining_in_register
        return max(self.remaining_in_register - self.restored - self.already_resumed, 0)


def is_resume_noop(result: ResumeResult) -> bool:
    """Return True when resume did not patch because app is already resumed."""
    return (not result.restored) and (result.skip_reason == RESUME_SKIP_REASON_MARKER_MISSING)


def _format_exception_detail(exc: Exception) -> str:
    """Return a compact error string suitable for operator logs."""
    if isinstance(exc, ApiException):
        status = getattr(exc, "status", None)
        reason = getattr(exc, "reason", None)
        detail = f"{status} {reason}".strip()
        if detail:
            return detail
    return str(exc)


def _log_patch_failure(namespace: str, name: str, action: str, exc: Exception) -> str:
    """Log a consistent Argo CD patch failure and return the rendered detail."""
    detail = _format_exception_detail(exc)
    logger.warning(
        "Failed to patch Application %s/%s to %s: %s",
        namespace,
        name,
        action,
        detail,
    )
    return detail


def _pause_ground_truth_applied(app: Optional[Dict[str, Any]], run_id: str) -> bool:
    """Return True when a re-read Application proves this run's pause is applied."""
    if not app:
        return False
    annotations = (app.get("metadata") or {}).get("annotations") or {}
    sync_policy = (app.get("spec") or {}).get("syncPolicy") or {}
    autosync_disabled = "automated" not in sync_policy or sync_policy.get("automated") is None
    return autosync_disabled and annotations.get(ARGOCD_PAUSED_BY_ANNOTATION) == run_id


def _get_crd_presence(
    client: KubeClient,
    crd_name: str,
    *,
    required: bool,
    public_advisory: bool = False,
) -> Optional[bool]:
    """Return CRD presence, or None if an optional lookup failed unexpectedly."""
    try:
        get_custom_resource = client.get_custom_resource_advisory if public_advisory else client.get_custom_resource
        crd = get_custom_resource(
            group="apiextensions.k8s.io",
            version="v1",
            plural="customresourcedefinitions",
            name=crd_name,
        )
        return crd is not None
    except ApiException as e:
        if e.status == 404:
            if not public_advisory:
                logger.debug("Argo CD CRD was not found")
            return False
        if not public_advisory:
            logger.warning("Unexpected API error while checking an Argo CD CRD")
        if required:
            raise
    except Exception:
        if not public_advisory:
            logger.warning("Failed to check an Argo CD CRD")
        if required:
            raise
    return None


def detect_argocd_installation(
    client: KubeClient,
    *,
    public_advisory: bool = False,
) -> ArgocdDiscoveryResult:
    """
    Detect Argo CD installation (operator and/or vanilla).

    Checks for applications.argoproj.io CRD (required for any check) and
    optionally argocds.argoproj.io for operator install.

    Args:
        client: KubeClient for the cluster.

    Returns:
        ArgocdDiscoveryResult with CRD presence and instance list.
    """
    has_app = _get_crd_presence(
        client,
        "applications.argoproj.io",
        required=True,
        public_advisory=public_advisory,
    )
    has_argocds_present = _get_crd_presence(
        client,
        "argocds.argoproj.io",
        required=False,
        public_advisory=public_advisory,
    )
    has_argocds = bool(has_argocds_present)
    install_type_override = None
    if has_argocds_present is None:
        if not public_advisory:
            logger.warning("Could not determine ArgoCD CRDs presence; install type will be 'unknown'")
        install_type_override = "unknown"
    instances: List[Dict[str, str]] = []
    if not has_app:
        return ArgocdDiscoveryResult(
            has_applications_crd=False,
            has_argocds_crd=has_argocds,
            install_type="none",
        )

    if has_argocds:
        try:
            list_custom_resources = (
                client.list_custom_resources_advisory if public_advisory else client.list_custom_resources
            )
            argocds = list_custom_resources(
                group=ARGOCD_APP_GROUP,
                version=ARGOCD_APP_VERSION,
                plural=ARGOCD_INSTANCE_CRD_PLURAL,
                namespace=None,
            )
            for a in argocds:
                meta = a.get("metadata", {})
                instances.append(
                    {
                        "namespace": meta.get("namespace", ""),
                        "name": meta.get("name", ""),
                    }
                )
        except ApiException as e:
            if e.status != 404 and not public_advisory:
                logger.warning("Failed to list Argo CD instances; instance list may be incomplete")
            elif not public_advisory:
                logger.debug("Argo CD instances were not found")
        except Exception:
            if not public_advisory:
                logger.warning("Failed to list Argo CD instances; instance list may be incomplete")
        install_type = "operator"
    else:
        install_type = install_type_override or "vanilla"

    return ArgocdDiscoveryResult(
        has_applications_crd=True,
        has_argocds_crd=has_argocds,
        argocd_instances=instances,
        install_type=install_type,
    )


def _list_argocd_applications_once(
    client: KubeClient,
    namespace: Optional[str],
    *,
    public_advisory: bool = False,
) -> List[Dict[str, Any]]:
    """List Argo CD Applications for one namespace scope and surface real errors."""
    try:
        list_custom_resources = (
            client.list_custom_resources_advisory if public_advisory else client.list_custom_resources
        )
        return list_custom_resources(
            group=ARGOCD_APP_GROUP,
            version=ARGOCD_APP_VERSION,
            plural=ARGOCD_APP_PLURAL,
            namespace=namespace,
        )
    except ApiException as e:
        if e.status == 404:
            if not public_advisory:
                logger.debug("Argo CD Applications not found while listing resources")
            return []
        if not public_advisory:
            logger.warning(
                "Failed to list Argo CD Applications (status=%s)",
                e.status,
            )
        raise
    except Exception as e:
        if not public_advisory:
            logger.warning("Failed to list Argo CD Applications (error_type=%s)", type(e).__name__)
        raise


def list_argocd_applications(
    client: KubeClient,
    namespaces: Optional[List[str]] = None,
    *,
    public_advisory: bool = False,
) -> Optional[List[Dict[str, Any]]]:
    """
    List Argo CD Application resources.

    Args:
        client: KubeClient for the cluster.
        namespaces: If set, list only from these namespaces; else list cluster-wide.

    Returns:
        Application resource dicts, or None when cluster-wide discovery proves the API is unserved.

    Raises:
        ValidationError: When any supplied scoped namespace is invalid.
        RuntimeError: When cluster-wide discovery or listing cannot be verified.
        ApiException: When a scoped LIST fails with an API error other than 404.
    """
    if namespaces is not None:
        if not isinstance(namespaces, list):
            raise ValidationError("Argo CD discovery namespaces must be a list of namespace names.")
        for ns in namespaces:
            InputValidator.validate_kubernetes_namespace(ns)
        result: List[Dict[str, Any]] = []
        for ns in namespaces:
            result.extend(
                _list_argocd_applications_once(
                    client,
                    ns,
                    public_advisory=public_advisory,
                )
            )
        return result
    outcome = client.list_optional_namespaced_resources_strict(
        group=ARGOCD_APP_GROUP,
        version=ARGOCD_APP_VERSION,
        plural=ARGOCD_APP_PLURAL,
        kind="Application",
    )
    if outcome.status is StrictReadStatus.CRD_ABSENT:
        return None
    if not outcome.is_success:
        raise RuntimeError(f"Argo CD Application discovery failed ({outcome.reason}). Verify hub API access and retry.")
    if not all(_has_usable_application_identity(app) for app in outcome.items):
        raise RuntimeError("Argo CD Application discovery failed (malformed Application identity).")
    return outcome.items


def _has_usable_application_identity(app: Dict[str, Any]) -> bool:
    metadata = app.get("metadata")
    if not isinstance(metadata, dict):
        return False
    namespace, name = _app_identity(app)
    return (
        isinstance(name, str)
        and len(name) <= K8S_NAME_MAX_LENGTH
        and K8S_NAME_PATTERN.fullmatch(name) is not None
        and isinstance(namespace, str)
        and len(namespace) <= K8S_NAMESPACE_MAX_LENGTH
        and K8S_NAMESPACE_PATTERN.fullmatch(namespace) is not None
    )


def application_namespaces_from_discovery(apps: List[Dict[str, Any]]) -> List[str]:
    """Return deduplicated sorted Application namespaces from a discovery list."""
    namespaces = set()
    for app in apps:
        if not isinstance(app, dict):
            continue
        metadata = app.get("metadata")
        if not isinstance(metadata, dict):
            continue
        ns = (metadata.get("namespace") or "").strip()
        if ns:
            namespaces.add(ns)
    return sorted(namespaces)


def trusted_application_namespaces(namespaces: Optional[List[str]]) -> Optional[List[str]]:
    """Return a validated, deduplicated namespace list for scoped listing, or None for cluster-wide."""
    if namespaces is None:
        return None
    if not isinstance(namespaces, list):
        raise ValidationError("Persisted Argo CD discovery namespaces must be a list of namespace names.")
    if not namespaces:
        return None
    for ns in namespaces:
        InputValidator.validate_kubernetes_namespace(ns)
    return sorted(set(namespaces))


def _resource_touches_acm(resource: Dict[str, Any]) -> bool:
    """Return True if this status.resources[] entry touches ACM (namespace or kind)."""
    kind = resource.get("kind")
    namespace = resource.get("namespace")
    if isinstance(kind, str) and kind in ARGOCD_ACM_KINDS:
        return True
    return isinstance(namespace, str) and ARGOCD_ACM_NS_REGEX.match(namespace.strip()) is not None


def _resource_is_malformed(resource: Any) -> bool:
    """Return True if this status.resources[] entry cannot be judged."""
    if not isinstance(resource, dict):
        return True
    kind = resource.get("kind")
    namespace = resource.get("namespace")
    if not isinstance(kind, str) or not kind.strip():
        return True
    return namespace is not None and not isinstance(namespace, str)


def _app_identity(app: Dict[str, Any]) -> tuple[str, str]:
    meta = app.get("metadata", {}) or {}
    return meta.get("namespace", ""), meta.get("name", "")


def _sync_policy(app: Dict[str, Any]) -> Dict[str, Any]:
    return dict((app.get("spec", {}) or {}).get("syncPolicy") or {})


def is_autosync_enabled(app: Dict[str, Any]) -> bool:
    """Return True when the Application syncs automatically.

    ``automated: {enabled: false}`` is off. An absent or null ``enabled`` is on, as in Argo CD,
    and so is any other value, because the CRD allows only a boolean there.
    """
    automated = _sync_policy(app).get("automated")
    if automated is None:
        return False
    return not (isinstance(automated, dict) and automated.get("enabled") is False)


def has_applicationset_owner(app: Dict[str, Any]) -> bool:
    """Return True if the Application is controlled by an ApplicationSet."""
    for ref in (app.get("metadata", {}) or {}).get("ownerReferences", []) or []:
        if ref.get("kind") == "ApplicationSet":
            return True
    return False


def _applicationset_owner_name(app: Dict[str, Any]) -> str:
    for ref in (app.get("metadata", {}) or {}).get("ownerReferences", []) or []:
        if ref.get("kind") == "ApplicationSet":
            return ref.get("name") or "<unknown>"
    return "<unknown>"


def _status_resources(app: Dict[str, Any]) -> Optional[List[Dict[str, Any]]]:
    resources = (app.get("status", {}) or {}).get("resources")
    if not isinstance(resources, list) or not resources:
        return None
    return resources


def _claimed_parent(app: Dict[str, Any]) -> Optional[tuple[Optional[str], str]]:
    """Return the parent Application named by this Application's own tracking metadata.

    The tracking ID is ``<app>:<group>/<kind>:<namespace>/<name>`` and counts only when the
    part after the first colon is this Application: a copied annotation is not evidence. The
    label is read only without a valid tracking ID, because Argo CD treats it as informational
    (and truncates it) when it writes both. ``<app>`` is ``<name>``, or ``<namespace>_<name>``
    for an Application outside the control-plane namespace (Argo CD v2.13.1, v3.1.0, v3.2.0:
    util/argo/resource_tracking.go and InstanceName). Kubernetes names contain no underscore.

    A plain ``<name>`` does not say which Argo CD instance wrote it. The namespace is then None.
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
    return (parent_namespace, parent_name) if separator else (None, instance)


def _classify_application(app: Dict[str, Any]) -> _ApplicationClassification:
    """Evaluate one Application once, for blocker detection and target selection alike."""
    resources = _status_resources(app) or []
    entries = [resource for resource in resources if isinstance(resource, dict)]
    return _ApplicationClassification(
        app=app,
        identity=_app_identity(app),
        autosync_enabled=is_autosync_enabled(app),
        acm_resource_count=sum(1 for resource in entries if _resource_touches_acm(resource)),
        acm_impact_known=bool(resources) and not any(_resource_is_malformed(resource) for resource in resources),
        # Argo CD also lists each live object that carries this Application's plain name in its
        # tracking metadata, whichever instance wrote it, and marks it requiresPruning because the
        # source does not have it (v2.8.0, v2.13.1, v3.2.0: controller/state.go, cache/cache.go).
        listed_applications={
            (resource["namespace"], resource["name"]): not resource.get("requiresPruning")
            for resource in entries
            if resource.get("group") == ARGOCD_APP_GROUP
            and resource.get("kind") == "Application"
            and isinstance(resource.get("namespace"), str)
            and isinstance(resource.get("name"), str)
        },
        claimed_parent=_claimed_parent(app),
    )


def _unknown_impact_message(namespace: str, name: str) -> str:
    return (
        f"Application {namespace}/{name} has auto-sync enabled but status.resources is missing, empty, or malformed, "
        "so the tool cannot determine whether it touches ACM resources. Refresh or sync the Application "
        "until Argo CD reports its resources, or inspect and pause it manually before retrying."
    )


def _applicationset_message(namespace: str, name: str, parent: str) -> str:
    return (
        f"Application {namespace}/{name} is managed by ApplicationSet {parent}; patching the child Application "  # nosec B608
        "can be reverted by the ApplicationSet controller. Remediate: pause/update the ApplicationSet or its "
        "generator/template, then retry the switchover."
    )


def _joined_identities(applications: List[_ApplicationClassification]) -> str:
    return ", ".join(sorted("/".join(application.identity) for application in applications))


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


def _unresolved_parent_message(namespace: str, name: str, parent: str, possible_parents: str) -> str:
    known = "The parent is unknown."
    if possible_parents:
        known = f"Auto-syncing Application {possible_parents} may be that parent."
    return (
        f"Application {namespace}/{name} names {parent} as its parent in its Argo CD tracking metadata, without a "
        "namespace, and no resource list on this hub shows that an Application with that name has the child in its "
        f"source. {known} A parent that syncs automatically can turn the child's auto-sync "
        "back on after the pause. Remediate: turn off the parent's auto-sync and refresh it, so that discovery returns "
        "it with the child in its resource list; or turn off the child's auto-sync at its source; or remove the "
        "tracking metadata if no Application manages the child any more. Then retry the switchover."
    )


def _parent_application_message(
    child: _ApplicationClassification, applications: List[_ApplicationClassification]
) -> Optional[str]:
    """Return why a parent Application makes pausing this child unsafe, or None."""
    namespace, name = child.identity
    claim = child.claimed_parent
    syncing = [other for other in applications if other.autosync_enabled and other.identity != child.identity]
    parents = [other for other in syncing if child.identity in other.listed_applications or other.identity == claim]
    if parents:
        return _syncing_parent_message(namespace, name, _joined_identities(parents))
    if claim is None:
        return None
    parent_namespace, parent_name = claim
    if parent_namespace is not None:
        if any(application.identity == claim for application in applications):
            return None
        return _undiscovered_parent_message(namespace, name, f"{parent_namespace}/{parent_name}")
    # A plain name can belong to several Applications, the child included. Only a list that has the
    # child from the source shows that one of them is the parent.
    namesakes = [application for application in applications if application.identity[1] == parent_name]
    if any(application.listed_applications.get(child.identity) for application in namesakes):
        return None
    possible_parents = _joined_identities([other for other in namesakes if other in syncing])
    return _unresolved_parent_message(namespace, name, parent_name, possible_parents)


def find_argocd_pause_blockers(apps: List[Dict[str, Any]]) -> List[ArgocdPauseBlocker]:
    """Return Applications of one hub that make managed auto-sync pause unsafe."""
    applications = [_classify_application(app) for app in apps]
    blockers: List[ArgocdPauseBlocker] = []
    for application in applications:
        namespace, name = application.identity
        message: Optional[str]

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
            message = _parent_application_message(application, applications)
        else:
            continue

        if message is not None:
            blockers.append(
                ArgocdPauseBlocker(
                    namespace=namespace,
                    name=name,
                    reason=reason,
                    message=message,
                    app=application.app,
                )
            )
    return blockers


def find_acm_touching_apps(
    apps: List[Dict[str, Any]],
    *,
    public_advisory: bool = False,
) -> List[AppImpact]:
    """
    Filter Applications to those that touch ACM namespaces/kinds.

    The decision rests on the resource list Argo CD last reported in ``status.resources``. An
    Application whose source changed since then is judged by the old list.

    Args:
        apps: List of Application resource dicts.

    Returns:
        List of AppImpact for apps that have at least one ACM-touching resource.
    """
    result: List[AppImpact] = []
    for application in map(_classify_application, apps):
        namespace, name = application.identity
        if application.acm_resource_count > 0:
            result.append(
                AppImpact(
                    namespace=namespace,
                    name=name,
                    resource_count=application.acm_resource_count,
                    app=application.app,
                )
            )
        elif not application.acm_impact_known and not public_advisory:
            logger.debug(
                "App %s/%s has no status.resources or a malformed entry; cannot verify ACM impact — skipped",
                namespace,
                name,
            )
    return result


def pause_autosync(
    client: KubeClient,
    app: Dict[str, Any],
    run_id: str,
) -> PauseResult:
    """
    Pause auto-sync for one Application (remove spec.syncPolicy.automated, add marker).

    Args:
        client: KubeClient for the cluster.
        app: Full Application resource dict.
        run_id: Run identifier for the pause marker.

    Returns:
        PauseResult with original sync policy and whether a patch was applied.
    """
    meta = app.get("metadata") or {}
    ns = meta.get("namespace", "")
    name = meta.get("name", "")
    spec = app.get("spec") or {}
    sync_policy = spec.get("syncPolicy") or {}
    original = dict(sync_policy)
    if not is_autosync_enabled(app):
        return PauseResult(
            namespace=ns,
            name=name,
            original_sync_policy=original,
            patched=False,
            skip_reason=PAUSE_SKIP_REASON_AUTOSYNC_DISABLED,
        )
    if has_applicationset_owner(app):
        return PauseResult(
            namespace=ns,
            name=name,
            original_sync_policy=original,
            patched=False,
            error=_applicationset_message(ns, name, _applicationset_owner_name(app)),
        )
    try:
        InputValidator.validate_kubernetes_namespace(ns)
    except ValidationError as e:
        detail = _log_patch_failure(ns, name, "pause auto-sync", e)
        return PauseResult(
            namespace=ns,
            name=name,
            original_sync_policy=original,
            patched=False,
            patch_applied=False,
            error=f"invalid Application namespace: {detail}",
        )
    return _apply_pause_autosync(client, ns, name, sync_policy, original, run_id)


# NOTE: dry_run_skip was designed for instance methods (it reads self.dry_run).
# Applied here to a module-level helper, KubeClient takes the "self" slot, so
# dry-run is sourced from client.dry_run.  Callers must ensure the KubeClient
# is constructed with dry_run=True when dry-run mode is intended.
@dry_run_skip(
    message="Skipping Argo CD Application patch in dry-run",
    return_value=lambda client, ns, name, sync_policy, original, run_id: PauseResult(
        namespace=ns,
        name=name,
        original_sync_policy=original,
        patched=True,
        patch_applied=False,
    ),
)
def _apply_pause_autosync(
    client: KubeClient,
    ns: str,
    name: str,
    sync_policy: Dict[str, Any],
    original: Dict[str, Any],
    run_id: str,
) -> PauseResult:
    # Null deletes the CRD map key under Kubernetes merge-patch semantics.
    new_sync = dict(sync_policy)
    new_sync["automated"] = None
    patch: Dict[str, Any] = {
        "metadata": {"annotations": {ARGOCD_PAUSED_BY_ANNOTATION: run_id}},
        "spec": {"syncPolicy": new_sync},
    }
    try:
        client.patch_custom_resource(
            group=ARGOCD_APP_GROUP,
            version=ARGOCD_APP_VERSION,
            plural=ARGOCD_APP_PLURAL,
            name=name,
            patch=patch,
            namespace=ns,
        )
    except Exception as e:
        detail = _log_patch_failure(ns, name, "pause auto-sync", e)
        try:
            current = client.get_custom_resource(
                group=ARGOCD_APP_GROUP,
                version=ARGOCD_APP_VERSION,
                plural=ARGOCD_APP_PLURAL,
                name=name,
                namespace=ns,
            )
        except Exception as read_exc:
            read_detail = _format_exception_detail(read_exc)
            unknown = f"patch failed: {detail}; patch state unknown: failed to re-read Application: {read_detail}"
            logger.warning("Unable to determine Argo CD Application %s/%s pause state: %s", ns, name, unknown)
            return PauseResult(
                namespace=ns,
                name=name,
                original_sync_policy=original,
                patched=False,
                patch_applied=None,
                error=unknown,
            )
        if _pause_ground_truth_applied(current, run_id):
            logger.info(
                "Application %s/%s pause was applied despite patch error; recovered from ground truth",
                ns,
                name,
            )
            return PauseResult(
                namespace=ns,
                name=name,
                original_sync_policy=original,
                patched=True,
                patch_applied=True,
            )
        return PauseResult(
            namespace=ns,
            name=name,
            original_sync_policy=original,
            patched=False,
            patch_applied=False,
            error=f"patch failed: {detail}; pause not applied after re-read",
        )
    try:
        current = client.get_custom_resource(
            group=ARGOCD_APP_GROUP,
            version=ARGOCD_APP_VERSION,
            plural=ARGOCD_APP_PLURAL,
            name=name,
            namespace=ns,
        )
    except Exception as e:
        detail = _format_exception_detail(e)
        logger.warning("Failed to verify Argo CD Application %s/%s pause: %s", ns, name, detail)
        return PauseResult(
            namespace=ns,
            name=name,
            original_sync_policy=original,
            patched=False,
            patch_applied=True,
            error=f"pause verification failed: {detail}",
        )
    current_policy = ((current or {}).get("spec", {}) or {}).get("syncPolicy") or {}
    if current_policy.get("automated") is not None:
        message = (
            f"Application {ns}/{name} auto-sync remains enabled after pause. "
            "Check for Argo CD controller reconciliation, ApplicationSet management, or RBAC/patch conflicts before retrying."
        )
        logger.warning(message)
        return PauseResult(
            namespace=ns,
            name=name,
            original_sync_policy=original,
            patched=False,
            patch_applied=False,
            error=message,
        )
    return PauseResult(
        namespace=ns,
        name=name,
        original_sync_policy=original,
        patched=True,
        patch_applied=True,
    )


def resume_autosync(
    client: KubeClient,
    namespace: str,
    name: str,
    original_sync_policy: Dict[str, Any],
    run_id: str,
) -> ResumeResult:
    """
    Restore auto-sync for one Application (only if our marker matches run_id).

    Args:
        client: KubeClient for the cluster.
        namespace: Application namespace.
        name: Application name.
        original_sync_policy: Previously saved spec.syncPolicy to restore.
        run_id: Run identifier; only restore if annotation matches.

    Returns:
        ResumeResult with restored=True if patch was applied.
    """
    try:
        InputValidator.validate_kubernetes_namespace(namespace)
    except ValidationError as e:
        logger.warning("Refusing to resume Application %s/%s: invalid namespace: %s", namespace, name, e)
        return ResumeResult(
            namespace=namespace,
            name=name,
            restored=False,
            skip_reason=f"invalid namespace: {e}",
        )
    return _apply_resume_autosync(client, namespace, name, original_sync_policy, run_id)


# NOTE: same dry_run_skip / KubeClient-as-self pattern as _apply_pause_autosync above.
@dry_run_skip(
    message="Would resume auto-sync",
    return_value=lambda client, namespace, name, original_sync_policy, run_id: ResumeResult(
        namespace=namespace,
        name=name,
        restored=True,
    ),
)
def _apply_resume_autosync(
    client: KubeClient,
    namespace: str,
    name: str,
    original_sync_policy: Dict[str, Any],
    run_id: str,
) -> ResumeResult:
    try:
        current = client.get_custom_resource(
            group=ARGOCD_APP_GROUP,
            version=ARGOCD_APP_VERSION,
            plural=ARGOCD_APP_PLURAL,
            name=name,
            namespace=namespace,
        )
    except ApiException as e:
        if e.status == 404:
            logger.debug("Application %s/%s not found: %s", namespace, name, e)
            return ResumeResult(namespace=namespace, name=name, restored=False, skip_reason="not found")
        logger.warning(
            "API error fetching Application %s/%s (status=%s); leaving paused",
            namespace,
            name,
            e.status,
        )
        return ResumeResult(
            namespace=namespace,
            name=name,
            restored=False,
            skip_reason=f"fetch error: {e.status}",
        )
    except Exception as e:
        logger.warning("Unexpected error fetching Application %s/%s: %s", namespace, name, e)
        return ResumeResult(
            namespace=namespace,
            name=name,
            restored=False,
            skip_reason=f"fetch error: {e}",
        )
    if not current:
        return ResumeResult(namespace=namespace, name=name, restored=False, skip_reason="not found")
    metadata = current.get("metadata") or {}
    ann = metadata.get("annotations") or {}
    marker = ann.get(ARGOCD_PAUSED_BY_ANNOTATION)
    if marker != run_id:
        # Observation only: record what the live Application says about auto-sync so
        # callers can tell "already resumed" from "still paused, marker lost". It
        # changes no branch, patch, or return value here.
        autosync_enabled = is_autosync_enabled(current)
        if not marker:
            return ResumeResult(
                namespace=namespace,
                name=name,
                restored=False,
                skip_reason=RESUME_SKIP_REASON_MARKER_MISSING,
                autosync_enabled=autosync_enabled,
            )
        return ResumeResult(
            namespace=namespace,
            name=name,
            restored=False,
            skip_reason=RESUME_SKIP_REASON_MARKER_MISMATCH,
            autosync_enabled=autosync_enabled,
        )
    resource_version = metadata.get("resourceVersion")
    if not resource_version:
        logger.warning(
            "Application %s/%s has no resourceVersion; refusing unsafe resume patch",
            namespace,
            name,
        )
        return ResumeResult(
            namespace=namespace,
            name=name,
            restored=False,
            skip_reason="resourceVersion missing; refusing unsafe resume",
        )
    patch = {
        "metadata": {
            "resourceVersion": resource_version,
            "annotations": {ARGOCD_PAUSED_BY_ANNOTATION: None},
        },
        "spec": {"syncPolicy": original_sync_policy},
    }
    try:
        client.patch_custom_resource(
            group=ARGOCD_APP_GROUP,
            version=ARGOCD_APP_VERSION,
            plural=ARGOCD_APP_PLURAL,
            name=name,
            patch=patch,
            namespace=namespace,
        )
    except Exception as e:
        detail = _log_patch_failure(namespace, name, "resume auto-sync", e)
        return ResumeResult(
            namespace=namespace,
            name=name,
            restored=False,
            skip_reason=f"patch failed: {detail}",
        )
    return ResumeResult(namespace=namespace, name=name, restored=True)


def run_id_or_new(existing: Optional[str] = None) -> str:
    """Return existing run_id or a new one (e.g. for state)."""
    return existing or f"{uuid.uuid4().hex[:12]}"
