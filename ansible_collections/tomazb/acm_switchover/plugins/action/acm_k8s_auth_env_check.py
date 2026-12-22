# SPDX-License-Identifier: MIT
"""Controller side of ``acm_k8s_auth_env_check`` (#669).

The check runs here, before any module is dispatched: a dispatched module's command carries the
task's ``environment`` keyword, and the local connection prints that command, values included,
under ``-vvv``. On the local connection the module would see exactly what is checked here (the
controller's environment plus the keyword), so nothing is dispatched. On any other connection the
keyword is refused here first, then the module checks the remote environment itself.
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
        if getattr(self._connection, "transport", None) == "local":
            result.update(changed=False)
            return result
        result.update(self._execute_module(module_name=self.MODULE_NAME, module_args={}, task_vars=task_vars))
        return result
