# SPDX-License-Identifier: MIT
"""The one controller-side reading of ``acm_switchover_execution.mode`` (#718, #517).

The checkpoint action decides from it whether it may write, and the decommission
confirmation decides from it whether a run is a preview. Both must read a mode, however it
is supplied, exactly as the roles do.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from ansible.errors import AnsibleActionFail, AnsibleError

from ansible_collections.tomazb.acm_switchover.plugins.module_utils.constants import VALIDATION_EXECUTION_MODE_CHOICES

try:
    from ansible.template import trust_as_template
except ImportError:  # ansible-core < 2.19 renders every string

    def trust_as_template(value):
        return value


def rendered_execution_mode(task_vars: Mapping, templar: Any) -> str:
    """acm_switchover_execution.mode as the roles read it: rendered, and dry_run when absent.

    Task variables hold the supplied text, so a template in the mode, or one that supplies the
    whole mapping, is rendered here (#718). Only the mode is rendered, because another key may
    name a variable this task has no use for.
    """

    def rendered(value):
        try:
            return templar.template(value) if isinstance(value, str) else value
        except AnsibleError as exc:
            raise AnsibleActionFail(f"acm_switchover_execution.mode cannot be rendered: {exc}") from exc

    supplied = task_vars.get("acm_switchover_execution")
    execution = rendered(supplied)
    if execution is None:
        execution = {}
    if not isinstance(execution, Mapping):
        raise AnsibleActionFail("acm_switchover_execution must be a mapping.")
    # ansible-core 2.19 and later drop an omitted key from a mapping they render, so it would pass
    # for an absent one. The expression sees the key that the roles see.
    if isinstance(supplied, str) and "mode" not in execution:
        if rendered(trust_as_template("{{ 'mode' in (acm_switchover_execution or {}) }}")):
            raise _mode_failure("an omitted value")
    return known_execution_mode(rendered(execution.get("mode", "dry_run")))


def known_execution_mode(mode: Any) -> str:
    """Refuse any other value, whatever the caller checked.

    It is no preview: the decommission role deletes in every mode but dry_run. Nor may it save:
    the finalization role proves its hubs only when the mode is execute.
    """
    if mode in VALIDATION_EXECUTION_MODE_CHOICES:
        return mode
    # ansible-core 2.16 renders omit to a placeholder text; later releases refuse to render it.
    raise _mode_failure("an omitted value" if "__omit_place_holder__" in str(mode) else f"'{mode}'")


def _mode_failure(given: str) -> AnsibleActionFail:
    return AnsibleActionFail(f"acm_switchover_execution.mode must be execute, validate or dry_run, not {given}.")
