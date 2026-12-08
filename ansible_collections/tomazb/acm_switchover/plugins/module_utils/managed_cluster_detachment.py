# SPDX-License-Identifier: MIT
"""Whether the ManagedClusters a decommission would delete have left this hub (#629).

The collection's independent twin of the Python CLI's ``lib/managed_cluster_detachment.py``.
Nothing is imported from the Python CLI; the root parity test
``tests/test_managed_cluster_detachment_parity.py`` runs both over the same cases and
asserts identical states, wait bounds and operator messages.

Runbook Step 14.3 says the ManagedClusters on the old hub "should be in Unknown state"
and to STOP if any is still Available there: deleting a ManagedCluster whose agent
still reports to the hub uninstalls the workloads from that managed cluster. The hub
sets ``ManagedClusterConditionAvailable`` to ``Unknown`` only after the agent has missed
five lease periods (``spec.leaseDurationSeconds``, 60 s by default; upstream OCM
``pkg/registration/hub/lease/controller.go``).

Pure: it reads nothing, writes nothing and waits for nothing. The judged set is exactly
what ``roles/decommission/tasks/delete_managed_clusters.yml`` deletes: the names of a
strict inventory under the same member rules, ``local-cluster`` excluded. Objects are the
camelCase mappings the dynamic client returns.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Iterable, Optional
from urllib.parse import urlsplit

from ansible_collections.tomazb.acm_switchover.plugins.module_utils.constants import LOCAL_CLUSTER_NAME

AVAILABLE_CONDITION_TYPE = "ManagedClusterConditionAvailable"

STATE_DETACHED = "detached"
STATE_DELETING = "deleting"
STATE_CONNECTED_TRUE = "connected_true"
STATE_CONNECTED_FALSE = "connected_false"
STATE_NEVER_JOINED = "never_joined"
#: Only the per-delete check reports this: an object whose status cannot be read is
#: not provably detached. The gate refuses such an inventory as malformed instead.
STATE_UNVERIFIABLE = "unverifiable"

#: Every judged state, in reporting order.
STATES = (
    STATE_DETACHED,
    STATE_DELETING,
    STATE_CONNECTED_TRUE,
    STATE_CONNECTED_FALSE,
    STATE_NEVER_JOINED,
)
PASSING_STATES = frozenset({STATE_DETACHED, STATE_DELETING})
#: The only blocking states the hub can still turn into ``detached`` by itself: an agent
#: that stops renewing its lease. A cluster with no Available condition does not get one
#: by waiting.
WAITABLE_STATES = frozenset({STATE_CONNECTED_TRUE, STATE_CONNECTED_FALSE})

REASON_NOT_DETACHED = "managed_clusters_not_detached"
REASON_INVENTORY_UNVERIFIABLE = "managed_cluster_inventory_unverifiable"
REASON_NO_LONGER_DETACHED = "managed_cluster_no_longer_detached"

DEFAULT_LEASE_DURATION_SECONDS = 60
LEASE_DURATION_TIMES = 5
WAIT_MARGIN_SECONDS = 60
POLL_INTERVAL_SECONDS = 15
#: The longest any gate waits, whatever ``spec.leaseDurationSeconds`` says.
WAIT_BOUND_CAP_SECONDS = 1800

#: ``metav1.Time`` as the API server serializes it: RFC 3339 with a ``Z`` or numeric offset.
_RFC3339_TIMESTAMP = re.compile(
    r"([0-9]{4})-([0-9]{2})-([0-9]{2})[Tt]([0-9]{2}):([0-9]{2}):([0-9]{2})(?:\.[0-9]+)?"
    r"(?:[Zz]|[+-]([0-9]{2}):([0-9]{2}))"
)

_AVAILABLE_STATUS_TO_STATE = {
    "Unknown": STATE_DETACHED,
    "True": STATE_CONNECTED_TRUE,
    "False": STATE_CONNECTED_FALSE,
}

_COUNT_LABELS = {
    STATE_DETACHED: "Available=Unknown",
    STATE_DELETING: "already deleting",
    STATE_CONNECTED_TRUE: "Available=True",
    STATE_CONNECTED_FALSE: "Available=False",
    STATE_NEVER_JOINED: "no Available condition",
}

_BLOCKING_LABELS = {
    STATE_CONNECTED_TRUE: "Available=True, still connected to this hub",
    STATE_CONNECTED_FALSE: "Available=False, its agent still reports to this hub",
    STATE_NEVER_JOINED: (
        "no ManagedClusterConditionAvailable condition, so this hub cannot show them detached "
        "(before removing one by hand, confirm on that cluster that its klusterlet no longer "
        "reports to this hub)"
    ),
}

_DELETE_LABELS = {
    STATE_CONNECTED_TRUE: "Available=True, still connected to this hub",
    STATE_CONNECTED_FALSE: "Available=False, its agent still reports to this hub",
    STATE_NEVER_JOINED: (
        "no ManagedClusterConditionAvailable condition, so this hub cannot show it detached; "
        "before removing it by hand, confirm on that cluster that its klusterlet no longer "
        "reports to this hub"
    ),
    STATE_UNVERIFIABLE: "its Available condition cannot be read",
}

_RUNBOOK_REASON = (
    "Runbook Step 14.3 requires every ManagedCluster on the old hub to show Available=Unknown "
    "before it is deleted: deleting a ManagedCluster that is still connected uninstalls its "
    "workloads from the managed cluster."
)


class MalformedManagedClusterInventory(ValueError):
    """The inventory cannot be judged; the caller refuses as for an unreadable one."""


@dataclass(frozen=True)
class DetachmentJudgement:
    """Each judged ManagedCluster's state, sorted by name, and the wait bound."""

    states: tuple[tuple[str, str], ...]
    wait_bound_seconds: int

    @property
    def blocking(self) -> tuple[tuple[str, str], ...]:
        return tuple((name, state) for name, state in self.states if state not in PASSING_STATES)

    @property
    def passed(self) -> bool:
        return not self.blocking

    @property
    def waitable(self) -> bool:
        """Whether waiting could still pass: every blocker is a connected agent."""
        return all(state in WAITABLE_STATES for _name, state in self.blocking)

    def names_in(self, state: str) -> list[str]:
        return [name for name, judged in self.states if judged == state]

    def counts(self) -> dict[str, int]:
        return {state: len(self.names_in(state)) for state in STATES}


def _member_name(item: Any) -> str:
    """The member's name under the teardown's own strict-inventory rules, or raise."""
    if not isinstance(item, dict):
        raise MalformedManagedClusterInventory("inventory member is not a mapping")
    metadata = item.get("metadata")
    if not isinstance(metadata, dict):
        raise MalformedManagedClusterInventory("inventory member metadata is not a mapping")
    name = metadata.get("name")
    if not isinstance(name, str) or not name.strip():
        raise MalformedManagedClusterInventory("inventory member has no name")
    return name


def _is_rfc3339_timestamp(value: Any) -> bool:
    """Whether ``value`` is an RFC 3339 timestamp string naming a real instant."""
    if not isinstance(value, str):
        return False
    match = _RFC3339_TIMESTAMP.fullmatch(value)
    if match is None:
        return False
    year, month, day, hour, minute, second = (int(match.group(index)) for index in range(1, 7))
    try:
        datetime(year, month, day, hour, minute, second)
    except ValueError:
        return False
    offset_hours, offset_minutes = match.group(7), match.group(8)
    if offset_hours is not None and (int(offset_hours) > 23 or int(offset_minutes) > 59):
        return False
    return True


def classify_managed_cluster(item: Any) -> str:
    """One ManagedCluster's state, or raise ``MalformedManagedClusterInventory``.

    A ``metadata.deletionTimestamp`` that is an RFC 3339 timestamp wins: the delete was
    already accepted. Any other set value is malformed. Otherwise
    the single ``ManagedClusterConditionAvailable`` condition decides. No condition at all
    is ``never_joined``: it shows only that this hub cannot report the cluster as available,
    so it cannot show it detached; it does not prove the cluster never joined. Any shape
    that cannot be read that way is malformed, never a pass.
    """
    _member_name(item)
    deletion_timestamp = item["metadata"].get("deletionTimestamp")
    if deletion_timestamp is not None:
        if _is_rfc3339_timestamp(deletion_timestamp):
            return STATE_DELETING
        raise MalformedManagedClusterInventory("deletionTimestamp is not an RFC 3339 timestamp")

    status = item.get("status")
    if status is None:
        return STATE_NEVER_JOINED
    if not isinstance(status, dict):
        raise MalformedManagedClusterInventory("status is not a mapping")
    conditions = status.get("conditions")
    if conditions is None:
        return STATE_NEVER_JOINED
    if not isinstance(conditions, list):
        raise MalformedManagedClusterInventory("status.conditions is not a list")

    available = []
    for condition in conditions:
        if not isinstance(condition, dict):
            raise MalformedManagedClusterInventory("a condition is not a mapping")
        if condition.get("type") == AVAILABLE_CONDITION_TYPE:
            available.append(condition.get("status"))
    if not available:
        return STATE_NEVER_JOINED
    if len(available) > 1:
        raise MalformedManagedClusterInventory("more than one Available condition")
    state = _AVAILABLE_STATUS_TO_STATE.get(available[0]) if isinstance(available[0], str) else None
    if state is None:
        raise MalformedManagedClusterInventory("the Available condition status is malformed")
    return state


def classify_for_delete(item: Any) -> str:
    """The per-delete check's state for one named read: never raises.

    A malformed object is ``unverifiable``, which blocks like any other non-passing state.
    """
    try:
        return classify_managed_cluster(item)
    except MalformedManagedClusterInventory:
        return STATE_UNVERIFIABLE


def _lease_duration_seconds(item: dict) -> int:
    """``spec.leaseDurationSeconds``, where 0, missing, non-positive or non-integer is 60."""
    spec = item.get("spec")
    value = spec.get("leaseDurationSeconds") if isinstance(spec, dict) else None
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        return DEFAULT_LEASE_DURATION_SECONDS
    return value


def judge_managed_clusters(items: Iterable[Any]) -> DetachmentJudgement:
    """Judge every non-local member of one strict inventory, or raise when it is malformed.

    The wait bound is five lease periods of the slowest judged cluster plus a margin:
    the longest the old hub can take to mark an agent that stopped renewing as Unknown.
    It never exceeds ``WAIT_BOUND_CAP_SECONDS``; a gate that reaches the cap refuses.
    """
    states = []
    lease_durations = []
    for item in items or []:
        name = _member_name(item)
        if name == LOCAL_CLUSTER_NAME:
            continue
        states.append((name, classify_managed_cluster(item)))
        lease_durations.append(_lease_duration_seconds(item))
    slowest = max(lease_durations, default=DEFAULT_LEASE_DURATION_SECONDS)
    return DetachmentJudgement(
        states=tuple(sorted(states)),
        wait_bound_seconds=min(LEASE_DURATION_TIMES * slowest + WAIT_MARGIN_SECONDS, WAIT_BOUND_CAP_SECONDS),
    )


def public_api_server(url: Any) -> str:
    """The API server URL for an operator message: ``scheme://host[:port]`` only.

    Userinfo, path, query and fragment are dropped, so a credential embedded anywhere in
    the URL never reaches a log or a report.
    """
    if not isinstance(url, str) or not url.strip():
        return "unknown"
    try:
        parts = urlsplit(url.strip())
    except ValueError:
        return "unknown"
    host = parts.netloc.rpartition("@")[2]
    if not parts.scheme or not host:
        return "unknown"
    return f"{parts.scheme}://{host}"


def format_hub(context: Any, api_server: Any) -> str:
    """``hub context 'name' (API server https://...)`` for banners, prompts and refusals."""
    shown_context = context if isinstance(context, str) and context.strip() else "unknown"
    return f"hub context '{shown_context}' (API server {public_api_server(api_server)})"


def format_counts(judgement: DetachmentJudgement) -> str:
    """How many judged ManagedClusters are in each state, zero states left out."""
    total = len(judgement.states)
    if not total:
        return "no ManagedClusters to judge (local-cluster excluded)"
    parts = [f"{count} {_COUNT_LABELS[state]}" for state, count in judgement.counts().items() if count]
    return f"{total} ManagedCluster(s) judged (local-cluster excluded): {', '.join(parts)}"


def format_gate_refusal(
    context: Any,
    api_server: Any,
    judgement: DetachmentJudgement,
    *,
    waited_seconds: Optional[int] = None,
) -> str:
    """The refusal when a judged ManagedCluster is not detached; nothing was deleted."""
    groups = []
    for state in (STATE_CONNECTED_TRUE, STATE_CONNECTED_FALSE, STATE_NEVER_JOINED):
        names = judgement.names_in(state)
        if names:
            groups.append(f"{_BLOCKING_LABELS[state]}: {', '.join(names)}")
    waited = (
        f" They did not all become Available=Unknown within {waited_seconds} s." if waited_seconds is not None else ""
    )
    return (
        f"Decommission refused on {format_hub(context, api_server)}. Nothing was deleted. "
        f"These ManagedClusters are not detached from this hub: {'; '.join(groups)}.{waited} "
        f"{_RUNBOOK_REASON} Check that this is the old hub and that these clusters are "
        "Available on the new hub."
    )


def format_inventory_refusal(context: Any, api_server: Any) -> str:
    """The refusal when the ManagedCluster inventory cannot be read or judged."""
    return (
        f"Decommission refused on {format_hub(context, api_server)}. Nothing was deleted. "
        "The ManagedCluster inventory could not be read or is malformed, so no ManagedCluster "
        f"can be proven detached from this hub. {_RUNBOOK_REASON} Check that this is the old "
        "hub and retry once its ManagedCluster list is readable."
    )


def format_delete_refusal(context: Any, api_server: Any, name: str, state: str) -> str:
    """The refusal at one ManagedCluster delete; earlier substeps may have deleted resources."""
    label = _DELETE_LABELS.get(state, state)
    return (
        f"Delete of ManagedCluster {name} refused on {format_hub(context, api_server)}: "
        f"it is not detached ({label}). The ManagedCluster step stopped and deleted no "
        f"further ManagedCluster. {_RUNBOOK_REASON} Check that this is the old hub and that "
        "this cluster is Available on the new hub."
    )
