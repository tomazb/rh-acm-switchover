"""#714 static contract: every rbac_bootstrap cluster call names its hub explicitly.

The runtime suite (tests/integration/test_rbac_bootstrap_target_runtime.py) shows the
refusal; this file pins the structure that keeps it inseparable from the calls when the
role-entry check is not what stops a run: each call passes the checked kubeconfig and
context itself, no task of the role carries its own tags, and the entry check precedes
every include in main.yml.
"""

from __future__ import annotations

from pathlib import Path

import yaml

TASKS_DIR = Path(__file__).resolve().parents[2] / "roles" / "rbac_bootstrap" / "tasks"
KUBECONFIG = "{{ acm_switchover_hubs | tomazb.acm_switchover.acm_hub_connection('primary', 'kubeconfig') }}"
CONTEXT = "{{ acm_switchover_hubs | tomazb.acm_switchover.acm_hub_connection('primary', 'context') }}"
CLUSTER_MODULES = ("kubernetes.core.", "tomazb.acm_switchover.acm_k8s_")
# #669: reads environment variable names only and builds no client, so it is no cluster call.
K8S_AUTH_ENV_CHECK = "tomazb.acm_switchover.acm_k8s_auth_env_check"
INCLUDES = ("ansible.builtin.include_tasks", "ansible.builtin.import_tasks", "ansible.builtin.include_role")


def _tasks(tasks):
    for task in tasks or []:
        yield task
        for section in ("block", "rescue", "always"):
            yield from _tasks(task.get(section))


def _role_tasks():
    for path in sorted(TASKS_DIR.glob("*.yml")):
        for task in _tasks(yaml.safe_load(path.read_text(encoding="utf-8"))):
            yield path.name, task


def _cluster_calls():
    for file_name, task in _role_tasks():
        for key, args in task.items():
            if key.startswith(CLUSTER_MODULES) and key != K8S_AUTH_ENV_CHECK:
                yield file_name, task["name"], args


def test_every_kubernetes_call_passes_the_checked_kubeconfig_and_context():
    calls = list(_cluster_calls())
    # The Observability read, the manifest apply and the SubjectAccessReviews.
    assert {(file_name, name) for file_name, name, _args in calls} >= {
        ("deploy_manifests.yml", "Read the Observability namespace"),
        ("apply_manifest_file.yml", "Apply filtered RBAC resources from manifest file"),
        ("validate_permission_target.yml", "Run SubjectAccessReview checks for bootstrap service account"),
    }
    for file_name, name, args in calls:
        assert args.get("kubeconfig") == KUBECONFIG, (file_name, name)
        assert args.get("context") == CONTEXT, (file_name, name)


def test_kubeconfig_generation_passes_the_checked_kubeconfig_and_context_to_the_script():
    tasks = dict((task["name"], task) for _file_name, task in _role_tasks())
    argv = tasks["Generate kubeconfig from service account"]["ansible.builtin.command"]["argv"]
    assert argv[argv.index("--context") + 1] == CONTEXT
    assert argv[argv.index("--kubeconfig") + 1] == KUBECONFIG


def test_no_role_task_falls_back_to_an_omitted_hub_connection():
    for path in sorted(TASKS_DIR.glob("*.yml")):
        for line_number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
            if "acm_switchover_hubs" in line:
                assert "default(omit" not in line, (path.name, line_number)
                assert "get('context'" not in line and "get('kubeconfig'" not in line, (path.name, line_number)


def test_no_role_task_carries_its_own_tags():
    # A role task with its own tags could be selected without the untagged entry check.
    tagged = [(file_name, task.get("name")) for file_name, task in _role_tasks() if "tags" in task]
    assert tagged == []


def test_entry_check_is_untagged_unconditional_and_precedes_every_include_in_main():
    main = yaml.safe_load((TASKS_DIR / "main.yml").read_text(encoding="utf-8"))
    guards = [
        index
        for index, task in enumerate(main)
        if "ansible.builtin.assert" in task
        and any(
            "acm_hub_connection('primary', 'kubeconfig')" in str(item)
            for item in task["ansible.builtin.assert"]["that"]
        )
        and any(
            "acm_hub_connection('primary', 'context')" in str(item) for item in task["ansible.builtin.assert"]["that"]
        )
    ]
    assert len(guards) == 1, "main.yml must check the primary kubeconfig and context in one assert"
    guard = main[guards[0]]
    assert "tags" not in guard
    assert "when" not in guard
    assert "ignore_errors" not in guard and "failed_when" not in guard
    # The read-only settings check (#630) is the one include ahead of it.
    # #669: the K8S_AUTH_* check runs first, then the read-only settings check (#630).
    assert set(main[0]) == {"name", K8S_AUTH_ENV_CHECK, "ignore_errors"}
    assert main[1]["ansible.builtin.include_tasks"].endswith("common/tasks/require_complete_settings.yml")
    first_include = min(index for index, task in enumerate(main) if index > 1 and any(key in task for key in INCLUDES))
    assert guards[0] < first_include
    assert not any(key.startswith(CLUSTER_MODULES) and key != K8S_AUTH_ENV_CHECK for task in main for key in task)
