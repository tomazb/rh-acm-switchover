# SPDX-License-Identifier: MIT
"""#517: admission is the first evaluated part of every protected decision.

A reserved name supplied as an extra var outranks what the roles write. The lookup
``admit_internal_inputs`` refuses it, but only where it runs before the value is read:
first in a condition or an assertion, and inside a loop source, because an empty loop
evaluates no condition. Each file is checked on its own, because ``tasks_from``, tags and
``--start-at-task`` can enter it past the role's first tasks.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

from ansible_collections.tomazb.acm_switchover.plugins.plugin_utils.protected_inputs import is_reserved_name

COLLECTION = Path(__file__).resolve().parents[2]
ADMISSION_CALL = "lookup('tomazb.acm_switchover.admit_internal_inputs')"

#: Files in which every decision is protected.
PROTECTED_TASK_FILES = (
    "playbooks/decommission.yml",
    "roles/decommission/tasks/delete_managed_clusters.yml",
    "roles/decommission/tasks/delete_multiclusterhub.yml",
    "roles/decommission/tasks/delete_observability.yml",
    "roles/decommission/tasks/destination_observability_gate.yml",
    "roles/decommission/tasks/main.yml",
    "roles/decommission/tasks/teardown_one_managed_cluster.yml",
    "roles/common/tasks/observability_skip_legacy_note.yml",
    "roles/common/tasks/observability_skip_refusal.yml",
    "roles/preflight/tasks/validate_inputs.yml",
    "roles/primary_prep/tasks/discover_resources.yml",
    "roles/primary_prep/tasks/main.yml",
    "roles/primary_prep/tasks/pause_backups.yml",
)

#: Files #517 protects only in part, by task or block name. A listed block's own condition must
#: admit first; the tasks inside it are checked only where they are listed too.
PROTECTED_TASK_SCOPES = {
    "roles/preflight/tasks/identity_barrier.yml": frozenset(
        {
            "Persist report and summary facts for invalid controller-side input",
            "Stop on invalid controller-side input",
            "Enter checkpointed phase",
            "Require the checkpoint that stores the migration journal before any phase work",
        }
    ),
    "roles/preflight/tasks/post_identity.yml": frozenset(
        {
            "Record whether full preflight validation should run",
            "Run preflight phase",
            "Persist report and summary facts",
            "Stop on critical preflight failures",
            "Mark checkpoint phase completion",
        }
    ),
}

#: Actions that run admission themselves before they use any argument.
ADMITTING_ACTIONS = frozenset(
    {
        "tomazb.acm_switchover.checkpoint_phase",
        "tomazb.acm_switchover.acm_uid_guarded_delete",
        "tomazb.acm_switchover.acm_decommission_confirm",
    }
)
#: Conditional tasks in a protected file that read no reserved name and need no admission.
UNPROTECTED_CONDITIONS = {
    ("playbooks/decommission.yml", "Declare the standalone decommission entry point"),
    (
        "roles/primary_prep/tasks/discover_resources.yml",
        "Read primary hub Thanos compactor StatefulSet when not pre-seeded by tests",
    ),
}
_TASK_KEYS = frozenset(
    {"name", "when", "loop", "loop_control", "register", "vars", "tags", "check_mode", "changed_when", "failed_when"}
    | {"ignore_errors", "no_log", "delegate_to", "run_once", "until", "retries", "delay", "environment", "become"}
)
_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def _texts(node):
    """The string leaves of ``node``; mapping keys (the names a task writes) are left out."""
    if isinstance(node, str):
        yield node
    elif isinstance(node, dict):
        for value in node.values():
            yield from _texts(value)
    elif isinstance(node, list):
        for value in node:
            yield from _texts(value)


def _reads_reserved(node) -> bool:
    return any(is_reserved_name(name) for text in _texts(node) for name in _NAME.findall(text))


def _conditions(value) -> list:
    if value is None:
        return []
    return list(value) if isinstance(value, list) else [value]


def _admits_first(chain) -> bool:
    return bool(chain) and str(chain[0]).replace("{{", "", 1).strip().startswith(ADMISSION_CALL)


def _arguments_read_first(args) -> bool:
    """True when an argument reads a reserved name without admitting first in its own expression."""
    return any(_reads_reserved(text) and not _admits_first([text]) for text in _texts(args))


def _protected_tasks(relative) -> list:
    """The tasks of a role task file, or of every play section of a playbook."""
    document = yaml.safe_load((COLLECTION / relative).read_text(encoding="utf-8")) or []
    if not relative.startswith("playbooks/"):
        return document
    return [
        task
        for play in document
        for section in ("pre_tasks", "tasks", "post_tasks")
        for task in play.get(section) or []
    ]


def _unadmitted_decisions(relative, tasks, inherited=(), scope=None):
    """Every protected decision of ``tasks`` whose first evaluated part is not admission.

    Ancestor block conditions are evaluated before a task's own, so they count. ``scope`` limits
    the check to the tasks and blocks it names.
    """
    for task in tasks or []:
        own = _conditions(task.get("when"))
        chain = [*inherited, *own]
        name = task.get("name", "<unnamed>")
        if "block" in task:
            if scope is not None and name in scope and own and not _admits_first(own):
                yield name, "block"
            for section in ("block", "rescue", "always"):
                yield from _unadmitted_decisions(relative, task.get(section), chain, scope)
            continue
        if (relative, name) in UNPROTECTED_CONDITIONS or (scope is not None and name not in scope):
            continue
        module = next((key for key in task if key not in _TASK_KEYS), None)
        assertion = (task.get("ansible.builtin.assert") or {}).get("that")
        # Without a ``when``, an assertion's first ``that`` is its first evaluated part.
        asserts_first = not own and assertion is not None and _admits_first(_conditions(assertion))
        loop_reads = "loop" in task and _reads_reserved(task["loop"])
        if loop_reads and not _admits_first([task["loop"]]):
            yield name, "loop source"
        args = {key: value for key, value in task.items() if key in (module, "vars")}
        reads = _reads_reserved(own) or loop_reads or (module not in ADMITTING_ACTIONS and _arguments_read_first(args))
        admitted = _admits_first(chain) or asserts_first
        # A protected task's own condition admits too, not only an enclosing block's: the inner
        # operation stays guarded however its block is reached or restructured.
        if ((own or "loop" in task or reads) and not admitted) or (own and reads and not _admits_first(own)):
            yield name, "decision"


@pytest.mark.parametrize("relative", PROTECTED_TASK_FILES)
def test_admission_is_evaluated_first_in_every_protected_decision(relative):
    """Conditions, assertions, loop sources, and arguments that read a reserved name.

    Arguments of an action that admits by itself need nothing more.
    """
    assert list(_unadmitted_decisions(relative, _protected_tasks(relative))) == []


def _names(tasks):
    for task in tasks or []:
        yield task.get("name")
        for section in ("block", "rescue", "always"):
            yield from _names(task.get(section))


@pytest.mark.parametrize("relative", sorted(PROTECTED_TASK_SCOPES))
def test_admission_is_evaluated_first_in_the_protected_part_of_a_file(relative):
    tasks, scope = _protected_tasks(relative), PROTECTED_TASK_SCOPES[relative]
    assert scope <= set(_names(tasks)), "a protected task was renamed or removed"
    assert list(_unadmitted_decisions(relative, tasks, scope=scope)) == []


def test_the_exempted_conditions_exist_and_read_no_reserved_name():
    for relative, name in UNPROTECTED_CONDITIONS:
        (task,) = [task for task in _protected_tasks(relative) if task.get("name") == name]
        assert not _reads_reserved(task), name


def test_the_admission_order_check_finds_a_missing_admission():
    """The check above is falsifiable: each kind of unadmitted decision is reported."""
    debug = "ansible.builtin.debug"
    tasks = [
        {"name": "plain", debug: {"msg": "{{ _acm_x }}"}},
        {"name": "argument", debug: {"msg": "{{ " + ADMISSION_CALL + " and _acm_x }}"}},
        {"name": "one of two arguments", debug: {"msg": "{{ " + ADMISSION_CALL + " and _acm_x }}", "var": "_acm_y"}},
        {"name": "conditional", debug: {"msg": "x"}, "when": "acm_switchover_execution"},
        {"name": "looped", debug: {"msg": "x"}, "loop": "{{ _acm_x }}", "when": [ADMISSION_CALL]},
        {"name": "asserted", "ansible.builtin.assert": {"that": ["_acm_x", ADMISSION_CALL]}},
        {"name": "assert-admitted", "ansible.builtin.assert": {"that": [ADMISSION_CALL, "_acm_x"]}},
        {"name": "admitted", debug: {"msg": "{{ _acm_x }}"}, "when": [ADMISSION_CALL, "_acm_x"]},
        {"name": "late", debug: {"msg": "x"}, "when": ["_acm_x", ADMISSION_CALL]},
        {"name": "action", "tomazb.acm_switchover.checkpoint_phase": {"attempt": "{{ _acm_x }}"}},
        {
            "name": "block",
            "when": [ADMISSION_CALL],
            "block": [
                {"name": "inherited", debug: {"msg": "{{ _acm_x }}"}},
                {"name": "inner", debug: {"msg": "x"}, "when": "_acm_y is defined"},
                {"name": "unprotected", debug: {"msg": "x"}, "when": "acm_switchover_execution"},
            ],
            "rescue": [{"name": "rescued", debug: {"msg": "x"}, "when": "ansible_failed_result.x is defined"}],
        },
    ]
    assert list(_unadmitted_decisions("synthetic.yml", tasks)) == [
        ("plain", "decision"),
        ("one of two arguments", "decision"),
        ("conditional", "decision"),
        ("looped", "loop source"),
        ("asserted", "decision"),
        ("late", "decision"),
        ("inner", "decision"),
        ("rescued", "decision"),
    ]


def test_the_partial_check_reports_only_the_named_tasks_and_blocks():
    debug = "ansible.builtin.debug"
    tasks = [
        {
            "name": "listed block",
            "when": "_acm_x",
            "block": [{"name": "inner", debug: {"msg": "x"}, "when": "_acm_y"}],
            "rescue": [{"name": "listed inner", debug: {"msg": "x"}, "when": "_acm_y"}],
        },
        {"name": "unlisted", debug: {"msg": "{{ _acm_x }}"}},
    ]
    found = list(_unadmitted_decisions("synthetic.yml", tasks, scope={"listed block", "listed inner"}))
    assert found == [("listed block", "block"), ("listed inner", "decision")]
