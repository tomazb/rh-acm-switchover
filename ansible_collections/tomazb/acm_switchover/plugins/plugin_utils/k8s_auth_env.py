# -*- coding: utf-8 -*-
# SPDX-License-Identifier: MIT
"""Controller-side ``K8S_AUTH_*`` check for the collection's action plugins (#669).

A module a task dispatches runs with the controller's environment plus the task's
``environment`` keyword, which Ansible inherits from the play, block, role and task and
templates. ``kubernetes.core`` reads ``K8S_AUTH_*`` from that combined environment, so an action
plugin that dispatches a Kubernetes read, writes collection state or stands in for a module must
check both, on the controller, before it dispatches anything: the local connection logs the
keyword environment, values included, in the command it prints under ``-vvv``. The module
interpreter (or a remote host) can add variables the controller does not have, so a clean
result here is followed by the check module, which checks the environment it runs in.

The keyword environment is resolved the way ``ActionBase._compute_environment_string`` resolves
it (each entry templated in order, merged, the result templated again), without building the
shell prefix. Only names are kept. A resolution error that reaches this helper refuses with a
fixed message, because its text could quote a value; Ansible's own validation of an invalid
keyword runs earlier and can print it.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from ansible_collections.tomazb.acm_switchover.plugins.module_utils.k8s_auth_env import (
    K8S_AUTH_ENV_CLEAN_KEY,
    K8S_AUTH_ENV_PREFIX,
    K8S_AUTH_REFUSAL_PREFIX,
    k8s_auth_env_message,
    k8s_auth_env_names,
)

CHECK_MODULE = "tomazb.acm_switchover.acm_k8s_auth_env_check"

CHECK_INCOMPLETE_MESSAGE = (
    "Refusing before any Kubernetes request: the K8S_AUTH_* check of the environment the task's "
    "modules run in did not complete, so that environment is unverified. Make sure the module "
    "interpreter (ansible_python_interpreter) runs collection modules normally, and set no "
    "K8S_AUTH_* variable in it."
)


def k8s_auth_env_check_refusal(result):
    """The failed result to return for a check module result, or ``None`` when it proves clean.

    Clean only when ``result`` is a mapping whose clean key is literal ``True`` and which carries
    no failure indicator: no truthy ``failed`` or ``skipped`` and no non-zero ``rc``. A genuine
    names-only refusal from the module is passed on as its message. Anything else, an empty,
    skipped or malformed result included, fails closed with a fixed message that never repeats
    the module's own output.
    """
    if isinstance(result, Mapping):
        message = result.get("msg")
        if result.get("failed") is True and isinstance(message, str) and message.startswith(K8S_AUTH_REFUSAL_PREFIX):
            return {"failed": True, "changed": False, "msg": message}
        if (
            result.get(K8S_AUTH_ENV_CLEAN_KEY) is True
            and not result.get("failed")
            and not result.get("skipped")
            and result.get("rc", 0) == 0
        ):
            return None
    return {"failed": True, "changed": False, "msg": CHECK_INCOMPLETE_MESSAGE}


UNRESOLVED_ENVIRONMENT_MESSAGE = (
    "Refusing before any Kubernetes request: the task's environment keyword could not be resolved, "
    "so it cannot be checked for K8S_AUTH_* variables. Fix the environment keyword of this play, "
    "block, role or task; the error is not shown because it can quote a value."
)


class _UnresolvedEnvironment(Exception):
    pass


def _keyword_environment_names(task_environment, templar):
    """The names the ``environment`` keyword would add, resolved as Ansible core resolves them."""
    if task_environment is None:
        return set()
    entries = task_environment if isinstance(task_environment, list) else [task_environment]
    final: dict[Any, Any] = {}
    for entry in entries:
        if entry is None or len(entry) == 0:
            continue
        resolved = templar.template(entry)
        if not isinstance(resolved, Mapping):
            raise _UnresolvedEnvironment()
        final.update(resolved)
    if final:
        final = templar.template(final)
        if not isinstance(final, Mapping):
            raise _UnresolvedEnvironment()
    return {str(name) for name in final}


def k8s_auth_env_names_for_task(task_environment, templar, environ=None):
    """The sorted ``K8S_AUTH_*`` names of the controller environment and the task keyword.

    Raises ``_UnresolvedEnvironment`` (never with a value in it) when the keyword cannot be
    resolved.
    """
    names = set(k8s_auth_env_names(environ))
    try:
        keyword = _keyword_environment_names(task_environment, templar)
    except Exception:  # any templating or type error: never report or chain its text
        raise _UnresolvedEnvironment() from None
    names.update(name for name in keyword if name.startswith(K8S_AUTH_ENV_PREFIX))
    return sorted(names)


def k8s_auth_env_task_refusal(action, environ=None):
    """The failed result an action plugin returns before any dispatch, or ``None`` when clean."""
    try:
        names = k8s_auth_env_names_for_task(action._task.environment, action._templar, environ)
    except _UnresolvedEnvironment:
        return {"failed": True, "changed": False, "msg": UNRESOLVED_ENVIRONMENT_MESSAGE}
    if not names:
        return None
    return {"failed": True, "changed": False, "msg": k8s_auth_env_message(names)}
