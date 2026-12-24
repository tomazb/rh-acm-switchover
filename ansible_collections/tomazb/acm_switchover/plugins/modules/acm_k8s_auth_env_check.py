# SPDX-License-Identifier: MIT
from __future__ import annotations

DOCUMENTATION = r"""
---
module: acm_k8s_auth_env_check
short_description: Refuse K8S_AUTH_* connection overrides and inherited ignore keywords before any Kubernetes call
description:
  - Fails when any environment variable whose name starts with C(K8S_AUTH_) is set in the
    controller's environment, in the task's C(environment) keyword (inherited from the play,
    block or role and templated), or in the environment this module runs in, which a module
    interpreter or a remote host can extend.
  - C(kubernetes.core) fills every connection option a task does not pass from these
    variables, so the API server and credentials would come from them in place of the hub
    kubeconfig and context in C(acm_switchover_hubs). The collection's own clients do not read
    them (hub clients use the hub kubeconfig, spoke clients their own kubeconfig snapshots), so
    one run could read one cluster and change another.
  - Presence alone counts, whatever the value, an empty one included. The failure names the
    variables, sorted, and never their values. There is no opt-out.
  - The paired action plugin checks the controller environment and the keyword first, before
    any module is dispatched, because the local connection prints a dispatched module's command,
    keyword environment values included, under C(-vvv). When they are clean it dispatches this
    module on every connection, the local one included, which checks the environment it
    actually runs in.
  - The action plugin also refuses when the task would inherit C(ignore_errors) or
    C(ignore_unreachable) true from the play, a block, a C(roles) entry, C(import_role) or the
    C(apply) of C(include_role). Ansible would then ignore the refusals that protect the
    collection's writes, or take a read that did not reach its host as one that found nothing.
    A value that cannot be resolved to true or false is refused too. C(ignore_errors) on
    C(include_role) itself is not inherited by the role and is not refused.
  - The C(environment) keyword must resolve to the same variable names for every task of the
    run; the check sees it as it resolves for this task.
  - The collection's playbooks and role entries that reach Kubernetes run this check first,
    untagged and with C(ignore_errors) false. The collection modules that build their own
    clients refuse the same names on their own. Every C(checkpoint_phase) call refuses names in
    the controller environment and the C(environment) keyword, and runs this module before each
    live identity read; names that only the module interpreter or a remote host adds are not
    checked by its other calls.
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
k8s_auth_env_clean:
  description:
    - True when the check ran and found no C(K8S_AUTH_*) variable. The collection's action
      plugins accept only this literal true as a clean result; an empty, skipped or failed
      result does not count.
  returned: success
  type: bool
  sample: true
"""

from ansible.module_utils.basic import AnsibleModule  # noqa: E402

from ansible_collections.tomazb.acm_switchover.plugins.module_utils.k8s_auth_env import (  # noqa: E402
    K8S_AUTH_ENV_CLEAN_KEY,
    refuse_k8s_auth_env,
)


def main() -> None:
    module = AnsibleModule(argument_spec={}, supports_check_mode=True)
    refuse_k8s_auth_env(module)
    module.exit_json(changed=False, **{K8S_AUTH_ENV_CLEAN_KEY: True})


if __name__ == "__main__":
    main()
