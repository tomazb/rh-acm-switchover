# SPDX-License-Identifier: MIT
"""The early, read-only decommission confirmation gate (#517).

Decides from the public confirmation or the current task's real include chain whether a
decommission step may proceed, before the role reads or records anything. Every later
teardown write and UID-guarded delete decides again for itself, so a run that starts past
this gate gains nothing.
"""

from __future__ import annotations

from ansible.plugins.action import ActionBase

from ansible_collections.tomazb.acm_switchover.plugins.plugin_utils.execution_mode import rendered_execution_mode
from ansible_collections.tomazb.acm_switchover.plugins.plugin_utils.protected_inputs import (
    DECOMMISSION_KINDS,
    admission_refusal,
    confirmation_refusal,
    decommission_authorization,
    raise_action_refusal,
)


class ActionModule(ActionBase):
    TRANSFERS_FILES = False
    _VALID_ARGS = frozenset({"kind"})

    def run(self, tmp=None, task_vars=None):
        result = super().run(tmp, task_vars)
        del tmp
        task_vars = task_vars or {}
        refusal = admission_refusal(self._loader)
        if refusal is not None:
            raise_action_refusal(refusal)

        kind = self._task.args.get("kind")
        if kind is not None and kind not in DECOMMISSION_KINDS:
            result.update(failed=True, msg=f"kind must be one of {', '.join(DECOMMISSION_KINDS)}, not {kind!r}.")
            return result
        # A dry-run preview needs no confirmation.
        authorization = "not_required"
        if rendered_execution_mode(task_vars, self._templar) != "dry_run":
            authorization = decommission_authorization(self._task, task_vars, kind=kind, templar=self._templar)
            if authorization is None:
                raise_action_refusal(confirmation_refusal())
        result.update(changed=False, authorization=authorization)
        return result
