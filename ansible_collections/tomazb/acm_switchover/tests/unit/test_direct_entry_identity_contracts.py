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
    # Round 9: the comparison does not ask to run preflight again. The phase is a literal, so no
    # extra var can name another; each role's own checkpoint enter applies the journal policy.
    assert (args["phase"], args["status"]) == ("activation", "enter")
    # Round 2 (C1/H2/H3): reset directives are neutralised in every mode, previews included.
    assert (
        args["checkpoint"] == "{{ acm_switchover_execution.checkpoint | combine({'reset': false, 'reset_from': ''}) }}"
    )
    assert "vars" not in task
    assert task["check_mode"] is True
    assert "register" not in task
    # #517: a policy refusal is re-raised as one, behind admission, before it could be relabelled.
    # C3: any other refusal marks itself for the playbook rescue, then fails.
    reraise, mark, refuse = proof["rescue"]
    assert set(reraise[CHECKPOINT]) == {"propagate_refusal"}
    assert reraise["when"] == [
        "lookup('tomazb.acm_switchover.admit_internal_inputs')",
        "ansible_failed_result.acm_switchover_policy_refusal is defined",
    ]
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
    # Nothing before it reads a hub or the checkpoint: the K8S_AUTH_* refusal (#669, environment
    # names only), the settings check (#630), then assertions.
    assert set(tasks[0]) == {"name", "tomazb.acm_switchover.acm_k8s_auth_env_check", "ignore_errors"}
    assert tasks[1][INCLUDE].endswith("common/tasks/require_complete_settings.yml")
    for earlier in tasks[2:barrier]:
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
        ADMIT,
        "not (acm_switchover_backup_lifecycle_inputs.finalization_completed | default(false) | bool)",
        "(acm_switchover_execution.mode | default('dry_run')) == 'execute'",
    ]
    # The one owner: no role carries its own copy of the comparison.
    for role in ("activation", "primary_prep", "post_activation", "finalization"):
        assert not [task for task in _tasks(role) if (task.get(CHECKPOINT) or {}).get("identity_barrier")], role


PLAYBOOKS = Path(__file__).resolve().parents[2] / "playbooks"
ADMIT = "lookup('tomazb.acm_switchover.admit_internal_inputs')"
MARKER_GATE = "not (_acm_role_entry_identity_refused | default(false) | bool)"


GUARD = "Prove the hub identity again before any failure-rescue write"


def _walk(tasks):
    for task in tasks:
        yield task
        for key in ("block", "rescue", "always"):
            yield from _walk(task.get(key) or [])


def _rescue(playbook: str) -> tuple[list[dict], dict]:
    (play,) = yaml.safe_load((PLAYBOOKS / playbook).read_text(encoding="utf-8"))
    (outer,) = [task for task in play["tasks"] if "block" in task]
    (phases,) = [task for task in outer["block"] if task.get("rescue")]
    return phases["rescue"], play


def _writes(task: dict) -> bool:
    role = (task.get("ansible.builtin.include_role") or {}).get("name", "")
    checkpoint = task.get(CHECKPOINT)
    # The read-only reads are not writers: read_facts, and the guard's own check-mode proof.
    return role == "tomazb.acm_switchover.argocd_manage" or (
        checkpoint is not None
        and not (checkpoint or {}).get("read_facts")
        and set(checkpoint) != {"propagate_refusal"}  # #517: fails the task, reads and writes nothing
        and not ((checkpoint or {}).get("identity_barrier") and task.get("check_mode") is True)
    )


def _writer_hubs(task: dict) -> list[str]:
    """The hubs one rescue writer names: its _argocd_discover_hub or its _argocd_rescue_hubs."""
    variables = task.get("vars") or {}
    if "_argocd_rescue_hubs" in variables:
        return list(variables["_argocd_rescue_hubs"])
    if "_argocd_discover_hub" in variables:
        return [variables["_argocd_discover_hub"]]
    return []


def _role_entry_proof() -> dict:
    tasks = yaml.safe_load((ROLES / "common/tasks/prove_checkpoint_hub_identity.yml").read_text(encoding="utf-8"))
    (enabled_assert,) = [task for task in tasks if "ansible.builtin.assert" in task]
    (block,) = [task for task in tasks if "block" in task]
    (prove,) = block["block"]
    return {"assert": enabled_assert, "block": block, "prove": prove}


@pytest.mark.parametrize(
    ("playbook", "hubs", "operation"),
    [("switchover.yml", ["primary", "secondary"], "switchover"), ("restore_only.yml", ["secondary"], "restore")],
    ids=["switchover.yml", "restore_only.yml"],
)
def test_the_play_rescue_proves_the_hub_identity_before_any_recovery_write(playbook, hubs, operation):
    """C3 rounds 3 and 4: the rescue's own identity proof comes before every Argo CD resume,
    checkpoint rewind and journal rescue. It has no tags, like the writers, and it refuses by
    failing the rescue: no play variable decides whether a writer may run. It names the hubs
    the writers target as a literal list, never a variable an extra var could shrink."""
    rescue, play = _rescue(playbook)
    names = [task["name"] for task in rescue]
    guard_at = names.index(GUARD)
    guard = rescue[guard_at]
    assert set(guard) == {"name", "block", "rescue"}
    enabled_assert, prove = guard["block"]
    entry = _role_entry_proof()
    # The same boolean refusal and the same comparison as the role entries.
    assert enabled_assert["ansible.builtin.assert"] == entry["assert"]["ansible.builtin.assert"]
    assert set(prove) == {"name", CHECKPOINT, "check_mode", "when"}
    assert prove["check_mode"] is True
    assert prove["when"] == entry["block"]["when"]
    arguments = dict(prove[CHECKPOINT])
    assert arguments.pop("proof_hubs") == hubs
    assert arguments == entry["prove"][CHECKPOINT]
    # Every hub a writer names is in the literal list, and nothing else is.
    writers = [index for index, task in enumerate(_walk(rescue)) if _writes(task)]
    assert writers
    flat = list(_walk(rescue))
    assert sorted({hub for index in writers for hub in _writer_hubs(flat[index])}) == hubs
    # #517: a policy refusal of the proof is re-raised as one before anything can reword it.
    reraise, refuse = guard["rescue"]
    assert set(reraise[CHECKPOINT]) == {"propagate_refusal"}
    assert reraise["when"] == [ADMIT, "ansible_failed_result.acm_switchover_policy_refusal is defined"]
    assert set(refuse) == {"name", "ansible.builtin.fail"}
    # Round 9: both reports that nothing was resumed carry the one guidance text.
    guidance = rescue[1]["ansible.builtin.set_fact"]["_acm_rescue_keep_pause_guidance"]
    (report,) = [task for task in flat if "refused role entry leaves in place" in task["name"]]
    placeholder = "{{ _acm_rescue_keep_pause_guidance }}"
    outcome = report["ansible.builtin.set_fact"]["_argocd_rescue_outcome"]
    assert placeholder in refuse["ansible.builtin.fail"]["msg"] and placeholder in outcome
    assert report["when"] == [
        ADMIT,
        "_acm_role_entry_identity_refused | default(false) | bool",
        "acm_switchover_features.argocd.manage | default(false) | bool",
    ]
    message = " ".join(refuse["ansible.builtin.fail"]["msg"].replace(placeholder, guidance).split())
    # A retry needs the pause, so the standalone resume is named once, for abandoning only.
    retry, abandon = message.split(f"Only to abandon the {operation}, ")
    assert f"To retry the {operation}, do not resume them" in retry
    assert "restore the pause where it is not" in retry
    assert "argocd_resume.yml" not in retry
    assert abandon.startswith("resume them with playbooks/argocd_resume.yml after review.")
    # Only the re-raise of a policy refusal (#517) and the failure record come first; they read
    # and write nothing.
    first, *before = rescue[:guard_at]
    assert set(first) == {"name", CHECKPOINT, "when"}
    assert set(first[CHECKPOINT]) == {"propagate_refusal"}
    assert [set(task) - {"name"} for task in before] == [{"ansible.builtin.set_fact"}]
    assert min(writers) > flat.index(guard)
    # No rescue task carries tags, so every tag selection runs the guard with the writers.
    for task in flat:
        assert "tags" not in task, task["name"]
    # The marker may still skip a writer; it never allows one. A best-effort writer has its
    # conditions on the block around it (#517).
    for index in writers:
        (owner,) = [task for task in rescue if any(inner is flat[index] for inner in _walk([task]))]
        assert MARKER_GATE in owner["when"], flat[index]["name"]
    (reject,) = [task for task in play["pre_tasks"] if "role-entry identity refusal marker" in task.get("name", "")]
    assert reject["ansible.builtin.assert"]["that"] == ["_acm_role_entry_identity_refused is not defined"]
