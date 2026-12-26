#!/usr/bin/python
# -*- coding: utf-8 -*-
# SPDX-License-Identifier: MIT
"""Read observatorium-api and thanos-compact on one hub in one strict pass."""

from __future__ import annotations

DOCUMENTATION = r"""
---
module: acm_observability_workloads
short_description: Read the two Observability workloads of a hub in one strict pass
description:
  - Reads the C(observability-observatorium-api) Deployment and the C(observability-thanos-compact)
    StatefulSet in C(open-cluster-management-observability), one strict GET each, and reports which
    are missing, how many replicas each one asks for, and which are not ready. Every value comes from
    the same pass, so a caller that retries this task never combines an old read of one with a new
    read of the other.
  - A workload is missing only when its absence is proved, by a 404 on a route that live discovery
    still serves. Any other unsuccessful read is C(error), never a missing workload. So is a reply
    that is not the requested object, or whose C(spec.replicas) is not a whole number of 0 or more;
    the API server always sets it. No other part of a reply is returned.
  - Read-only. Owns no retry, limit or scaling policy.
options:
  kubeconfig:
    description: Path to the kubeconfig of the hub. Required; there is no ambient context fallback.
    type: str
    required: true
  context:
    description: Kubernetes context of the hub within C(kubeconfig).
    type: str
    required: true
notes:
  - Invoking tasks should set no_log; the arguments include a kubeconfig path.
author:
  - ACM Switchover Contributors (@tomazb)
"""

EXAMPLES = r"""
- name: Wait until both Observability workloads exist
  tomazb.acm_switchover.acm_observability_workloads:
    kubeconfig: "{{ acm_switchover_hubs.secondary.kubeconfig }}"
    context: "{{ acm_switchover_hubs.secondary.context }}"
  register: _workloads
  retries: 60
  delay: 10
  until: _workloads.read_status | default('error') != 'not_found'
  failed_when: false
  no_log: true
"""

RETURN = r"""
changed:
  description: Always false; this module never mutates the cluster.
  type: bool
  returned: always
read_status:
  description:
    - C(ok) when both workloads exist.
    - C(not_found) when both reads were conclusive and at least one workload is missing.
    - C(error) when a read failed or its result could not be verified, whatever the other one gave.
  type: str
  returned: always
  choices: [ok, not_found, error]
missing:
  description: The workloads proved missing, C(observatorium-api) before C(thanos-compact).
  type: list
  elements: str
  returned: always
unreadable:
  description: The workloads whose read is C(error), in the same order.
  type: list
  elements: str
  returned: always
replicas:
  description: C(spec.replicas) of each workload that was read, by the same names.
  type: dict
  returned: always
not_ready:
  description:
    - The workloads that were read but are not ready, in the same order. A workload is ready when it
      asks for at least one replica, its status covers its current generation, and all its replicas
      are ready. C(observatorium-api) must also have finished its rollout.
  type: list
  elements: str
  returned: always
ready_replicas:
  description: C(status.readyReplicas) of each workload that was read; 0 when it is not a valid count.
  type: dict
  returned: always
"""

from typing import Any

from ansible.module_utils.basic import AnsibleModule  # noqa: E402
from ansible_collections.kubernetes.core.plugins.module_utils.k8s.client import (  # noqa: E402
    get_api_client,
)

from ansible_collections.tomazb.acm_switchover.plugins.module_utils.constants import (  # noqa: E402
    OBSERVABILITY_NAMESPACE,
    OBSERVATORIUM_API_DEPLOYMENT,
    THANOS_COMPACTOR_STATEFULSET,
)
from ansible_collections.tomazb.acm_switchover.plugins.module_utils.k8s_auth_env import (  # noqa: E402
    refuse_k8s_auth_env,
)
from ansible_collections.tomazb.acm_switchover.plugins.module_utils.k8s_read import (  # noqa: E402
    refuse_redirects,
    strict_read,
)

# (name in messages, kind, resource name, object name)
WORKLOADS = (
    ("observatorium-api", "Deployment", "deployments", OBSERVATORIUM_API_DEPLOYMENT),
    ("thanos-compact", "StatefulSet", "statefulsets", THANOS_COMPACTOR_STATEFULSET),
)


def _at_least(value: Any, minimum: Any) -> bool:
    return (
        isinstance(value, int)
        and not isinstance(value, bool)
        and isinstance(minimum, int)
        and not isinstance(minimum, bool)
        and value >= minimum
    )


def _is_requested(workload: Any, kind: str, name: str) -> bool:
    """The reply is the object that was asked for and has a usable replica count."""
    if not isinstance(workload, dict):
        return False
    if workload.get("apiVersion") not in (None, "apps/v1") or workload.get("kind") not in (None, kind):
        return False
    metadata, spec = workload.get("metadata"), workload.get("spec")
    return (
        isinstance(metadata, dict)
        and isinstance(spec, dict)
        and (metadata.get("name"), metadata.get("namespace")) == (name, OBSERVABILITY_NAMESPACE)
        and _at_least(spec.get("replicas"), 0)
    )


def _status(workload: dict) -> dict:
    status = workload.get("status")
    return status if isinstance(status, dict) else {}


def _is_ready(workload: dict, kind: str) -> bool:
    """At least one replica is asked for, and a status of the current generation has them all ready."""
    desired, status = workload["spec"]["replicas"], _status(workload)
    if desired == 0:
        return False
    current = _at_least(status.get("observedGeneration"), workload["metadata"].get("generation"))
    if kind == "StatefulSet":
        return current and _at_least(status.get("readyReplicas"), desired)
    return (
        current
        and all(
            _at_least(status.get(count), desired) for count in ("updatedReplicas", "availableReplicas", "readyReplicas")
        )
        and _at_least(status["updatedReplicas"], status.get("replicas") or 0)
        and _at_least(0, status.get("unavailableReplicas") or 0)
    )


def read_workloads(api_client) -> dict[str, Any]:
    """Read both workloads once and return the module result."""
    missing: list[str] = []
    unreadable: list[str] = []
    replicas: dict[str, int] = {}
    not_ready: list[str] = []
    ready_replicas: dict[str, int] = {}
    for label, kind, resource_name, name in WORKLOADS:
        status, resources, _revision = strict_read(
            api_client,
            read_mode="get",
            api_version="apps/v1",
            kind=kind,
            resource_name=resource_name,
            namespace=OBSERVABILITY_NAMESPACE,
            name=name,
        )
        if status == "ok" and _is_requested(resources[0], kind, name):
            workload = resources[0]
            replicas[label] = workload["spec"]["replicas"]
            if not _is_ready(workload, kind):
                not_ready.append(label)
            ready = _status(workload).get("readyReplicas")
            ready_replicas[label] = ready if _at_least(ready, 0) else 0
        elif status == "not_found":
            missing.append(label)
        else:
            # `kind_not_served` too: every API server serves apps/v1 Deployments and StatefulSets,
            # so discovery without them is a broken answer, not a workload still to be created.
            unreadable.append(label)
    read_status = "error" if unreadable else "not_found" if missing else "ok"
    return {
        "read_status": read_status,
        "missing": missing,
        "unreadable": unreadable,
        "replicas": replicas,
        "not_ready": not_ready,
        "ready_replicas": ready_replicas,
    }


def run_module(module: AnsibleModule) -> None:
    try:
        api_client = get_api_client(kubeconfig=module.params["kubeconfig"], context=module.params["context"])
        refuse_redirects(api_client)
        result = read_workloads(api_client)
    except Exception:  # noqa: BLE001 -- client construction failures echo kubeconfig content
        labels = [label for label, *_rest in WORKLOADS]
        result = {"read_status": "error", "missing": [], "unreadable": labels, "replicas": {}}
        result.update(not_ready=[], ready_replicas={})
    module.exit_json(changed=False, **result)


def main() -> None:
    module = AnsibleModule(
        argument_spec={
            "kubeconfig": {"type": "str", "required": True},
            "context": {"type": "str", "required": True},
        },
        supports_check_mode=True,
    )
    # #669: before any client exists, so a direct call or a skipped entry check cannot bypass it.
    refuse_k8s_auth_env(module)
    run_module(module)


if __name__ == "__main__":
    main()
