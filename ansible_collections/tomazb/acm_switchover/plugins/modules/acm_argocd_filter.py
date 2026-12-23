# SPDX-License-Identifier: MIT

from __future__ import annotations

DOCUMENTATION = r"""
---
module: acm_argocd_filter
short_description: Filter Argo CD Applications to only ACM-touching ones
description:
  - Accepts a list of Argo CD Application resources and returns only those
    that manage ACM-related resources (by namespace or kind). No API calls
    are made; the filtering is based on C(status.resources) in each Application,
    the resource list Argo CD last reported.
  - Each returned Application also carries C(autosync_enabled). C(blocked) lists the
    Applications that make a managed auto-sync pause unsafe, with a reason and a message.
author:
  - ACM Switchover Contributors (@tomazb)
options:
  applications:
    description: List of Argo CD Application resource dicts.
    required: true
    type: list
    elements: dict
  whole_hub:
    description:
      - Whether O(applications) has every Application of the hub.
      - Without that, a child that names its parent without a namespace is always in C(blocked),
        because an Application that may manage it can be missing.
    type: bool
    default: false
"""

EXAMPLES = r"""
- name: Identify Argo CD applications that manage ACM resources
  tomazb.acm_switchover.acm_argocd_filter:
    applications: "{{ application_info.resources }}"
    whole_hub: true
  register: acm_applications
"""

from ansible.module_utils.basic import AnsibleModule

from ansible_collections.tomazb.acm_switchover.plugins.module_utils.argocd import (
    filter_acm_applications,
    find_argocd_pause_blockers,
)


def main() -> None:
    module = AnsibleModule(
        argument_spec={
            "applications": {"type": "list", "elements": "dict", "required": True},
            "whole_hub": {"type": "bool", "default": False},
        },
        supports_check_mode=True,
    )
    filtered = filter_acm_applications(module.params["applications"])
    blocked = find_argocd_pause_blockers(module.params["applications"], whole_hub=module.params["whole_hub"])
    module.exit_json(
        changed=False,
        applications=filtered,
        blocked=blocked,
        total=len(module.params["applications"]),
        matched=len(filtered),
        blocked_count=len(blocked),
    )


if __name__ == "__main__":
    main()
