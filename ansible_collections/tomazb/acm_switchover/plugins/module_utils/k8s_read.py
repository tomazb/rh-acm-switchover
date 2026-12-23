# SPDX-License-Identifier: MIT
"""The collection's one bounded strict Kubernetes read (R4-03).

Moved out of ``plugins/modules/acm_k8s_read_outcome.py`` so every collection module that
needs a strict read consumes this single owner instead of a copy: complete pagination under
fixed page and restart bounds, a bounded request timeout on every request, no request on a
resolved route that is not the requested group/version, resource name and scope, a live
discovery proof before any custom-resource request, before any kind is reported as not served
and before any named 404 is reported as an absent object, rejection of malformed responses,
and an error that is never reported as an empty inventory.

``strict_read`` returns the same ``(read_status, resources, resource_version)`` triple
``acm_k8s_read_outcome`` publishes. It raises nothing for an API outcome; argument
validation and client construction stay with the calling module.
"""

from __future__ import annotations

import json
from functools import partial
from typing import Any

from ansible_collections.tomazb.acm_switchover.plugins.module_utils.constants import (
    STRICT_READ_BUILTIN_API_VERSIONS,
    STRICT_READ_MAX_PAGES,
    STRICT_READ_MAX_RESTARTS,
    STRICT_READ_PAGE_LIMIT,
    STRICT_READ_REQUEST_TIMEOUT,
)

try:
    from kubernetes.dynamic.exceptions import NotFoundError
except ImportError:  # pragma: no cover - dependency declared by kubernetes.core
    NotFoundError = type("NotFoundError", (Exception,), {})  # type: ignore[misc,assignment]


def refuse_redirects(client: Any) -> None:
    """Let this ``kubernetes.client.ApiClient``, or the one a client wraps, follow no redirect (#611).

    An API server redirects no resource request. Following one would let another object's reply, or
    another name's 404, answer for the requested one, and would send a write again. A 3xx is then an
    API error like any other.
    """
    while not hasattr(client, "rest_client"):
        client = client.client
    pool_manager = client.rest_client.pool_manager
    pool_manager.urlopen = partial(pool_manager.urlopen, redirect=False)


def _to_mapping(value: Any) -> dict | None:
    if isinstance(value, dict):
        return dict(value)
    to_dict = getattr(value, "to_dict", None)
    if callable(to_dict):
        converted = to_dict()
        if isinstance(converted, dict):
            return dict(converted)
    return None


def _normalize_resources(read_mode: str, raw: Any) -> list[dict] | None:
    mapping = _to_mapping(raw)
    if mapping is None:
        return None

    kind = mapping.get("kind")
    if isinstance(kind, str) and kind.endswith("List"):
        items = mapping.get("items", [])
        if items is None:
            items = []
        if not isinstance(items, list):
            return None
        normalized: list[dict] = []
        for item in items:
            item_mapping = _to_mapping(item)
            if item_mapping is None:
                return None
            normalized.append(item_mapping)
        return normalized

    if "items" in mapping:
        items = mapping.get("items")
        if not isinstance(items, list):
            return None
        normalized = []
        for item in items:
            item_mapping = _to_mapping(item)
            if item_mapping is None:
                return None
            normalized.append(item_mapping)
        return normalized

    if read_mode == "get":
        return [mapping]

    # Bare non-list object is not a valid list inventory proof.
    return None


def _strict_list_page(raw) -> tuple[list[dict] | None, str | None, str | None]:
    """Return (members, continue_token, revision) for one page, or (None, None, None) if malformed.

    The revision is the page's own `metadata.resourceVersion`. `_drain_list_once` keeps only
    page 1's, which is the snapshot the whole read belongs to (A3.0 rule 8).
    """
    mapping = _to_mapping(raw)
    if mapping is None:
        return None, None, None
    if "items" not in mapping:
        return None, None, None
    items = mapping.get("items")
    if not isinstance(items, list):
        return None, None, None
    members: list[dict] = []
    for item in items:
        item_mapping = _to_mapping(item)
        if item_mapping is None:
            return None, None, None
        members.append(item_mapping)
    metadata = mapping.get("metadata")
    if not isinstance(metadata, dict):
        return None, None, None
    revision = metadata.get("resourceVersion")
    if not isinstance(revision, str) or not revision:
        # A complete read must be describable by a revision; anything else is malformed.
        return None, None, None
    token = metadata.get("continue")
    if token is not None and not isinstance(token, str):
        return None, None, None
    token = token or None
    return members, token, revision


def _read_json(
    dynamic_client,
    path: str,
    *,
    _request_timeout: int = STRICT_READ_REQUEST_TIMEOUT,
    **params,
) -> Any:
    response = dynamic_client.request("GET", path, serialize=False, _request_timeout=_request_timeout, **params)
    return json.loads(response.data.decode("utf8"))


def _api_version_omitted(api_client, api_version: str) -> bool:
    """Prove omission from the live index after group/version discovery returned 404."""
    try:
        body = _read_json(api_client.client, "/apis")
    except Exception:
        return False
    if not isinstance(body, dict) or body.get("kind") != "APIGroupList" or not isinstance(body.get("groups"), list):
        return False

    advertised = set()
    for group in body["groups"]:
        if not isinstance(group, dict) or not isinstance(group.get("name"), str) or not group["name"]:
            return False
        versions = group.get("versions")
        if not isinstance(versions, list) or not versions:
            return False
        for entry in versions:
            version = entry.get("version") if isinstance(entry, dict) else None
            if not isinstance(version, str) or not version or "/" in version:
                return False
            group_version = f"{group['name']}/{version}"
            if entry.get("groupVersion") != group_version:
                return False
            advertised.add(group_version)
    return api_version not in advertised


def _live_discovery_resources(
    api_client, api_version: str, *, allow_absent_api_version: bool = False
) -> list[dict] | None:
    """The group/version's live APIResourceList entries, or None if unverifiable.

    Every request goes to the API server: the dynamic client's discovery cache substitutes an
    empty resource list for some discovery-fetch failures, and the substituted set differs
    across the supported client range, so a cached lookup miss alone never proves absence.
    A document that does not declare the requested group/version says nothing about it.
    """
    path = f"/apis/{api_version}" if "/" in api_version else f"/api/{api_version}"
    try:
        body = _read_json(api_client.client, path)
    except Exception as exc:
        if allow_absent_api_version and "/" in api_version and getattr(exc, "status", None) == 404:
            if _api_version_omitted(api_client, api_version):
                return []
        return None
    if not isinstance(body, dict) or body.get("kind") != "APIResourceList":
        return None
    group_version = body.get("groupVersion")
    if not isinstance(group_version, str) or not group_version or group_version != api_version:
        return None
    resources = body.get("resources")
    if not isinstance(resources, list):
        return None
    # The whole document is validated before any verdict. Deciding on the first matching entry
    # would let one response mean `served` or `unverifiable` purely by server entry order.
    # Absence was never order-sensitive: it already required the full list to validate.
    for entry in resources:
        if (
            not isinstance(entry, dict)
            or not isinstance(entry.get("name"), str)
            or not entry["name"]
            or not isinstance(entry.get("kind"), str)
            or not entry["kind"]
        ):
            return None
    return resources


def _discovery_serves(api_client, api_version: str, resource_name: str) -> bool | None:
    """True if served, False if positively absent, None if unverifiable."""
    resources = _live_discovery_resources(api_client, api_version)
    if resources is None:
        return None
    return any(entry["name"] == resource_name for entry in resources)


def _route_is_requested(resource, api_version: str, resource_name: str, namespace: str | None) -> bool:
    """Whether the resolved route is exactly the requested one (#320).

    kubernetes.core may resolve the kind from its shared on-disk discovery cache or, after a
    core `v1` lookup miss, in another group at `v1`, and the dynamic client routes the request
    by what it resolved. A namespaced request on a route resolved as cluster-scoped would drop
    the namespace and read cluster-wide. A route that is not the requested one is never read.
    """
    namespaced = getattr(resource, "namespaced", None)
    return (
        getattr(resource, "group_version", None) == api_version
        and getattr(resource, "name", None) == resource_name
        and isinstance(namespaced, bool)
        and (namespaced or not namespace)
    )


def _confirm_route(
    api_client, resource, api_version: str, resource_name: str, namespace: str | None
) -> tuple[str | None, list[dict] | None]:
    """Refuse a route before any request, or return what a custom resource was proved by.

    Returns ``(refused_status, discovered)``: a ``read_status`` for a route that must not be
    read, or ``None`` and the live discovery entries a custom resource was proved served by
    (``None`` for a built-in, which Python also reads without discovery). A custom resource is
    read only after live discovery proves it served, as Python proves it before any object
    request (#322). Scope needs no discovery field: `_route_is_requested` refuses a namespaced
    request on a cluster-scoped route, and the server answers any other scope mismatch at the
    route itself.
    """
    if not _route_is_requested(resource, api_version, resource_name, namespace):
        return "error", None
    if api_version in STRICT_READ_BUILTIN_API_VERSIONS:
        return None, None
    discovered = _live_discovery_resources(api_client, api_version)
    if discovered is None:
        return "error", None
    if not any(entry["name"] == resource_name for entry in discovered):
        return "kind_not_served", None
    return None, discovered


def _named_404_status(
    api_client,
    resource,
    api_version: str,
    kind: str,
    resource_name: str,
    namespace: str | None,
    resources: list[dict] | None = None,
) -> str:
    """Classify a named-GET 404 by what live discovery says about the route that was read (#317).

    kubernetes.core may resolve the kind from its shared on-disk discovery cache, and the
    dynamic client builds the object route from the resolved group/version, plural and scope.
    They can be stale or foreign: an unserved kind's route, and a route built with the wrong
    scope, answer 404 while the kind (or even the object) exists, and when a core `v1` lookup
    misses, kubernetes.core resolves the kind in any group at `v1`. A namespaced kind read with
    no namespace is routed to its cluster-wide path, which names no namespaced object. Absence
    is proved only when live discovery for the requested group/version serves the requested
    kind on the exact route that returned the 404. `strict_read` has already refused a route
    whose group/version or plural is not the requested one (`_route_is_requested`). A custom
    resource's discovery was read live before its GET and is passed in as `resources`; a
    built-in's is read here.
    """
    if resources is None:
        resources = _live_discovery_resources(api_client, api_version)
    if resources is None:
        return "error"
    entry = next((entry for entry in resources if entry["name"] == resource_name), None)
    if entry is None:
        return "kind_not_served"
    if entry["kind"] != kind:
        return "error"
    live_namespaced = entry.get("namespaced")
    if not isinstance(live_namespaced, bool) or live_namespaced is not getattr(resource, "namespaced", None):
        return "error"
    if live_namespaced and not namespace:
        return "error"
    return "not_found"


def _drain_list(get_page, params) -> tuple[list[dict] | None, str, str | None]:
    """Drain every page of one list, or fail closed. Never returns a partial prefix."""
    for _attempt in range(STRICT_READ_MAX_RESTARTS + 1):
        collected, status, revision = _drain_list_once(get_page, params)
        if status != "restart":
            return collected, status, revision
    return None, "error", None


def _drain_list_once(get_page, params) -> tuple[list[dict] | None, str, str | None]:
    collected: list[dict] = []
    continue_token = None
    # Page 1 owns the snapshot revision, every later page must be served at that same value, and
    # a 410 restart re-enters this function and re-establishes it.
    snapshot_revision = None
    for _page in range(STRICT_READ_MAX_PAGES):
        page_params = dict(params)
        page_params["limit"] = STRICT_READ_PAGE_LIMIT
        page_params["_request_timeout"] = STRICT_READ_REQUEST_TIMEOUT
        if continue_token:
            page_params["_continue"] = continue_token
        else:
            page_params["_continue"] = None
        try:
            raw = get_page(**page_params)
        except Exception as exc:
            if getattr(exc, "status", None) == 410 and continue_token:
                # Expired continuation: discard everything, including this read's revision.
                return None, "restart", None
            return None, "error", None
        members, token, revision = _strict_list_page(raw)
        if members is None:
            return None, "error", None
        # A3.0 rule 8: every normal continuation page belongs to page 1's snapshot.
        if snapshot_revision is None:
            snapshot_revision = revision
        elif revision != snapshot_revision:
            return None, "error", None
        collected.extend(members)
        continue_token = token
        if not continue_token:
            return collected, "ok", snapshot_revision
    return None, "error", None


def strict_optional_namespaced_list(
    api_client,
    *,
    api_version: str,
    kind: str,
    resource_name: str,
    namespace: str | None = None,
    label_selectors: list[str] | None = None,
) -> tuple[str, list[dict], str | None]:
    """List a namespaced custom resource whose API may legitimately be absent."""
    if "/" not in api_version:
        return "error", [], None
    discovered = _live_discovery_resources(api_client, api_version, allow_absent_api_version=True)
    if discovered is None:
        return "error", [], None
    entries = [entry for entry in discovered if entry["name"] == resource_name]
    if not entries:
        return "kind_not_served", [], None
    if len(entries) != 1 or entries[0]["kind"] != kind or entries[0].get("namespaced") is not True:
        return "error", [], None

    # The exact group/version, plural, kind and scope come from the live proof.
    # A namespace selects the namespaced route; otherwise list across namespaces.
    path = f"/apis/{api_version}"
    if namespace:
        path += "/namespaces/{namespace}"
    path += f"/{resource_name}"

    def get_page(**params):
        body = _read_json(api_client.client, path, **params)
        if isinstance(body, dict) and body.get("apiVersion") == api_version and body.get("kind") == f"{kind}List":
            return body
        return None

    params: dict[str, Any] = {}
    if namespace:
        params["path_params"] = {"namespace": namespace}
    if label_selectors:
        params["label_selector"] = ",".join(label_selectors)
    resources, status, revision = _drain_list(get_page, params)
    return status, resources or [], revision


def _object_revision(resources: list[dict]) -> str | None:
    """The named object's own revision, or None when the response cannot supply one.

    `None` is not an `ok` value on the `get` path: its only caller classifies it as
    `error` before any success is published (A3.0 rule 9).
    """
    if len(resources) != 1:
        return None
    metadata = resources[0].get("metadata")
    if not isinstance(metadata, dict):
        return None
    revision = metadata.get("resourceVersion")
    return revision if isinstance(revision, str) and revision else None


def _is_named_not_found(exc: BaseException) -> bool:
    if isinstance(exc, NotFoundError):
        return True
    status = getattr(exc, "status", None)
    return status == 404


def strict_read(
    api_client,
    *,
    read_mode: str,
    api_version: str,
    kind: str,
    resource_name: str,
    namespace: str | None = None,
    name: str | None = None,
    label_selectors: list[str] | None = None,
    request_timeout: float | tuple[float, float] | None = None,
) -> tuple[str, list[dict], str | None]:
    """One strict GET or complete LIST through an already-constructed client.

    ``request_timeout`` bounds a named GET instead of STRICT_READ_REQUEST_TIMEOUT (a
    caller's remaining deadline). It is passed to the client as given, so a caller with a
    fractional value sends a ``(connect, read)`` pair: the oldest supported kubernetes
    client bounds only an int or a pair.

    Returns ``(read_status, resources, resource_version)`` with ``read_status`` one of
    ``ok``, ``not_found`` (named GET 404 while live discovery serves the kind),
    ``kind_not_served`` (discovery positively shows the kind is not served) or ``error``.
    ``resources`` is empty and ``resource_version`` is ``None`` on every outcome other
    than ``ok``.
    """
    try:
        resource = api_client.resource(kind, api_version)
    except Exception:
        served = _discovery_serves(api_client, api_version, resource_name)
        return ("kind_not_served" if served is False else "error"), [], None

    refused, discovered = _confirm_route(api_client, resource, api_version, resource_name, namespace)
    if refused is not None:
        return refused, [], None

    params: dict[str, Any] = {}
    if namespace:
        params["namespace"] = namespace
    if read_mode == "get":
        params["name"] = name
    else:
        if label_selectors:
            params["label_selector"] = ",".join(label_selectors)

    if read_mode == "list":
        expected = {"kind": f"{kind}List", "apiVersion": api_version}

        def get_page(**page_params):
            page = api_client.get(resource, **page_params)
            named = _to_mapping(page) or {}
            # Another type is a list of something else, so its rows and its emptiness prove nothing (#611).
            return page if all(named.get(key, value) == value for key, value in expected.items()) else None

        resources, status, revision = _drain_list(get_page, params)
        if status != "ok":
            return "error", [], None
        return "ok", list(resources or []), revision

    # Every strict request is bounded, not just the paginated ones: the Python surface bounds
    # each call with its per-instance request timeout, and the collection has no client instance
    # to carry one (plan section 9.1, per-call timeout).
    params["_request_timeout"] = request_timeout if request_timeout is not None else STRICT_READ_REQUEST_TIMEOUT

    try:
        raw = api_client.get(resource, **params)
    except Exception as exc:
        if read_mode == "get" and _is_named_not_found(exc):
            status = _named_404_status(
                api_client, resource, api_version, kind, resource_name, namespace, resources=discovered
            )
            return status, [], None
        return "error", [], None

    normalized = _normalize_resources(read_mode, raw)
    if normalized is None:
        return "error", [], None
    revision = _object_revision(normalized)
    if revision is None:
        # A3.0 rule 9: a successful named GET must expose the object's own revision.
        # A response that cannot supply one is a malformed response, not an `ok` with null.
        return "error", [], None
    return "ok", normalized, revision
