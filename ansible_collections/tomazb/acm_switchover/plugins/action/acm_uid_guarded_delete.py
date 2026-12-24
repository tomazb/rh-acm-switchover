# SPDX-License-Identifier: MIT
"""Controller gate in front of the ``acm_uid_guarded_delete`` module (#517).

Refuses, in this order and before any module is dispatched: ``K8S_AUTH_*`` in the controller
environment or the task's keyword (#669), reserved internal names supplied as extra vars, and,
for a delete issued by this collection's decommission role, a teardown of that kind that
neither the public confirmation nor the real include chain authorizes. A check-mode delete of a
dry-run preview needs no confirmation. The module then runs with the task's own arguments and
check mode, and its result is returned as it is. A call from another role, or straight from a
play, keeps the module's own contract.
"""

from __future__ import annotations

from ansible.plugins.action import ActionBase

from ansible_collections.tomazb.acm_switchover.plugins.plugin_utils.execution_mode import rendered_execution_mode
from ansible_collections.tomazb.acm_switchover.plugins.plugin_utils.k8s_auth_env import k8s_auth_env_task_refusal
from ansible_collections.tomazb.acm_switchover.plugins.plugin_utils.protected_inputs import (
    admission_refusal,
    confirmation_refusal,
    decommission_authorization,
    raise_action_refusal,
    task_in_collection_role,
)


class ActionModule(ActionBase):
    TRANSFERS_FILES = False
    _supports_check_mode = True
    _supports_async = True
    MODULE_NAME = "tomazb.acm_switchover.acm_uid_guarded_delete"

    def run(self, tmp=None, task_vars=None):
        result = super().run(tmp, task_vars)
        del tmp
        task_vars = task_vars or {}
        k8s_auth_refusal = k8s_auth_env_task_refusal(self)
        if k8s_auth_refusal is not None:
            result.update(k8s_auth_refusal)
            return result
        refusal = admission_refusal(self._loader)
        if refusal is not None:
            raise_action_refusal(refusal)

        if task_in_collection_role(self._task, "decommission"):
            preview = rendered_execution_mode(task_vars, self._templar) == "dry_run" and self._play_context.check_mode
            kind = self._task.args.get("kind")
            if not preview and not decommission_authorization(self._task, task_vars, kind=kind, templar=self._templar):
                raise_action_refusal(confirmation_refusal())

        wrap_async = bool(getattr(self._task, "async_val", 0)) and not getattr(
            self._connection, "has_native_async", False
        )
        result.update(
            self._execute_module(
                module_name=self.MODULE_NAME,
                module_args=self._task.args,
                task_vars=task_vars,
                wrap_async=wrap_async,
            )
        )
        return result
