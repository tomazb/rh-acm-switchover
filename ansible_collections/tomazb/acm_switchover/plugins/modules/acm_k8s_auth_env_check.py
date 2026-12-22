# SPDX-License-Identifier: MIT
from __future__ import annotations

DOCUMENTATION = r"""
---
module: acm_k8s_auth_env_check
short_description: Refuse K8S_AUTH_* connection overrides before any Kubernetes call
description:
  - Fails when any environment variable whose name starts with C(K8S_AUTH_) is set in the
    environment this module runs with. That is the environment the C(kubernetes.core) tasks of
    the same play run with, including a play, block or role C(environment) keyword.
  - C(kubernetes.core) fills every connection option a task does not pass from these
    variables, so the API server and credentials would come from them instead of the hub
    kubeconfig and context in C(acm_switchover_hubs), while the collection's UID-guarded
    deletes and spoke clients use the kubeconfig.
  - Presence alone counts, whatever the value, an empty one included. The failure names the
    variables, sorted, and never their values. There is no opt-out.
  - The collection's playbooks and documented role entries that reach Kubernetes run this
    check, untagged, before their first Kubernetes call. The collection modules that build
    their own clients refuse the same way on their own.
  - Reads only environment variable names; always reports C(changed=false) and runs unchanged
    in check mode.
author:
  - ACM Switchover Contributors (@tomazb)
options: {}
"""

EXAMPLES = r"""
- name: Refuse K8S_AUTH_* connection overrides before any Kubernetes call
  tomazb.acm_switchover.acm_k8s_auth_env_check: {}
"""

RETURN = r"""
changed:
  description: Always false; the check reads only environment variable names.
  returned: always
  type: bool
"""

from ansible.module_utils.basic import AnsibleModule  # noqa: E402

from ansible_collections.tomazb.acm_switchover.plugins.module_utils.k8s_auth_env import (  # noqa: E402
    refuse_k8s_auth_env,
)


def main() -> None:
    module = AnsibleModule(argument_spec={}, supports_check_mode=True)
    refuse_k8s_auth_env(module)
    module.exit_json(changed=False)


if __name__ == "__main__":
    main()
