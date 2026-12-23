# SPDX-License-Identifier: MIT
"""#669: where the K8S_AUTH_* entry check sits, and that no tag selection parts it from the work.

The check has the settings check's tag profile (#630): untagged, unconditioned, with no
registered result, so no ``--tags`` or ``--skip-tags`` selection runs a Kubernetes call of an
entry without it. It carries a literal ``ignore_errors: false``, so a caller's inherited
``ignore_errors: true`` cannot carry the role past it. It is the first task of each role entry,
ahead of the settings check, and the first pre_task of the playbooks that reach a Kubernetes
call before any role entry: its action plugin decides on the controller, so no module command,
which ``-vvv`` prints with the task's environment keyword, is dispatched before it. The report
``always`` blocks of the switchover and restore-only playbooks, the decommission ``always`` block
and the preflight ``rescue`` start with it too, so a refused run writes no report.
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
    "acm_observability_workloads",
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
    """No tag, condition or result that a selection or a supplied variable could part from the work,
    and an explicit ``ignore_errors: false`` that an inherited ``ignore_errors: true`` cannot replace."""
    forbidden = {"tags", "when", "register", "failed_when", "check_mode", "delegate_to", "environment", "vars"}
    assert not forbidden & set(task), f"{where}: the K8S_AUTH_* check carries {sorted(forbidden & set(task))}"
    assert task.get("ignore_errors", None) is False, f"{where}: the K8S_AUTH_* check must set ignore_errors: false"
    assert set(task) == {"name", CHECK_MODULE, "ignore_errors"}, f"{where}: {sorted(task)}"
    assert task[CHECK_MODULE] in ({}, None), f"{where}: the K8S_AUTH_* check takes no arguments"


def _every_task(tasks: list[dict]):
    for task in tasks or []:
        yield task
        for section in ("block", "rescue", "always"):
            yield from _every_task(task.get(section) or [])


ACTION_ONLY = {
    "ansible.builtin.assert",
    "ansible.builtin.set_fact",
    "ansible.builtin.fail",
    "ansible.builtin.debug",
    "ansible.builtin.meta",
}
TASK_KEYWORDS = {"name", "tags", "when", "quiet", "vars", "no_log", "block", "rescue", "always"}


def _dispatches_nothing(task: dict) -> bool:
    """A task whose action runs on the controller only, so no module command is printed under -vvv."""
    return set(task) - TASK_KEYWORDS <= ACTION_ONLY


def _reaches_kubernetes(task: dict) -> bool:
    dumped = yaml.safe_dump(task)
    return "kubernetes.core." in dumped or any(f"tomazb.acm_switchover.{name}" in dumped for name in CLIENT_MODULES)


@pytest.mark.parametrize("role", sorted(set(ROLE_ENTRIES) - ROLES_WITHOUT_KUBERNETES_CALLS))
def test_each_role_entry_refuses_k8s_auth_first_then_checks_the_settings(role):
    # preflight's entry work sits in its identity barrier, which main includes first.
    entry = "identity_barrier" if role == "preflight" else "main"
    tasks = _load(f"roles/{role}/tasks/{entry}.yml")

    assert _is_check(tasks[0]), f"roles/{role}/tasks/{entry}.yml must refuse K8S_AUTH_* as its first task"
    _assert_unconditional(tasks[0], f"roles/{role}/tasks/{entry}.yml")
    assert _is_settings_check(tasks[1]), f"roles/{role}/tasks/{entry}.yml must check the settings right after it"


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
        # It enters a role first, and that role's entry refuses: nothing before it reaches
        # Kubernetes or dispatches a module whose command could carry the environment keyword.
        assert not any(_is_check(task) for task in pre_tasks)
        assert not any(_reaches_kubernetes(task) for task in _every_task(pre_tasks))
        assert all(_dispatches_nothing(task) for task in _every_task(pre_tasks)), f"playbooks/{playbook}.yml"
        entered = [entry["role"] for entry in play.get("roles", [])] or [
            play["tasks"][0]["ansible.builtin.include_role"]["name"]
        ]
        assert entered[0].removeprefix("tomazb.acm_switchover.") in ROLE_ENTRIES
        return

    assert _is_check(pre_tasks[0]), f"playbooks/{playbook}.yml must refuse K8S_AUTH_* as its first pre_task"
    _assert_unconditional(pre_tasks[0], f"playbooks/{playbook}.yml")
    assert any(_is_settings_check(task) for task in pre_tasks[1:])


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


def _guard_occurrences():
    for path in sorted(COLLECTION_ROOT.glob("roles/*/tasks/**/*.y*ml")) + sorted(
        (COLLECTION_ROOT / "playbooks").glob("*.yml")
    ):
        document = yaml.safe_load(path.read_text(encoding="utf-8")) or []
        tasks = document
        if path.parent.name == "playbooks":
            tasks = [
                task for play in document for section in ("pre_tasks", "tasks") for task in play.get(section) or []
            ]
        for task in _every_task(tasks):
            if _is_check(task):
                yield str(path.relative_to(COLLECTION_ROOT)), task


def test_every_k8s_auth_guard_is_untagged_unconditional_and_never_ignored():
    guards = list(_guard_occurrences())
    # 8 role entries, 2 adapters, 4 playbook pre_tasks and 4 report-writing rescue/always sections.
    assert len(guards) == 18, [where for where, _ in guards]
    for where, task in guards:
        _assert_unconditional(task, where)


# Tasks that write a report or summary on the controller: the report modules, and the preflight
# report task file they are reached through.
REPORT_WRITERS = ("acm_report_artifact", "acm_preflight_report", "write_report.yml")


def _report_writing_sections():
    """Every rescue or always section, in a role task file or a playbook, that writes a report."""
    for path in sorted(COLLECTION_ROOT.glob("roles/*/tasks/**/*.y*ml")) + sorted(
        (COLLECTION_ROOT / "playbooks").glob("*.yml")
    ):
        document = yaml.safe_load(path.read_text(encoding="utf-8")) or []
        tasks = document
        if path.parent.name == "playbooks":
            tasks = [
                task
                for play in document
                for section in ("pre_tasks", "tasks", "post_tasks")
                for task in play.get(section) or []
            ]
        for task in _every_task(tasks):
            for section in ("rescue", "always"):
                items = task.get(section) or []
                if any(writer in yaml.safe_dump(items) for writer in REPORT_WRITERS):
                    yield f"{path.relative_to(COLLECTION_ROOT)}: {task.get('name', '(unnamed)')} {section}", items


def test_every_report_writing_rescue_or_always_section_starts_with_the_guard():
    """A run refused for K8S_AUTH_*, also one started past the entry check, writes no report.

    A failed block runs its rescue and always sections; one that writes a report would replace
    earlier evidence after the refusal, so it refuses first.
    """
    sections = list(_report_writing_sections())
    where = sorted(name for name, _ in sections)
    assert where == [
        "playbooks/restore_only.yml: Run restore-only phases always",
        "playbooks/switchover.yml: Run switchover phases with reporting always",
        "roles/decommission/tasks/main.yml: Execute decommission substeps always",
        "roles/preflight/tasks/post_identity.yml: Run preflight phase rescue",
    ], where
    for name, items in sections:
        assert _is_check(items[0]), f"{name} must start with the K8S_AUTH_* guard"


# --- #742: the collection's own ignore_errors and ignore_unreachable never reach a role entry. ---


def _ignoring_nodes(node, path=()):
    """Every mapping in a document that sets an ignore keyword to anything but false, with its path."""
    if isinstance(node, dict):
        if any(node.get(keyword, False) is not False for keyword in ("ignore_errors", "ignore_unreachable")):
            yield path, node
        for key, value in node.items():
            yield from _ignoring_nodes(value, (*path, key))
    elif isinstance(node, list):
        for index, value in enumerate(node):
            yield from _ignoring_nodes(value, (*path, index))


def test_no_shipped_ignore_keyword_is_inherited_by_a_role():
    """The entry check refuses an inherited ``ignore_errors`` or ``ignore_unreachable`` (#742), so the
    collection sets one only where nothing inherits it: on ``include_role`` itself or on a task that includes nothing.
    """
    inheriting = {"block", "roles", "hosts", "role", "ansible.builtin.import_role", "ansible.builtin.import_tasks"}
    role_files = [
        path
        for section in ("tasks", "handlers", "meta")
        for path in COLLECTION_ROOT.glob(f"roles/*/{section}/**/*.y*ml")
    ]
    found = {}
    for path in sorted(role_files) + sorted((COLLECTION_ROOT / "playbooks").glob("*.yml")):
        for where, node in _ignoring_nodes(yaml.safe_load(path.read_text(encoding="utf-8"))):
            name = f"{path.relative_to(COLLECTION_ROOT)}: {node.get('name', where)}"
            assert "apply" not in where and not inheriting & set(
                node
            ), f"{name}: a role would inherit the ignore keyword"
            found[name] = "ansible.builtin.include_role" in node
    assert [name for name, includes_a_role in found.items() if includes_a_role] == [
        "playbooks/restore_only.yml: Attempt Argo CD resume on secondary hub after failure",
        "playbooks/switchover.yml: Attempt Argo CD resume on secondary hub after failure",
        "playbooks/switchover.yml: Attempt Argo CD resume on primary hub after failure",
    ]
