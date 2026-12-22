# SPDX-License-Identifier: MIT
"""#669: where the K8S_AUTH_* entry check sits, and that no tag selection parts it from the work.

The check has the settings check's tag profile (#630): untagged, unconditioned, with no
registered result, so no ``--tags`` or ``--skip-tags`` selection runs a Kubernetes call of an
entry without it. Each role entry runs it directly after the settings check; the playbooks
that reach a Kubernetes call before any role entry run it themselves, directly after theirs.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

COLLECTION_ROOT = Path(__file__).resolve().parents[2]
CHECK_MODULE = "tomazb.acm_switchover.acm_k8s_auth_env_check"
SETTINGS_CHECK = "require_complete_settings"
ROLE_ENTRIES = tuple(path.parts[-3] for path in sorted(COLLECTION_ROOT.glob("roles/*/tasks/main.yml")))
PLAYBOOKS = tuple(path.stem for path in sorted((COLLECTION_ROOT / "playbooks").glob("*.yml")))
# The documented finalization adapters a caller may enter with tasks_from (coexistence.md).
ADAPTER_ENTRIES = ("finalization/tasks/handle_old_hub.yml", "finalization/tasks/disable_old_hub_observability.yml")
# discovery classifies facts the caller supplies and writes an optional summary: no Kubernetes call.
ROLES_WITHOUT_KUBERNETES_CALLS = {"discovery"}
SELF_CHECKING_PLAYBOOKS = {"switchover", "restore_only", "decommission", "argocd_resume"}
CLIENT_MODULES = (
    "acm_backup_continuity",
    "acm_k8s_read_outcome",
    "acm_klusterlet_probe",
    "acm_klusterlet_remediate",
    "acm_managed_cluster_detachment",
    "acm_pod_owner_classify",
    "acm_restore_guarded_mutation",
    "acm_uid_guarded_delete",
)


def _load(relative: str):
    return yaml.safe_load((COLLECTION_ROOT / relative).read_text(encoding="utf-8"))


def _is_check(task: dict) -> bool:
    return CHECK_MODULE in task


def _is_settings_check(task: dict) -> bool:
    include_role = task.get("ansible.builtin.include_role") or {}
    include_tasks = str(task.get("ansible.builtin.include_tasks") or "")
    return include_role.get("tasks_from") == SETTINGS_CHECK or include_tasks.endswith(f"/{SETTINGS_CHECK}.yml")


def _assert_unconditional(task: dict, where: str) -> None:
    """No tag, condition or result that a selection or a supplied variable could part from the work."""
    forbidden = {"tags", "when", "register", "failed_when", "ignore_errors", "check_mode", "delegate_to"}
    assert not forbidden & set(task), f"{where}: the K8S_AUTH_* check carries {sorted(forbidden & set(task))}"
    assert task[CHECK_MODULE] in ({}, None), f"{where}: the K8S_AUTH_* check takes no arguments"


def _every_task(tasks: list[dict]):
    for task in tasks or []:
        yield task
        for section in ("block", "rescue", "always"):
            yield from _every_task(task.get(section) or [])


def _reaches_kubernetes(task: dict) -> bool:
    dumped = yaml.safe_dump(task)
    return "kubernetes.core." in dumped or any(f"tomazb.acm_switchover.{name}" in dumped for name in CLIENT_MODULES)


@pytest.mark.parametrize("role", sorted(set(ROLE_ENTRIES) - ROLES_WITHOUT_KUBERNETES_CALLS))
def test_each_role_entry_refuses_k8s_auth_directly_after_the_settings_check(role):
    # preflight's entry work sits in its identity barrier, which main includes first.
    entry = "identity_barrier" if role == "preflight" else "main"
    tasks = _load(f"roles/{role}/tasks/{entry}.yml")

    assert _is_settings_check(tasks[0]), f"roles/{role}/tasks/{entry}.yml no longer starts with the settings check"
    assert _is_check(tasks[1]), f"roles/{role}/tasks/{entry}.yml must refuse K8S_AUTH_* right after the settings check"
    _assert_unconditional(tasks[1], f"roles/{role}/tasks/{entry}.yml")


@pytest.mark.parametrize("entry", ADAPTER_ENTRIES)
def test_each_documented_adapter_entry_refuses_k8s_auth_first(entry):
    first = _load(f"roles/{entry}")[0]

    assert _is_check(first), f"roles/{entry} must refuse K8S_AUTH_* as its first task"
    _assert_unconditional(first, f"roles/{entry}")


@pytest.mark.parametrize("role", sorted(ROLES_WITHOUT_KUBERNETES_CALLS))
def test_a_role_left_without_the_check_makes_no_kubernetes_call(role):
    for path in sorted(COLLECTION_ROOT.glob(f"roles/{role}/tasks/**/*.y*ml")):
        for task in _every_task(yaml.safe_load(path.read_text(encoding="utf-8"))):
            assert not _reaches_kubernetes(task), f"{path.name} now reaches Kubernetes: add the K8S_AUTH_* check"
            assert "include_role" not in yaml.safe_dump(task), f"{path.name} enters another role: review #669 coverage"


@pytest.mark.parametrize("playbook", PLAYBOOKS)
def test_each_playbook_refuses_k8s_auth_before_its_first_kubernetes_call(playbook):
    play = _load(f"playbooks/{playbook}.yml")[0]
    pre_tasks = play.get("pre_tasks", [])

    if playbook not in SELF_CHECKING_PLAYBOOKS:
        # It enters a role first, and that role's entry refuses: nothing before it reaches Kubernetes.
        assert not any(_is_check(task) for task in pre_tasks)
        assert not any(_reaches_kubernetes(task) for task in _every_task(pre_tasks))
        entered = [entry["role"] for entry in play.get("roles", [])] or [
            play["tasks"][0]["ansible.builtin.include_role"]["name"]
        ]
        assert entered[0].removeprefix("tomazb.acm_switchover.") in ROLE_ENTRIES
        return

    settings = next(index for index, task in enumerate(pre_tasks) if _is_settings_check(task))
    assert _is_check(
        pre_tasks[settings + 1]
    ), f"playbooks/{playbook}.yml must refuse K8S_AUTH_* after the settings check"
    _assert_unconditional(pre_tasks[settings + 1], f"playbooks/{playbook}.yml")
    assert not any(_reaches_kubernetes(task) for task in _every_task(pre_tasks[: settings + 1]))


def test_the_playbooks_that_reach_kubernetes_before_a_role_entry_refuse_themselves():
    checking = {
        playbook
        for playbook in PLAYBOOKS
        if any(_is_check(task) for task in _load(f"playbooks/{playbook}.yml")[0].get("pre_tasks", []))
    }
    assert checking == SELF_CHECKING_PLAYBOOKS


def _tags(node: dict) -> list:
    tags = node.get("tags") or []
    return [tags] if isinstance(tags, str) else list(tags)


def _tagged_kubernetes_work(tasks: list[dict], inherited: list):
    """Tasks that reach Kubernetes or enter a role, with the tags they carry or inherit."""
    for task in tasks or []:
        effective = inherited + _tags(task)
        reaches = _reaches_kubernetes(task) or "tomazb.acm_switchover.checkpoint_phase" in task
        enters = any(key in task for key in ("ansible.builtin.include_role", "ansible.builtin.import_role"))
        if effective and (reaches or enters) and not any(task.get(s) for s in ("block", "rescue", "always")):
            yield task.get("name"), effective
        for section in ("block", "rescue", "always"):
            yield from _tagged_kubernetes_work(task.get(section) or [], effective)


@pytest.mark.parametrize("playbook", PLAYBOOKS)
def test_no_playbook_task_that_reaches_kubernetes_carries_or_inherits_a_tag(playbook):
    # The check is untagged, so a tag on Kubernetes work written in a playbook would let --tags
    # select that work without it. Role tasks are pinned untagged by the #630 contract; tags a play
    # puts on a role apply to the role's entry check as well.
    plays = _load(f"playbooks/{playbook}.yml")
    assert len(plays) == 1, f"playbooks/{playbook}.yml has more than one play: review #669 coverage"
    play = plays[0]
    tagged = [
        found
        for section in ("pre_tasks", "tasks", "post_tasks", "handlers")
        for found in _tagged_kubernetes_work(play.get(section) or [], _tags(play))
    ]
    assert tagged == [], f"playbooks/{playbook}.yml tags Kubernetes work: {tagged}"
