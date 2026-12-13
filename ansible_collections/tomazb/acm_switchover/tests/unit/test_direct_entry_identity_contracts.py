"""#681: one owner for the read-only identity proof at the direct phase role entries."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

ROLES = Path(__file__).resolve().parents[2] / "roles"
SHARED = ROLES / "common" / "tasks" / "prove_checkpoint_hub_identity.yml"
INCLUDE = "ansible.builtin.include_tasks"
CHECKPOINT = "tomazb.acm_switchover.checkpoint_phase"


def _tasks(role: str) -> list[dict]:
    return yaml.safe_load((ROLES / role / "tasks" / "main.yml").read_text(encoding="utf-8"))


def _barrier_index(tasks: list[dict]) -> int:
    (index,) = [i for i, task in enumerate(tasks) if str(task.get(INCLUDE, "")).endswith(SHARED.name)]
    return index


def test_the_shared_proof_is_a_read_only_identity_comparison_with_executing_resets_neutralised():
    (task,) = yaml.safe_load(SHARED.read_text(encoding="utf-8"))
    args = task[CHECKPOINT]
    assert args["identity_barrier"] is True
    assert (args["phase"], args["status"]) == ("preflight", "enter")
    # Executing: reset directives are neutralised. Preview (dry_run, validate, native check
    # mode): passed through. The preview test is inline (no extra-var-addressable name), reads
    # the magic ansible_check_mode, and counts a missing mode as executing.
    checkpoint = " ".join(args["checkpoint"].split())
    assert checkpoint == (
        "{{ acm_switchover_execution.checkpoint if ((acm_switchover_execution.mode | default('execute'))"
        " in ['dry_run', 'validate'] or ansible_check_mode) else (acm_switchover_execution.checkpoint"
        " | combine({'reset': false, 'reset_from': ''})) }}"
    )
    assert "vars" not in task
    assert task["check_mode"] is True
    assert "register" not in task
    assert task["when"] == "acm_switchover_execution.checkpoint.enabled | default(false) | bool"


@pytest.mark.parametrize("role", ["activation", "primary_prep", "post_activation"])
def test_a_direct_entry_proves_identity_first_in_every_mode(role):
    tasks = _tasks(role)
    names = [task.get("name") for task in tasks]
    barrier = _barrier_index(tasks)
    # Every mode: the include carries no mode condition of its own.
    assert "when" not in tasks[barrier]
    assert barrier < names.index("Enter checkpointed phase")
    # Nothing before it reads a hub or the checkpoint.
    for earlier in tasks[:barrier]:
        assert set(earlier) <= {"name", "ansible.builtin.assert"}, earlier
    if role != "primary_prep":
        assert barrier < names.index("Re-pause Argo CD recorded by a failure rescue")


def test_finalization_uses_the_same_proof_before_its_entry():
    tasks = _tasks("finalization")
    names = [task.get("name") for task in tasks]
    barrier = _barrier_index(tasks)
    assert names.index("Guard the finalization role entry") < barrier < names.index("Enter checkpointed phase")
    assert barrier < names.index("Re-pause Argo CD recorded by a failure rescue")
    assert tasks[barrier]["when"] == [
        "not (acm_switchover_backup_lifecycle_inputs.finalization_completed | default(false) | bool)",
        "(acm_switchover_execution.mode | default('dry_run')) == 'execute'",
        "acm_switchover_execution.checkpoint.enabled | default(false) | bool",
    ]
    # The one owner: no role carries its own copy of the comparison.
    for role in ("activation", "primary_prep", "post_activation", "finalization"):
        assert not [task for task in _tasks(role) if (task.get(CHECKPOINT) or {}).get("identity_barrier")], role
