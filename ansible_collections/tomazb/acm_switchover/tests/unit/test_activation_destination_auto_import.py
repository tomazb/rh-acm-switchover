"""#600: the activation role clears the destination's stale disable-auto-import before immediate-import.

The runtime behaviour is covered against a fake hub in
tests/integration/test_activation_transaction_runtime.py, which includes task files one by one.
These static checks pin what only the parsed role shows: the include order in main.yml, the hub
the step targets, its preview guards and the activation result contract.
"""

import pathlib

import yaml

ACTIVATION_TASKS = pathlib.Path(__file__).resolve().parents[2] / "roles" / "activation" / "tasks"
CLEAR_TASK = ACTIVATION_TASKS / "clear_destination_auto_import.yml"
SELECT_TASK = ACTIVATION_TASKS / "select_disable_auto_import.yml"
DISABLE = "import.open-cluster-management.io/disable-auto-import"


def _activation_block():
    main = yaml.safe_load((ACTIVATION_TASKS / "main.yml").read_text())
    return next(item["block"] for item in main if item.get("name") == "Run activation phase")


def _tasks():
    return yaml.safe_load(CLEAR_TASK.read_text())


def _named(name):
    return next(task for task in _tasks() if task.get("name") == name)


def test_main_clears_after_the_restore_wait_and_before_immediate_import():
    includes = [task.get("ansible.builtin.include_tasks") for task in _activation_block()]
    wait = includes.index("wait_for_restore.yml")
    clear = includes.index("clear_destination_auto_import.yml")
    immediate = includes.index("apply_immediate_import.yml")
    assert wait < clear < immediate
    assert includes.count("clear_destination_auto_import.yml") == 1


def test_the_clear_targets_the_destination_hub_only():
    for path in (CLEAR_TASK, SELECT_TASK):
        text = path.read_text()
        assert "acm_switchover_hubs.primary" not in text
        assert "hub: primary" not in text
        assert "hub:" not in text  # strict_read.yml defaults to the destination (secondary) hub
    patch = _named("Remove disable-auto-import from the destination hub's ManagedClusters")
    k8s = patch["kubernetes.core.k8s"]
    assert k8s["kubeconfig"] == "{{ acm_switchover_hubs.secondary.kubeconfig }}"
    assert k8s["context"] == "{{ acm_switchover_hubs.secondary.context }}"
    assert k8s["state"] == "patched"
    assert k8s["definition"] == {"metadata": {"annotations": {DISABLE: None}}}
    assert patch["loop"] == "{{ _acm_clear_auto_import_targets }}"


def test_the_selection_is_one_strict_read_that_skips_local_cluster():
    tasks = yaml.safe_load(SELECT_TASK.read_text())
    read = next(task for task in tasks if task.get("ansible.builtin.include_tasks") == "strict_read.yml")
    assert read["vars"]["_acm_read"]["kind"] == "ManagedCluster"
    # A failed read is refused either way: the selection read plainly, the read-back naming the
    # clusters it just patched (_acm_disable_auto_import_patched).
    refuse = next(task for task in tasks if task.get("name") == "Refuse an unverified ManagedCluster inventory")
    assert refuse["when"] == [
        "_acm_disable_auto_import_read.read_status != 'ok'",
        "_acm_disable_auto_import_patched | default([]) | length == 0",
    ]
    refuse_read_back = next(
        task for task in tasks if task.get("name") == "Refuse an unverified ManagedCluster read-back"
    )
    assert refuse_read_back["when"] == [
        "_acm_disable_auto_import_read.read_status != 'ok'",
        "_acm_disable_auto_import_patched | default([]) | length > 0",
    ]
    assert "{{ _acm_disable_auto_import_patched | join(', ') }}" in refuse_read_back["ansible.builtin.fail"]["msg"]
    read_back = _named("Read the destination hub's ManagedClusters back after the removal")
    assert read_back["vars"]["_acm_disable_auto_import_patched"] == "{{ _acm_clear_auto_import_targets }}"
    assert "_acm_disable_auto_import_patched" not in _named("Read the destination hub's ManagedClusters")["vars"]
    select = next(task for task in tasks if task.get("name") == "Select ManagedClusters that carry disable-auto-import")
    text = str(select["ansible.builtin.set_fact"])
    assert "'local-cluster'" in text and DISABLE in text
    for name in (
        "Read the destination hub's ManagedClusters",
        "Read the destination hub's ManagedClusters back after the removal",
    ):
        assert _named(name)["ansible.builtin.include_tasks"] == "select_disable_auto_import.yml"


def test_writes_and_the_read_back_run_only_when_executing_outside_check_mode():
    for name in (
        "Remove disable-auto-import from the destination hub's ManagedClusters",
        "Read the destination hub's ManagedClusters back after the removal",
    ):
        guards = _named(name)["when"]
        assert "acm_switchover_execution.mode | default('dry_run') == 'execute'" in guards
        assert "not ansible_check_mode" in guards


def test_the_first_read_is_skipped_outside_execute_mode():
    guards = _named("Read the destination hub's ManagedClusters")["when"]
    assert guards == "acm_switchover_execution.mode | default('dry_run') == 'execute'"


def test_a_failed_patch_is_reported_by_name_not_swallowed():
    """Every cluster is attempted, then the next task fails naming each failed patch."""
    names = [task.get("name") for task in _tasks()]
    patch_index = names.index("Remove disable-auto-import from the destination hub's ManagedClusters")
    assert names[patch_index + 1] == "Fail when disable-auto-import could not be removed"
    assert _tasks()[patch_index]["register"] == "_acm_clear_auto_import_patch"
    fail = _named("Fail when disable-auto-import could not be removed")
    assert "not ansible_check_mode" in fail["when"]
    assert "_acm_clear_auto_import_patch.results" in fail["ansible.builtin.fail"]["msg"]
    assert fail["ansible.builtin.fail"]["msg"].startswith(
        "Failed to remove disable-auto-import from the destination hub's ManagedCluster(s): "
    )


def test_the_activation_result_contract_publishes_the_clear():
    publish = next(task for task in _activation_block() if task.get("name") == "Publish activation result contract")
    result = publish["ansible.builtin.set_fact"]["acm_switchover_activation_result"]
    assert result["disable_auto_import_clear"] == "{{ acm_switchover_clear_auto_import_result | default({}) }}"
