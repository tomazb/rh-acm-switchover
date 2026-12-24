# SPDX-License-Identifier: MIT
"""Controller side of ``acm_k8s_auth_env_check`` (#669, #742, #515).

The controller's environment and the task's ``environment`` keyword are checked here first,
before any module is dispatched: a dispatched module's command carries the keyword, and the
local connection prints that command, values included, under ``-vvv``. Once they are clean the
module is dispatched on every connection, the local one included, and checks the environment it
actually runs in: an interpreter (``ansible_python_interpreter``) or a remote host can add
``K8S_AUTH_*`` variables the controller does not have. Only the module's positive clean result
counts; an empty, skipped or malformed result fails closed with a fixed message.

A caller's inherited ``ignore_errors: true`` or ``ignore_unreachable: true`` is refused here too.
It comes before the dispatch, because an unreachable dispatch would itself be ignored.

Once ``K8S_AUTH_*`` and inherited ignore checks pass, templated ``acm_switchover_hubs`` and
templated ``acm_switchover_execution.checkpoint.enabled`` supplied via extra vars (``-e``) are
refused before any Kubernetes request, checkpoint mutation, or report write (#515).
"""

from __future__ import annotations

from ansible.plugins.action import ActionBase

from ansible_collections.tomazb.acm_switchover.plugins.plugin_utils.inherited_ignore import inherited_ignore_refusal
from ansible_collections.tomazb.acm_switchover.plugins.plugin_utils.k8s_auth_env import (
    CHECK_MODULE,
    k8s_auth_env_check_refusal,
    k8s_auth_env_task_refusal,
)
from ansible_collections.tomazb.acm_switchover.plugins.plugin_utils.protected_inputs import (
    raise_action_refusal,
    templated_extra_vars_refusal,
)


class ActionModule(ActionBase):
    TRANSFERS_FILES = False
    _VALID_ARGS: frozenset[str] = frozenset()
    MODULE_NAME = CHECK_MODULE

    def run(self, tmp=None, task_vars=None):
        result = super().run(tmp, task_vars)
        del tmp

        refusal = k8s_auth_env_task_refusal(self) or inherited_ignore_refusal(self)
        if refusal is not None:
            result.update(refusal)
            return result
        checked = self._execute_module(module_name=self.MODULE_NAME, module_args={}, task_vars=task_vars)
        # Only a positive clean result counts: an empty, skipped or malformed one fails closed.
        refusal = k8s_auth_env_check_refusal(checked)
        if refusal is not None:
            result.update(refusal)
            return result
        templated = templated_extra_vars_refusal(self._loader)
        if templated is not None:
            raise_action_refusal(templated)
        result.update(changed=False, k8s_auth_env_clean=True)
        return result
