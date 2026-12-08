"""ManagedCluster detachment filters for the decommission role's per-delete check (#629).

Thin wrappers over ``plugins/module_utils/managed_cluster_detachment.py``, the collection's
one judgement of runbook Step 14.3. They read nothing: the role passes the object its own
named strict read returned, the same read the UID check uses.
"""

from __future__ import annotations

from ansible.errors import AnsibleFilterError

from ansible_collections.tomazb.acm_switchover.plugins.module_utils.managed_cluster_detachment import (
    classify_for_delete,
    format_delete_refusal,
)


def acm_mc_detachment_state(item):
    """The per-delete state of one ManagedCluster object; malformed is ``unverifiable``."""
    return classify_for_delete(item)


def acm_mc_delete_refusal(state, name, context, api_server):
    """The refusal text for one ManagedCluster delete that is no longer detached."""
    if not isinstance(name, str) or not name:
        raise AnsibleFilterError("acm_mc_delete_refusal requires the ManagedCluster name")
    return format_delete_refusal(context, api_server, name, state)


class FilterModule(object):
    def filters(self):
        return {
            "acm_mc_detachment_state": acm_mc_detachment_state,
            "acm_mc_delete_refusal": acm_mc_delete_refusal,
        }
