# SPDX-License-Identifier: MIT
"""The role entries and the re-pause proof an argocd_manage task has, for action tests (#517)."""

import json
from unittest.mock import MagicMock

from ansible.playbook.role_include import IncludeRole

from ansible_collections.tomazb.acm_switchover.plugins.action.checkpoint_phase import invocation_id
from ansible_collections.tomazb.acm_switchover.plugins.plugin_utils.attempt_proofs import begin_repause


class ArgoCDRole:
    """This collection's argocd_manage role entry, as a task's ``_role`` names it."""

    _role_collection = "tomazb.acm_switchover"
    _role_path = "/collections/tomazb/acm_switchover/roles/argocd_manage"

    def __init__(self, uuid="recovery-entry", tasks_from=None):
        self._uuid = uuid
        self._from_files = {"tasks": tasks_from} if tasks_from else {}

    def get_name(self, include_role_fqcn=True):
        return "argocd_manage"


def recovery_role(uuid="recovery-entry", tasks_from="repause_recovery"):
    return ArgoCDRole(uuid, tasks_from)


def in_recovery_file(action, *, role=None, play_uuid="play-1"):
    """Place the task of ``action`` in the role entry whose task file is repause_recovery.yml."""
    action._task._role = role or recovery_role()
    action._task._parent = None
    action._task.get_play.return_value = MagicMock(_uuid=play_uuid)
    return action


def in_hub_include(action, *, parent=None, hub_role=None, play_uuid="play-1"):
    """Place the task of ``action`` in the whole role that ``parent`` includes for one hub."""
    role = hub_role or ArgoCDRole("hub-entry")
    include = IncludeRole()
    include._role_path = role._role_path
    include._parent_role = parent or recovery_role()
    action._task._role = role
    action._task._parent = include
    action._task.get_play.return_value = MagicMock(_uuid=play_uuid)
    return action


def begun_replay(path, *, phase="activation", operation=None, **where):
    """The proof ``argocd_proof: begin`` issues for the marker the checkpoint at ``path`` records."""
    task = in_recovery_file(MagicMock(), **where)._task
    checkpoint = json.loads(path.read_text(encoding="utf-8"))
    return begin_repause(
        task, checkpoint, str(path), phase=phase, operation=operation or {}, invocation=invocation_id()
    )


def complete_replay(path, *, run_id="r", **begin):
    """A begun replay in which every hub of the operation was paused under ``run_id``."""
    replay = begun_replay(path, **begin)
    outcome = {"outcome": "paused", "run_id": run_id} if run_id else {"outcome": "already_paused", "run_id": ""}
    return {**replay, "outcomes": {hub: dict(outcome) for hub in replay["hubs"]}}
