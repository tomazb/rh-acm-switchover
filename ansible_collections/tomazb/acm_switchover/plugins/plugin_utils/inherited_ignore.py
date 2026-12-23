# -*- coding: utf-8 -*-
# SPDX-License-Identifier: MIT
"""Refuse a role or play whose caller hands it ``ignore_errors`` or ``ignore_unreachable`` true (#742).

A task inherits both keywords from the play, a block, a ``roles:`` entry, ``import_role`` or the
``apply`` of ``include_role``. The roles stop unsafe work with ``fail`` and ``assert`` and record it
in a ``rescue``: under ``ignore_errors: true`` the failure is ignored and no ``rescue`` runs. They
also decide on what they read: under ``ignore_unreachable: true`` a read that did not reach its host
is not a failure and looks like one that found nothing. Either way a role would continue with a
write it must not make.

The entry check's own task sets ``ignore_errors: false``, so the caller's values are read from the
task's parent, the way Ansible core itself resolves them: the nearest block or role that sets the
keyword wins, and the keywords of a dynamic include do not count. A template is resolved with the
entry task's variables. Core has no public interface for this, so anything unexpected, a value
that cannot be resolved included, refuses with a fixed message that quotes nothing.
"""

from __future__ import annotations

from ansible.module_utils.parsing.convert_bool import boolean

# What each keyword would do to the roles, and what to do instead, where there is something.
CONSEQUENCES = {
    "ignore_errors": (
        "Ansible would ignore this collection's safety refusals and run the writes they stop.",
        " To handle a failed run, call the role with include_role in a block with a rescue.",
    ),
    "ignore_unreachable": (
        "Ansible would continue after a read that did not reach its host and run the writes that depend on it.",
        "",
    ),
}
_PREFIX = "Refusing before any Kubernetes request: "


def true_message(keyword: str) -> str:
    consequence, remedy = CONSEQUENCES[keyword]
    return (
        f"{_PREFIX}{keyword} is true here, inherited from the play, a block, a roles entry, import_role or the "
        f"apply of include_role. {consequence} Remove {keyword} there.{remedy}"
    )


def unresolved_message(keyword: str) -> str:
    return (
        f"{_PREFIX}{keyword}, inherited from the play, a block, a roles entry, import_role or the apply of "
        f"include_role, could not be resolved to true or false. Remove {keyword} there, or set it to false."
    )


def _is_inherited_true(action, keyword: str) -> bool:
    """Whether the action's task would have ``keyword`` true if it did not set the keyword itself."""
    # Imported here so that a core without it is refused like any other change, not a traceback.
    from ansible.utils.sentinel import Sentinel

    value = action._task._parent._get_parent_attribute(keyword)
    if value is None or value is Sentinel:
        return False
    return boolean(action._templar.template(value), strict=True)


def inherited_ignore_refusal(action):
    """The failed result an entry check returns before any dispatch, or ``None`` when neither keyword is on."""
    for keyword in CONSEQUENCES:
        try:
            message = true_message(keyword) if _is_inherited_true(action, keyword) else None
        except Exception:  # any templating, type or interface error: never report or chain its text
            message = unresolved_message(keyword)
        if message is not None:
            return {"failed": True, "changed": False, "msg": message}
    return None
