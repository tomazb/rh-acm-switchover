# SPDX-License-Identifier: MIT
"""Controller side of ``acm_k8s_auth_env_check`` (#669, #742).

The controller's environment and the task's ``environment`` keyword are checked here first,
before any module is dispatched: a dispatched module's command carries the keyword, and the
local connection prints that command, values included, under ``-vvv``. Once they are clean the
module is dispatched on every connection, the local one included, and checks the environment it
actually runs in: an interpreter (``ansible_python_interpreter``) or a remote host can add
``K8S_AUTH_*`` variables the controller does not have. Only the module's positive clean result
counts; an empty, skipped or malformed result fails closed with a fixed message.

A caller's inherited ``ignore_errors: true`` is refused here too, before the dispatch: under it
the refusals that protect the collection's writes would be ignored.
"""

from __future__ import annotations

from ansible.plugins.action import ActionBase

from ansible_collections.tomazb.acm_switchover.plugins.plugin_utils.inherited_ignore_errors import (
    inherited_ignore_errors_refusal,
)
from ansible_collections.tomazb.acm_switchover.plugins.plugin_utils.k8s_auth_env import (
    CHECK_MODULE,
    k8s_auth_env_check_refusal,
    k8s_auth_env_task_refusal,
)


class ActionModule(ActionBase):
    TRANSFERS_FILES = False
    _VALID_ARGS: frozenset[str] = frozenset()
    MODULE_NAME = CHECK_MODULE

    def run(self, tmp=None, task_vars=None):
        result = super().run(tmp, task_vars)
        del tmp

        refusal = k8s_auth_env_task_refusal(self) or inherited_ignore_errors_refusal(self)
        if refusal is not None:
            result.update(refusal)
            return result
        checked = self._execute_module(module_name=self.MODULE_NAME, module_args={}, task_vars=task_vars)
        # Only a positive clean result counts: an empty, skipped or malformed one fails closed.
        refusal = k8s_auth_env_check_refusal(checked)
        if refusal is not None:
            result.update(refusal)
            return result
        result.update(changed=False, k8s_auth_env_clean=True)
        return result
