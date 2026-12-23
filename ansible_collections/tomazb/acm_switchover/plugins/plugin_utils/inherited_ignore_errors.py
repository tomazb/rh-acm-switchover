# -*- coding: utf-8 -*-
# SPDX-License-Identifier: MIT
"""Refuse a role or play whose caller hands it ``ignore_errors: true`` (#742).

The roles stop unsafe work with ``fail`` and ``assert`` and record it in a ``rescue``. A task that
inherits ``ignore_errors: true`` from the play, a block, a ``roles:`` entry, ``import_role`` or the
``apply`` of ``include_role`` is ignored when it fails and no ``rescue`` runs, so a role would
continue with the write it has just refused.

The entry check's own task sets ``ignore_errors: false``, so the caller's value is read from the
task's parent, the way Ansible core itself resolves it: the nearest block or role that sets the
keyword wins, and the keywords of a dynamic include do not count. A template is resolved with the
entry task's variables. Core has no public interface for this, so anything unexpected, a value
that cannot be resolved included, refuses with a fixed message that quotes nothing.
"""

from __future__ import annotations

from ansible.module_utils.parsing.convert_bool import boolean

IGNORED_MESSAGE = (
    "Refusing before any Kubernetes request: ignore_errors is true here, inherited from the play, a block, "
    "a roles entry, import_role or the apply of include_role. Ansible would ignore this collection's safety "
    "refusals and run the writes they stop. Remove ignore_errors there. To handle a failed run, call the role "
    "with include_role in a block that has a rescue."
)
UNRESOLVED_MESSAGE = (
    "Refusing before any Kubernetes request: ignore_errors, inherited from the play, a block or a role, could "
    "not be resolved to true or false, so this collection's safety refusals could be ignored. Remove "
    "ignore_errors there, or set it to false."
)


def _errors_are_ignored(action) -> bool:
    """Whether the action's task would ignore its errors if it did not set ``ignore_errors`` itself."""
    # Imported here so that a core without it is refused like any other change, not a traceback.
    from ansible.utils.sentinel import Sentinel

    value = action._task._parent._get_parent_attribute("ignore_errors")
    if value is None or value is Sentinel:
        return False
    return boolean(action._templar.template(value), strict=True)


def inherited_ignore_errors_refusal(action):
    """The failed result an entry check returns before any dispatch, or ``None`` when errors count."""
    try:
        ignored = _errors_are_ignored(action)
    except Exception:  # any templating, type or interface error: never report or chain its text
        return {"failed": True, "changed": False, "msg": UNRESOLVED_MESSAGE}
    if ignored:
        return {"failed": True, "changed": False, "msg": IGNORED_MESSAGE}
    return None
