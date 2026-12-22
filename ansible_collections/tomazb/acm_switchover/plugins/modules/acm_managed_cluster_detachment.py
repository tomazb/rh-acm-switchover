# SPDX-License-Identifier: MIT
from __future__ import annotations

DOCUMENTATION = r"""
---
module: acm_managed_cluster_detachment
short_description: Require every ManagedCluster a decommission would delete to be detached
description:
  - Reads the hub's ManagedCluster inventory through the strict Kubernetes read owner and
    judges every member except C(local-cluster) by its C(ManagedClusterConditionAvailable)
    condition, as runbook Step 14.3 requires before decommission.
  - Passes only when each judged cluster is C(Unknown), or is already being deleted. C(True),
    C(False) and a missing condition do not pass. An unreadable or malformed inventory does
    not pass. A positively unserved ManagedCluster kind passes only when
    O(teardown_records_present) says an earlier run already recorded ManagedCluster teardown.
  - Every refusal fails the task with C(failed=true) and the structured fields below; the
    decision is made here, on this module's own read, never by a later task. Only a
    report-only wait (O(report_only)) exits without failing, because it decides nothing.
  - With C(wait=true) it re-reads while every blocking cluster is C(True) or C(False), for at
    most five times the largest C(spec.leaseDurationSeconds) (60 when missing, zero or not an
    integer) plus 60 seconds, and never more than 1800 seconds. The bound is fixed at the first
    read. A cluster with no C(ManagedClusterConditionAvailable) condition cannot become
    C(Unknown) by waiting, so the wait stops at once, as it does on an unreadable read. With
    C(wait=false) it reads once.
  - With O(name) it judges that one ManagedCluster by a named read instead (the per-delete
    check), never waits, and refuses with reason C(managed_cluster_no_longer_detached).
  - Read-only; always reports C(changed=false) and runs unchanged in check mode. It reads no
    Secret. An unexpected error fails the task with a sanitized message, with reason
    C(managed_cluster_inventory_unverifiable) for the whole inventory, and with reason
    C(unexpected_error) with O(name), which the decommission role never counts as a cluster
    left behind, so it stops the ManagedCluster step as the Python CLI does.
  - The client is built from O(kubeconfig) and O(context) exactly as
    C(acm_uid_guarded_delete) builds its own, and the API server it names is that client's
    host, reduced to C(scheme://host[:port]).
author:
  - ACM Switchover Contributors (@tomazb)
options:
  kubeconfig:
    description:
      - Path to the kubeconfig of the hub to judge. Required; there is no ambient or default
        context fallback.
    type: str
    required: true
  context:
    description: Kubernetes context name within O(kubeconfig). Required for the same reason.
    type: str
    required: true
  request_timeout:
    description:
      - Timeout in seconds for building the client, including its live discovery, and for
        the named read with O(name). Must be a positive finite number; 30 when unset.
      - The strict discovery checks and the list pages of a whole-inventory read keep the
        shared strict-read timeout of 30 seconds, as every other strict read does.
    type: float
    required: false
  name:
    description:
      - Judge only this ManagedCluster, by a named read. A 404 passes with C(state=absent);
        any other unreadable answer fails with reason C(unverifiable).
    type: str
    required: false
  wait:
    description:
      - Re-read until every judged ManagedCluster is detached or already deleting, up to the
        lease-derived bound. It never changes what passes. Not accepted with O(name).
      - Only the integrated switchover sets it, with O(report_only), in finalization's
        read-only wait before its migration evidence check. The decommission role's own check
        reads once afterwards and decides. The decommission role never waits.
    type: bool
    default: false
  report_only:
    description:
      - Report the outcome without deciding anything. The task never fails on what it
        read, on an unreadable inventory or on an unexpected error; C(passed) and
        C(reason) only describe what the wait saw. Invalid arguments still fail.
      - Accepted only with O(wait=true) and never with O(name), so a gate or a per-delete
        check can never be made report-only.
    type: bool
    default: false
  poll_interval:
    description: Seconds between re-reads while waiting. Must be a positive finite number.
    type: float
    default: 15
  teardown_records_present:
    description:
      - Whether the checkpoint already holds ManagedCluster teardown records. Only consulted
        when the ManagedCluster kind is positively not served; without records that refuses
        as an unverifiable inventory.
    type: bool
    default: false
"""

EXAMPLES = r"""
- name: Require detached ManagedClusters before decommission
  tomazb.acm_switchover.acm_managed_cluster_detachment:
    kubeconfig: "{{ acm_switchover_hubs.primary.kubeconfig }}"
    context: "{{ acm_switchover_hubs.primary.context }}"
  register: _acm_mc_detachment
"""

RETURN = r"""
changed:
  description: Always false.
  type: bool
  returned: always
passed:
  description: True only when every judged ManagedCluster is detached or already deleting.
  type: bool
  returned: always
reason:
  description:
    - Empty when C(passed). Otherwise C(managed_clusters_not_detached),
      C(managed_cluster_inventory_unverifiable), C(managed_cluster_no_longer_detached),
      C(unverifiable) (a named read that cannot be judged), C(unexpected_error) (an unexpected
      failure with O(name)) or C(invalid_argument).
  type: str
  returned: always
message:
  description: The refusal text naming the hub and every blocking cluster; empty when C(passed).
  type: str
  returned: always
hub:
  description: The kube context and the API server URL (C(scheme://host[:port]) only).
  type: dict
  returned: always
hub_text:
  description: The hub as operator messages name it.
  type: str
  returned: always
clusters:
  description: Every judged ManagedCluster as C(name) and C(state), sorted by name.
  type: list
  elements: dict
  returned: always
counts:
  description: How many judged ManagedClusters are in each state.
  type: dict
  returned: always
counts_text:
  description: The counts as one operator line.
  type: str
  returned: always
wait_bound_seconds:
  description: The wait bound fixed at the first judged read; 0 when it could not be judged.
  type: int
  returned: always
waited:
  description: Whether this run waited for the clusters to detach.
  type: bool
  returned: always
progress:
  description: The counts line of every re-read while waiting.
  type: list
  elements: str
  returned: always
state:
  description: With O(name), the judged state of that ManagedCluster, or C(absent).
  type: str
  returned: with O(name)
cluster:
  description: With O(name), the judged ManagedCluster's name.
  type: str
  returned: with O(name)
"""

import math  # noqa: E402
import time  # noqa: E402

from ansible.module_utils.basic import AnsibleModule  # noqa: E402

from ansible_collections.tomazb.acm_switchover.plugins.module_utils.k8s_auth_env import (  # noqa: E402
    refuse_k8s_auth_env,
)
from ansible_collections.tomazb.acm_switchover.plugins.module_utils.k8s_read import strict_read  # noqa: E402
from ansible_collections.tomazb.acm_switchover.plugins.module_utils.managed_cluster_detachment import (  # noqa: E402
    PASSING_STATES,
    REASON_INVENTORY_UNVERIFIABLE,
    REASON_NO_LONGER_DETACHED,
    REASON_NOT_DETACHED,
    MalformedManagedClusterInventory,
    classify_for_delete,
    format_counts,
    format_delete_refusal,
    format_gate_refusal,
    format_hub,
    format_inventory_refusal,
    judge_managed_clusters,
    public_api_server,
)
from ansible_collections.tomazb.acm_switchover.plugins.module_utils.uid_guarded_delete import (  # noqa: E402
    DEFAULT_REQUEST_TIMEOUT,
    build_dynamic_client,
    normalize_timeout,
)

MANAGED_CLUSTER_API_VERSION = "cluster.open-cluster-management.io/v1"
MANAGED_CLUSTER_KIND = "ManagedCluster"
MANAGED_CLUSTER_RESOURCE = "managedclusters"

REASON_INVALID_ARGUMENT = "invalid_argument"
REASON_UNVERIFIABLE = "unverifiable"
#: The per-delete check failed unexpectedly. Not `unverifiable`: the decommission role counts
#: an unreadable named read as a cluster left behind and goes on, but an unexpected failure
#: stops the ManagedCluster step, as an unexpected exception stops it in the Python CLI.
REASON_UNEXPECTED_ERROR = "unexpected_error"
STATE_ABSENT = "absent"


class StrictReadClient:
    """The client surface ``strict_read`` uses, over one explicitly routed DynamicClient.

    The same surface ``kubernetes.core`` gives ``strict_read`` elsewhere, built instead
    from ``build_dynamic_client``: the kubeconfig file and context the deletes use, with
    no ``K8S_AUTH_*`` environment merged in, so the gate judges the cluster the deletes
    act on.
    """

    def __init__(self, dynamic_client):
        self.client = dynamic_client

    def resource(self, kind, api_version):
        return self.client.resources.get(kind=kind, api_version=api_version)

    def get(self, resource, **params):
        return resource.get(**params)


def client_api_server(dynamic_client) -> str:
    """The client's API server host as ``scheme://host[:port]``, or ``unknown``."""
    api_client = getattr(dynamic_client, "client", None)
    configuration = getattr(api_client, "configuration", None)
    return public_api_server(getattr(configuration, "host", None))


def judge(api_client, *, teardown_records_present):
    """One fresh strict list, judged; ``None`` when it cannot be read or judged."""
    status, resources, _revision = strict_read(
        api_client,
        read_mode="list",
        api_version=MANAGED_CLUSTER_API_VERSION,
        kind=MANAGED_CLUSTER_KIND,
        resource_name=MANAGED_CLUSTER_RESOURCE,
    )
    if status == "kind_not_served":
        # With no teardown record, an unserved kind is no evidence that this is an old hub
        # whose clusters were already removed: refuse as an unverifiable inventory.
        return judge_managed_clusters([]) if teardown_records_present else None
    if status != "ok":
        return None
    try:
        return judge_managed_clusters(resources)
    except MalformedManagedClusterInventory:
        return None


def _base_result(context, api_server) -> dict:
    return {
        "passed": False,
        "reason": "",
        "message": "",
        "hub": {"context": context or "", "api_server": public_api_server(api_server)},
        "hub_text": format_hub(context, api_server),
        "clusters": [],
        "counts": {},
        "counts_text": "",
        "wait_bound_seconds": 0,
        "waited": False,
        "progress": [],
    }


def evaluate(
    api_client,
    *,
    context,
    api_server,
    wait,
    poll_interval,
    teardown_records_present=False,
    sleep=time.sleep,
    monotonic=time.monotonic,
):
    """The gate's whole decision as the module result, minus ``changed``.

    ``api_client`` may be ``None`` when no client could be built; that is an unreadable
    inventory. ``sleep`` and ``monotonic`` are injectable so the wait is testable.
    """
    result = _base_result(context, api_server)
    progress = result["progress"]

    def unverifiable():
        result.update(
            passed=False,
            reason=REASON_INVENTORY_UNVERIFIABLE,
            message=format_inventory_refusal(context, api_server),
        )
        return result

    def read():
        if api_client is None:
            return None
        return judge(api_client, teardown_records_present=teardown_records_present)

    judgement = read()
    if judgement is None:
        return unverifiable()

    # Fixed at the first read, so the reported bound and the refusal's waited time agree.
    bound = judgement.wait_bound_seconds
    waited_seconds = None
    if not judgement.passed and wait and judgement.waitable:
        result["waited"] = True
        deadline = monotonic() + bound
        while True:
            remaining = deadline - monotonic()
            if remaining <= 0:
                waited_seconds = bound
                break
            sleep(min(poll_interval, remaining))
            current = read()
            if current is None:
                return unverifiable()
            judgement = current
            progress.append(format_counts(judgement))
            if judgement.passed or not judgement.waitable:
                break

    result.update(
        passed=judgement.passed,
        clusters=[{"name": name, "state": state} for name, state in judgement.states],
        counts=judgement.counts(),
        counts_text=format_counts(judgement),
        wait_bound_seconds=bound,
    )
    if not judgement.passed:
        result.update(
            reason=REASON_NOT_DETACHED,
            message=format_gate_refusal(context, api_server, judgement, waited_seconds=waited_seconds),
        )
    return result


def evaluate_one(api_client, *, name, context, api_server, request_timeout=None):
    """The per-delete check: judge one ManagedCluster by a named read.

    ``request_timeout`` bounds the named GET; ``None`` keeps the strict-read default. It
    is sent as a ``(connect, read)`` pair: the oldest supported kubernetes client treats
    only an int or a pair as a timeout, so a fractional scalar would leave the GET
    unbounded.
    """
    result = _base_result(context, api_server)
    result.update(cluster=name, state="")
    status, resources, _revision = (
        strict_read(
            api_client,
            read_mode="get",
            api_version=MANAGED_CLUSTER_API_VERSION,
            kind=MANAGED_CLUSTER_KIND,
            resource_name=MANAGED_CLUSTER_RESOURCE,
            name=name,
            request_timeout=None if request_timeout is None else (request_timeout, request_timeout),
        )
        if api_client is not None
        else ("error", [], None)
    )
    if status == "not_found":
        result.update(passed=True, state=STATE_ABSENT)
        return result
    if status != "ok" or len(resources) != 1:
        result.update(
            reason=REASON_UNVERIFIABLE,
            message=(
                f"Cannot read ManagedCluster {name} on {format_hub(context, api_server)}, so it "
                "cannot be proven detached. It was not deleted."
            ),
        )
        return result
    state = classify_for_delete(resources[0])
    result.update(state=state, clusters=[{"name": name, "state": state}])
    if state in PASSING_STATES:
        result["passed"] = True
        return result
    result.update(
        reason=REASON_NO_LONGER_DETACHED,
        message=format_delete_refusal(context, api_server, name, state),
    )
    return result


def _invalid_argument(module, message):
    module.fail_json(changed=False, passed=False, reason=REASON_INVALID_ARGUMENT, msg=message)


def _valid_poll_interval(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value > 0


def run_module(module):
    params = module.params
    if not _valid_poll_interval(params["poll_interval"]):
        _invalid_argument(module, "poll_interval must be a finite number greater than zero")
        return
    name = params.get("name")
    if name is not None and (not isinstance(name, str) or not name.strip()):
        _invalid_argument(module, "name may not be empty")
        return
    if name is not None and params["wait"]:
        _invalid_argument(module, "wait is not accepted with name: the per-delete check reads once")
        return
    if params["report_only"] and not params["wait"]:
        _invalid_argument(module, "report_only is accepted only with wait: a check that decides is never report-only")
        return
    # fail_json runs outside each handler below: with no exception pending it never
    # formats the caught exception into the result, even with error tracebacks enabled.
    timeout_error = None
    try:
        request_timeout = normalize_timeout(params.get("request_timeout"), "request_timeout", DEFAULT_REQUEST_TIMEOUT)
    except ValueError as exc:
        timeout_error = str(exc)
    if timeout_error is not None:
        _invalid_argument(module, timeout_error)
        return

    context = params["context"]
    try:
        dynamic_client = build_dynamic_client(params["kubeconfig"], context, request_timeout)
    except Exception:  # noqa: BLE001 -- never interpolated: it may echo kubeconfig content
        dynamic_client = None
    api_client = StrictReadClient(dynamic_client) if dynamic_client is not None else None
    api_server = client_api_server(dynamic_client)

    if name is not None:
        result = evaluate_one(
            api_client, name=name, context=context, api_server=api_server, request_timeout=request_timeout
        )
    else:
        result = evaluate(
            api_client,
            context=context,
            api_server=api_server,
            wait=params["wait"],
            poll_interval=params["poll_interval"],
            teardown_records_present=params["teardown_records_present"],
        )
    if result["passed"] or params["report_only"]:
        module.exit_json(changed=False, **result)
        return
    module.fail_json(changed=False, msg=result["message"], **result)


def _argument_spec() -> dict:
    return {
        # no_log: a mapping passed here by mistake is coerced to a string, which would
        # otherwise be echoed in -vvv invocation output.
        "kubeconfig": {"type": "str", "required": True, "no_log": True},
        "context": {"type": "str", "required": True},
        "request_timeout": {"type": "float", "required": False},
        "name": {"type": "str", "required": False},
        "wait": {"type": "bool", "default": False},
        "report_only": {"type": "bool", "default": False},
        "poll_interval": {"type": "float", "default": 15},
        "teardown_records_present": {"type": "bool", "default": False},
    }


def _fail_unexpected(module) -> None:
    """Fail closed on a surprise, with a sanitized message and a reason that stops the step.

    A report-only wait decides nothing, so it reports the same sanitized fields and exits.
    """
    name = module.params.get("name")
    if module.params.get("report_only") and module.params.get("wait") and name is None:
        module.exit_json(
            msg=(
                "The ManagedCluster detachment wait failed before it could judge the inventory. "
                "It decides nothing; the decommission's own check reads again and decides."
            ),
            changed=False,
            passed=False,
            reason=REASON_INVENTORY_UNVERIFIABLE,
            clusters=[],
        )
        return
    if isinstance(name, str) and name.strip():
        module.fail_json(
            msg=(
                f"The detachment check for ManagedCluster {name} failed before it could judge it, so it "
                "cannot be proven detached. It was not deleted."
            ),
            changed=False,
            passed=False,
            reason=REASON_UNEXPECTED_ERROR,
            cluster=name,
            state="",
        )
        return
    module.fail_json(
        msg=(
            "The ManagedCluster detachment check failed before it could judge the inventory, so it "
            "cannot be proven that every ManagedCluster is detached. Nothing was deleted."
        ),
        changed=False,
        passed=False,
        reason=REASON_INVENTORY_UNVERIFIABLE,
        clusters=[],
    )


def main() -> None:
    module = AnsibleModule(argument_spec=_argument_spec(), supports_check_mode=True)
    # #669: before any client exists, so a direct call or a skipped entry check cannot bypass it.
    refuse_k8s_auth_env(module)
    failed_unexpectedly = False
    try:
        run_module(module)
    except SystemExit:
        raise
    except Exception:
        # Programmer and setup surprises stay inside the sanitized contract rather than
        # surfacing a traceback that may carry request or credential material.
        failed_unexpectedly = True
    if failed_unexpectedly:
        # Outside the handler, so fail_json finds no pending exception: even with error
        # tracebacks enabled it reports only this call stack, never the exception text.
        _fail_unexpected(module)


if __name__ == "__main__":
    main()
