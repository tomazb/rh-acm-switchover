# SPDX-License-Identifier: MIT
"""Controller side of ``acm_k8s_auth_env_check`` (#669).

The controller's environment and the task's ``environment`` keyword are checked here first,
before any module is dispatched: a dispatched module's command carries the keyword, and the
local connection prints that command, values included, under ``-vvv``. Once they are clean the
module is dispatched on every connection, the local one included, and checks the environment it
actually runs in: an interpreter (``ansible_python_interpreter``) or a remote host can add
``K8S_AUTH_*`` variables the controller does not have.
"""

from __future__ import annotations

from ansible.plugins.action import ActionBase

from ansible_collections.tomazb.acm_switchover.plugins.plugin_utils.k8s_auth_env import (
    k8s_auth_env_task_refusal,
)


class ActionModule(ActionBase):
    TRANSFERS_FILES = False
    _VALID_ARGS: frozenset[str] = frozenset()
    MODULE_NAME = "tomazb.acm_switchover.acm_k8s_auth_env_check"

    def run(self, tmp=None, task_vars=None):
        result = super().run(tmp, task_vars)
        del tmp

        refusal = k8s_auth_env_task_refusal(self)
        if refusal is not None:
            result.update(refusal)
            return result
        result.update(self._execute_module(module_name=self.MODULE_NAME, module_args={}, task_vars=task_vars))
        return result
