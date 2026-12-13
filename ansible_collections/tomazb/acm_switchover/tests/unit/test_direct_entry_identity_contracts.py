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


ENABLED = "(((acm_switchover_execution | default({}, true)).checkpoint | default({}, true)).enabled | default(false))"


def test_the_shared_proof_is_a_read_only_identity_comparison_with_resets_neutralised_in_every_mode():
    type_guard, proof = yaml.safe_load(SHARED.read_text(encoding="utf-8"))
    # H1: checkpoint.enabled must be a real boolean, so this file and the checkpoint action cannot
    # disagree about it; the guard runs whether or not the checkpoint is enabled.
    assert type_guard["ansible.builtin.assert"]["that"] == [f"{ENABLED} is boolean"]
    assert "when" not in type_guard
    assert proof["when"] == f"{ENABLED} is sameas true"
    (task,) = proof["block"]
    args = task[CHECKPOINT]
    assert args["identity_barrier"] is True
    assert (args["phase"], args["status"]) == ("preflight", "enter")
    # Round 2 (C1/H2/H3): reset directives are neutralised in every mode, previews included.
    assert (
        args["checkpoint"] == "{{ acm_switchover_execution.checkpoint | combine({'reset': false, 'reset_from': ''}) }}"
    )
    assert "vars" not in task
    assert task["check_mode"] is True
    assert "register" not in task
    # C3: a refusal marks itself for the playbook rescue, then fails.
    mark, refuse = proof["rescue"]
    assert mark["ansible.builtin.set_fact"] == {"_acm_role_entry_identity_refused": True}
    assert "ansible.builtin.fail" in refuse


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
    if role == "primary_prep":
        # C2: restore-only is refused ahead of the proof, on both operation sources.
        (refusal,) = [t for t in tasks[:barrier] if "restore-only" in t["name"]]
        that = refusal["ansible.builtin.assert"]["that"]
        assert any("acm_switchover_operation" in c and "restore_only" in c for c in that)
        assert any("_acm_effective_operation" in c and "restore_only" in c for c in that)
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
    ]
    # The one owner: no role carries its own copy of the comparison.
    for role in ("activation", "primary_prep", "post_activation", "finalization"):
        assert not [task for task in _tasks(role) if (task.get(CHECKPOINT) or {}).get("identity_barrier")], role


PLAYBOOKS = Path(__file__).resolve().parents[2] / "playbooks"
MARKER_GATE = "not (_acm_role_entry_identity_refused | default(false) | bool)"


def _rescue_tasks(playbook: str) -> tuple[list[dict], dict]:
    (play,) = yaml.safe_load((PLAYBOOKS / playbook).read_text(encoding="utf-8"))

    def walk(tasks):
        for task in tasks:
            yield task
            for key in ("block", "rescue", "always"):
                yield from walk(task.get(key) or [])

    (outer,) = [task for task in play["tasks"] if "block" in task]
    (phases,) = [task for task in outer["block"] if task.get("rescue")]
    return list(walk(phases["rescue"])), play


@pytest.mark.parametrize("playbook", ["switchover.yml", "restore_only.yml"])
def test_the_play_rescue_only_reports_a_role_entry_identity_refusal(playbook):
    """C3: every rescue task that writes to a hub or the checkpoint is gated on the marker."""
    rescue, play = _rescue_tasks(playbook)
    writers = [
        task
        for task in rescue
        if "ansible.builtin.include_role" in task
        or (CHECKPOINT in task and not (task[CHECKPOINT] or {}).get("read_facts"))
    ]
    assert writers
    for task in writers:
        assert MARKER_GATE in task["when"], task["name"]
    (reject,) = [task for task in play["pre_tasks"] if "role-entry identity refusal marker" in task.get("name", "")]
    assert reject["ansible.builtin.assert"]["that"] == ["_acm_role_entry_identity_refused is not defined"]
