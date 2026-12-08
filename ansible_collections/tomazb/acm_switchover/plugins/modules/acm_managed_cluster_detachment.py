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
    not pass. A positively unserved ManagedCluster kind leaves nothing to judge.
  - With C(wait=true) it re-reads until every judged cluster passes, for at most five times
    the largest C(spec.leaseDurationSeconds) (60 when missing, zero or not an integer) plus
    60 seconds. With C(wait=false) it reads once.
  - Read-only; always reports C(changed=false) and runs unchanged in check mode. It reads no
    Secret. The API server it names comes from the kubeconfig file and context, never from
    a credential option.
author:
  - ACM Switchover Contributors (@tomazb)
options:
  wait:
    description:
      - Re-read until every judged ManagedCluster is detached or already deleting, up to the
        lease-derived bound. Only the integrated switchover sets it; it never changes what passes.
    type: bool
    default: false
  poll_interval:
    description: Seconds between re-reads while waiting.
    type: float
    default: 15
extends_documentation_fragment:
  - kubernetes.core.k8s_auth_options
"""

EXAMPLES = r"""
- name: Require detached ManagedClusters before decommission
  tomazb.acm_switchover.acm_managed_cluster_detachment:
    kubeconfig: "{{ acm_switchover_hubs.primary.kubeconfig }}"
    context: "{{ acm_switchover_hubs.primary.context }}"
  register: acm_switchover_mc_detachment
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
    - Empty when C(passed). Otherwise C(managed_clusters_not_detached) or
      C(managed_cluster_inventory_unverifiable).
  type: str
  returned: always
message:
  description: The refusal text naming the hub and every blocking cluster; empty when C(passed).
  type: str
  returned: always
hub:
  description: The kube context and the API server URL (scheme, host, port and path only).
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
  description: The wait bound derived from the last judged inventory; 0 when it could not be judged.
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
"""

import time
from copy import deepcopy

from ansible.module_utils.basic import AnsibleModule
from ansible_collections.kubernetes.core.plugins.module_utils.args_common import AUTH_ARG_SPEC
from ansible_collections.kubernetes.core.plugins.module_utils.k8s.client import get_api_client

from ansible_collections.tomazb.acm_switchover.plugins.module_utils.k8s_read import strict_read
from ansible_collections.tomazb.acm_switchover.plugins.module_utils.kubeconfig_file import (
    load_kubeconfig_file,
    select_context_entries,
)
from ansible_collections.tomazb.acm_switchover.plugins.module_utils.managed_cluster_detachment import (
    REASON_INVENTORY_UNVERIFIABLE,
    REASON_NOT_DETACHED,
    MalformedManagedClusterInventory,
    format_counts,
    format_gate_refusal,
    format_hub,
    format_inventory_refusal,
    judge_managed_clusters,
    public_api_server,
)

MANAGED_CLUSTER_API_VERSION = "cluster.open-cluster-management.io/v1"


def hub_api_server(kubeconfig, context):
    """The context's cluster ``server`` from the kubeconfig file, or ``None``.

    Display only: a file that cannot be loaded under the validated contract names no
    server rather than failing the check. Never reads a credential option.
    """
    if not isinstance(kubeconfig, str) or not kubeconfig:
        return None
    try:
        document = load_kubeconfig_file(kubeconfig)
        _name, cluster_entry, _user, _reference = select_context_entries(document, context)
    except Exception:
        return None
    cluster = (cluster_entry or {}).get("cluster")
    server = cluster.get("server") if isinstance(cluster, dict) else None
    return server if isinstance(server, str) else None


def judge(client):
    """One fresh strict read, judged; ``None`` when it cannot be read or judged."""
    status, resources, _revision = strict_read(
        client,
        read_mode="list",
        api_version=MANAGED_CLUSTER_API_VERSION,
        kind="ManagedCluster",
        resource_name="managedclusters",
    )
    if status == "kind_not_served":
        return judge_managed_clusters([])
    if status != "ok":
        return None
    try:
        return judge_managed_clusters(resources)
    except MalformedManagedClusterInventory:
        return None


def evaluate(client, *, context, api_server, wait, poll_interval, sleep=time.sleep, monotonic=time.monotonic):
    """The gate's whole decision as the module result, minus ``changed``.

    ``client`` may be ``None`` when no API client could be built; that is an unreadable
    inventory. ``sleep`` and ``monotonic`` are injectable so the wait is testable.
    """
    progress: list = []
    result = {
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
        "progress": progress,
    }

    def unverifiable():
        result.update(
            passed=False,
            reason=REASON_INVENTORY_UNVERIFIABLE,
            message=format_inventory_refusal(context, api_server),
        )
        return result

    judgement = judge(client) if client is not None else None
    if judgement is None:
        return unverifiable()

    waited_seconds = None
    if not judgement.passed and wait:
        result["waited"] = True
        waited_seconds = judgement.wait_bound_seconds
        deadline = monotonic() + judgement.wait_bound_seconds
        while True:
            remaining = deadline - monotonic()
            if remaining <= 0:
                break
            sleep(min(poll_interval, remaining))
            current = judge(client)
            if current is None:
                return unverifiable()
            judgement = current
            progress.append(format_counts(judgement))
            if judgement.passed:
                break

    result.update(
        passed=judgement.passed,
        clusters=[{"name": name, "state": state} for name, state in judgement.states],
        counts=judgement.counts(),
        counts_text=format_counts(judgement),
        wait_bound_seconds=judgement.wait_bound_seconds,
    )
    if not judgement.passed:
        result.update(
            reason=REASON_NOT_DETACHED,
            message=format_gate_refusal(context, api_server, judgement, waited_seconds=waited_seconds),
        )
    return result


def run_module(module):
    params = module.params
    if params["poll_interval"] <= 0:
        module.fail_json(changed=False, msg="poll_interval must be greater than zero")
        return
    context = params.get("context")
    api_server = hub_api_server(params.get("kubeconfig"), context)
    try:
        client = get_api_client(**params)
    except Exception:
        client = None
    result = evaluate(
        client,
        context=context,
        api_server=api_server,
        wait=params["wait"],
        poll_interval=params["poll_interval"],
    )
    module.exit_json(changed=False, **result)


def main():
    spec = deepcopy(AUTH_ARG_SPEC)
    spec.update(
        wait={"type": "bool", "default": False},
        poll_interval={"type": "float", "default": 15},
    )
    run_module(AnsibleModule(argument_spec=spec, supports_check_mode=True))


if __name__ == "__main__":
    main()
