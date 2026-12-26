"""Tests for primary_prep disable-auto-import behavior."""

import pathlib

import yaml

from ansible_collections.tomazb.acm_switchover.plugins.module_utils.constants import (
    OBSERVABILITY_NAMESPACE,
    THANOS_COMPACTOR_STATEFULSET,
)

ROLES_DIR = pathlib.Path(__file__).resolve().parents[2] / "roles"
PRIMARY_PREP_TASKS = ROLES_DIR / "primary_prep" / "tasks"


def _load_yaml(name: str) -> list[dict]:
    return yaml.safe_load((PRIMARY_PREP_TASKS / name).read_text())


def _when_list(task: dict) -> list[str]:
    when = task.get("when")
    if when is None:
        return []
    return list(when) if isinstance(when, list) else [when]


def _walk_tasks(tasks: list[dict]):
    for task in tasks:
        yield task
        for key in ("block", "rescue", "always"):
            if key in task:
                yield from _walk_tasks(task[key])


def test_primary_prep_manage_auto_import_patches_managed_clusters():
    """primary_prep must add disable-auto-import annotations before activation."""
    tasks = _load_yaml("manage_auto_import.yml")
    text = (PRIMARY_PREP_TASKS / "manage_auto_import.yml").read_text()

    managed_cluster_queries = [
        task for task in tasks if task.get("kubernetes.core.k8s_info", {}).get("kind") == "ManagedCluster"
    ]
    patch_tasks = [task for task in tasks if "kubernetes.core.k8s" in task]

    assert managed_cluster_queries, "manage_auto_import.yml must query ManagedCluster resources"
    assert patch_tasks, "manage_auto_import.yml must patch ManagedClusters"
    assert "disable-auto-import" in text, "manage_auto_import.yml must add the disable-auto-import annotation"
    assert "local-cluster" in text, "manage_auto_import.yml must exclude local-cluster"


def test_primary_prep_discovers_thanos_compactor_with_named_get_and_execute_freshness():
    """#755 + #506: compactor discovery uses named GET, gates on primary Observability, and refreshes in execute."""
    tasks = _load_yaml("discover_resources.yml")
    compactor_reads = [task for task in tasks if task.get("kubernetes.core.k8s_info", {}).get("kind") == "StatefulSet"]
    assert len(compactor_reads) == 1
    compactor_read = compactor_reads[0]
    k8s_args = compactor_read["kubernetes.core.k8s_info"]

    assert k8s_args["api_version"] == "apps/v1"
    assert k8s_args["name"] == THANOS_COMPACTOR_STATEFULSET
    assert k8s_args["namespace"] == OBSERVABILITY_NAMESPACE
    assert "label_selectors" not in k8s_args, (
        "Named GET must not pass label_selectors or omit name, which issues a StatefulSet LIST "
        "forbidden by shipped operator RBAC (#755)"
    )
    assert compactor_read["register"] == "_acm_primary_prep_compactor_live_info"

    when = _when_list(compactor_read)
    assert when[0] == "lookup('tomazb.acm_switchover.admit_internal_inputs')"
    when_joined = "\n".join(str(item) for item in when)
    assert "acm_switchover_primary_has_observability | default(false) | bool" in when_joined
    assert "not (acm_switchover_features.skip_observability_checks | default(false) | bool)" in when_joined
    assert "acm_switchover_execution.mode | default('dry_run') == 'execute'" in when_joined
    assert "acm_primary_compactor_info is not defined" in when_joined

    publish_tasks = [
        task for task in tasks if "acm_primary_compactor_info" in (task.get("ansible.builtin.set_fact") or {})
    ]
    assert len(publish_tasks) == 1
    publish_when = _when_list(publish_tasks[0])
    assert publish_when[0] == "lookup('tomazb.acm_switchover.admit_internal_inputs')"
    assert "_acm_primary_prep_compactor_live_info is defined" in publish_when
    assert "not (_acm_primary_prep_compactor_live_info.skipped | default(false))" in publish_when


def test_primary_prep_scales_observability_only_when_primary_observability_was_detected():
    tasks = list(_walk_tasks(_load_yaml("main.yml")))
    scale_tasks = [task for task in tasks if task.get("ansible.builtin.include_tasks") == "scale_observability.yml"]

    assert scale_tasks, "primary_prep must include scale_observability.yml"
    assert "acm_switchover_primary_has_observability" in str(scale_tasks[0].get("when", ""))


def test_scale_observability_prefers_live_discovery_and_fails_when_compactor_is_missing():
    tasks = _load_yaml("scale_observability.yml")
    select_tasks = [
        task for task in tasks if "_acm_effective_compactor_info" in (task.get("ansible.builtin.set_fact") or {})
    ]
    assert len(select_tasks) == 1
    select_expr = select_tasks[0]["ansible.builtin.set_fact"]["_acm_effective_compactor_info"]
    assert "_acm_primary_prep_compactor_live_info" in select_expr
    assert "not (_acm_primary_prep_compactor_live_info.skipped | default(false))" in select_expr
    assert "acm_primary_compactor_info | default({})" in select_expr

    fail_tasks = [
        task
        for task in tasks
        if "Thanos compactor StatefulSet was not found" in str(task.get("ansible.builtin.fail", {}))
    ]

    assert fail_tasks, "detected Observability with no Thanos compactor must fail primary_prep"
    fail_when = str(fail_tasks[0].get("when", ""))
    assert "(_acm_effective_compactor_info.resources | default([]) | length) == 0" in fail_when
    assert "acm_switchover_execution.mode" in fail_when


def test_scale_observability_blocks_when_thanos_pods_remain():
    """Collection primary_prep must block when Thanos pods remain after scale-down."""
    text = (PRIMARY_PREP_TASKS / "scale_observability.yml").read_text()
    tasks = _load_yaml("scale_observability.yml")

    pod_queries = [
        task for task in tasks if task.get("tomazb.acm_switchover.acm_k8s_read_outcome", {}).get("kind") == "Pod"
    ]
    verification_failures = [
        task
        for task in tasks
        if "Unable to verify Thanos compactor pod termination" in str(task.get("ansible.builtin.fail", {}))
    ]
    count_failures = [
        task for task in tasks if "Thanos compactor still has" in str(task.get("ansible.builtin.fail", {}))
    ]

    assert "ansible.builtin.pause" not in text
    assert pod_queries, "scale_observability.yml must query Thanos compactor pods after scaling"
    pod_query = pod_queries[0]
    query_args = pod_query["tomazb.acm_switchover.acm_k8s_read_outcome"]
    assert query_args["read_mode"] == "list"
    assert query_args["api_version"] == "v1"
    assert query_args["namespace"] == "open-cluster-management-observability"
    assert "app.kubernetes.io/name=thanos-compact" in str(query_args)
    assert query_args["kubeconfig"] == "{{ acm_switchover_hubs.primary.kubeconfig }}"
    assert query_args["context"] == "{{ acm_switchover_hubs.primary.context }}"
    assert pod_query.get("retries") == 30
    assert pod_query.get("delay") == 10
    assert pod_query.get("failed_when") is False
    assert pod_query.get("no_log") is True

    until = str(pod_query.get("until", ""))
    assert "read_status == 'ok'" in until
    assert "resources is defined" in until
    assert "resources | type_debug" in until
    assert "'list'" in until
    assert "resources | length" in until
    assert "default([])" not in until
    assert ".failed" not in until
    assert "is failed" not in until

    assert verification_failures, "unverified Pod reads must fail primary_prep"
    assert count_failures, "remaining Thanos compactor pods must fail primary_prep"
    verification_when = str(verification_failures[0].get("when", ""))
    count_when = str(count_failures[0].get("when", ""))
    decision_text = until + verification_when + count_when
    assert "read_status" in verification_when
    assert "type_debug" in verification_when
    assert "read_status == 'ok'" in count_when
    assert "resources | length" in count_when
    assert ".failed" not in decision_text
    assert "is failed" not in decision_text
    assert "acm_primary_compactor_pods_after_scale.resources | default([])" not in decision_text


def test_primary_prep_rehydrates_primary_observability_and_respects_skip_flag():
    """#456: direct primary_prep entry restores primary_has_observability unless skipped or overridden."""
    tasks = list(_walk_tasks(_load_yaml("main.yml")))
    rehydrate_tasks = [
        task
        for task in tasks
        if task.get("name") == "Rehydrate primary Observability fact from checkpoint on direct role entry"
    ]
    assert rehydrate_tasks, "primary_prep/main.yml must restore primary_has_observability from checkpoint"
    rehydrate_when = str(rehydrate_tasks[0].get("when", ""))
    assert "acm_switchover_primary_has_observability is not defined" in rehydrate_when
    assert "primary_has_observability" in rehydrate_when

    scale_tasks = [task for task in tasks if task.get("ansible.builtin.include_tasks") == "scale_observability.yml"]
    assert scale_tasks
    scale_when = str(scale_tasks[0].get("when", ""))
    assert "acm_switchover_primary_has_observability" in scale_when
    assert "skip_observability_checks" in scale_when
