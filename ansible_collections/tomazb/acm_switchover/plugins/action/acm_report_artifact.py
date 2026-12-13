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
    """Return the absolute path of the checkpoint file the writer must not overwrite.

    Any string ``path``, whitespace included, is resolved with ``os.path.abspath`` against
    the controller's working directory, exactly as ``checkpoint_phase`` resolves it (it
    accepts a whitespace-only path and uses that file). Only a missing, null or empty ``path``
    falls back to the default checkpoint path: with checkpointing disabled ``checkpoint_phase``
    never reads the path, and with it enabled the run refuses an empty one itself (input
    validation and ``checkpoint_phase``), so the default is the only checkpoint file such a
    run can leave or find. That config must never fail the report write itself. ``enabled``
    is not consulted: a checkpoint left by an earlier run is protected too.

    Raises ValueError when the config is not a mapping (the task omitted ``checkpoint``) or
    ``path`` is set to something other than a string.
    """
    if not isinstance(checkpoint_config, Mapping):
        raise ValueError(
            "checkpoint is required: pass the run's acm_switchover_execution.checkpoint (or {} for the default path) "
            "so the writer can refuse a destination that aliases the checkpoint."
        )
    path = checkpoint_config.get("path")
    if path is None or path == "":
        path = CHECKPOINT_DEFAULT_PATH
    elif not isinstance(path, str):
        raise ValueError(f"checkpoint.path must be a string, got {type(path).__name__}.")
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
