# SPDX-License-Identifier: MIT
"""Controller-side checkpoint resolution for the report artifact writers (#683).

A module resolves a relative path against its own working directory, which for the
local connection is the playbook directory. ``checkpoint_phase`` is an action plugin and
resolves the checkpoint path against the controller's working directory instead. This
plugin resolves ``checkpoint.path`` here, the same way ``checkpoint_phase`` does, and
hands the module the absolute path, so the module compares the destination with the file
the checkpoint actually lives in.
"""

from __future__ import annotations

import os
from collections.abc import Mapping

from ansible.plugins.action import ActionBase

from ansible_collections.tomazb.acm_switchover.plugins.module_utils.checkpoint import (
    CHECKPOINT_DEFAULT_PATH,
)


def resolve_protected_checkpoint_path(checkpoint_config) -> str:
    """Return the absolute checkpoint path ``checkpoint_phase`` would use for this config.

    Raises ValueError for a missing or malformed config. ``enabled`` is not consulted: a
    checkpoint left by an earlier run is protected too.
    """
    if not isinstance(checkpoint_config, Mapping):
        raise ValueError(
            "checkpoint is required: pass the run's acm_switchover_execution.checkpoint (or {} for the default path) "
            "so the writer can refuse a destination that aliases the checkpoint."
        )
    path = checkpoint_config.get("path", CHECKPOINT_DEFAULT_PATH)
    if not isinstance(path, str) or not path.strip():
        raise ValueError("checkpoint.path must be a non-empty string.")
    return os.path.abspath(path)


class ActionModule(ActionBase):
    """Replace the task's ``checkpoint`` option with the resolved ``checkpoint_path``."""

    TRANSFERS_FILES = False
    MODULE_NAME = "tomazb.acm_switchover.acm_report_artifact"

    def run(self, tmp=None, task_vars=None):
        result = super().run(tmp, task_vars)
        del tmp

        module_args = dict(self._task.args)
        if "checkpoint_path" in module_args:
            result.update(failed=True, msg="checkpoint_path is set by the action plugin; pass checkpoint instead.")
            return result
        try:
            module_args["checkpoint_path"] = resolve_protected_checkpoint_path(module_args.pop("checkpoint", None))
        except ValueError as exc:
            result.update(failed=True, msg=str(exc))
            return result

        result.update(self._execute_module(module_name=self.MODULE_NAME, module_args=module_args, task_vars=task_vars))
        return result
