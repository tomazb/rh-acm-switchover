import pathlib

import yaml

REPO_ROOT = pathlib.Path(__file__).resolve().parents[5]
COLLECTION_ROOT = pathlib.Path(__file__).resolve().parents[2]
ROLE_DIR = pathlib.Path(__file__).resolve().parents[2] / "roles" / "rbac_bootstrap"
PREFLIGHT_TASKS = COLLECTION_ROOT / "roles" / "preflight" / "tasks"


def _load_tasks(name):
    return yaml.safe_load((ROLE_DIR / "tasks" / name).read_text(encoding="utf-8"))


def _operator_mco_verbs_from_clusterrole(path):
    docs = [doc for doc in yaml.safe_load_all(path.read_text(encoding="utf-8")) if doc]
    operator = next(doc for doc in docs if doc.get("metadata", {}).get("name") == "acm-switchover-operator")
    rule = next(
        rule
        for rule in operator["rules"]
        if rule.get("apiGroups") == ["observability.open-cluster-management.io"]
        and rule.get("resources") == ["multiclusterobservabilities"]
    )
    return set(rule["verbs"])


def _rbac_manifest_files(root):
    manifest_paths = {path for suffix in (".yaml", ".yml") for path in root.rglob(f"*{suffix}")}
    return sorted(path.relative_to(root) for path in manifest_paths)


def test_bootstrap_permission_validation_covers_shipped_argocd_rules():
    tasks = _load_tasks("validate_permission_target.yml")
    validation_tasks = [task for task in tasks if "tomazb.acm_switchover.acm_rbac_validate" in task]

    assert validation_tasks, "validate_permission_target.yml must expand RBAC requirements"
    for task in validation_tasks:
        module_args = task["tomazb.acm_switchover.acm_rbac_validate"]
        assert "argocd_mode" in module_args
        assert "argocd_install_type" in module_args

    argocd_mode_expr = validation_tasks[0]["tomazb.acm_switchover.acm_rbac_validate"]["argocd_mode"]
    assert "manage" in argocd_mode_expr
    assert "check" in argocd_mode_expr


def test_preflight_primary_rbac_expansion_requests_old_hub_finalization_delete():
    tasks = yaml.safe_load((PREFLIGHT_TASKS / "validate_rbac.yml").read_text(encoding="utf-8"))
    hub_tasks = yaml.safe_load((PREFLIGHT_TASKS / "validate_rbac_hub.yml").read_text(encoding="utf-8"))
    requirement_fact = next(
        task for task in tasks if task.get("name") == "Determine primary old-hub finalization RBAC requirement"
    )

    expression = requirement_fact["ansible.builtin.set_fact"]["_rbac_include_old_hub_finalization_primary"]
    assert "old_hub_action" in expression
    assert "secondary" in expression
    assert "skip_observability_checks" in expression
    assert "open-cluster-management-observability" in expression

    table_task = next(task for task in tasks if task.get("name") == "Build hub RBAC validation table")
    primary_entry, secondary_entry = table_task["ansible.builtin.set_fact"]["_rbac_hub_validations"]
    assert primary_entry["hub"] == "primary"
    assert "_rbac_include_old_hub_finalization_primary" in primary_entry["include_old_hub_finalization"]
    assert secondary_entry["include_old_hub_finalization"] is False

    expansion = next(
        task for task in hub_tasks if task.get("name") == "Expand required RBAC permissions for {{ rbac_hub.hub }} hub"
    )
    summary = next(
        task for task in hub_tasks if task.get("name") == "Summarize RBAC validation results for {{ rbac_hub.hub }} hub"
    )
    module_args = expansion["tomazb.acm_switchover.acm_rbac_validate"]
    summary_args = summary["tomazb.acm_switchover.acm_rbac_validate"]

    assert "include_old_hub_finalization" in module_args
    assert module_args["include_old_hub_finalization"] == "{{ rbac_hub.include_old_hub_finalization }}"
    assert summary_args["include_old_hub_finalization"] == "{{ rbac_hub.include_old_hub_finalization }}"


def test_preflight_validates_configured_managed_cluster_rbac():
    tasks = yaml.safe_load((PREFLIGHT_TASKS / "validate_rbac.yml").read_text(encoding="utf-8"))
    target_fact = next(
        task for task in tasks if task.get("name") == "Select managed clusters with kubeconfigs for RBAC validation"
    )
    include = next(task for task in tasks if task.get("name") == "Validate configured managed cluster RBAC permissions")
    summary = next(
        task for task in tasks if task.get("name") == "Summarize RBAC validation results for managed clusters"
    )

    target_expr = target_fact["ansible.builtin.set_fact"]["_rbac_managed_cluster_targets"]
    assert "default({}, true)" in target_expr
    assert "target.value.kubeconfig | default('', true)" in target_expr

    assert include["ansible.builtin.include_tasks"] == "validate_managed_cluster_rbac.yml"
    assert include["loop"] == "{{ _rbac_managed_cluster_targets | default([]) }}"
    assert include["loop_control"]["loop_var"] == "managed_cluster_target"
    assert "kubeconfig" not in str(include.get("when"))

    helper_tasks = yaml.safe_load((PREFLIGHT_TASKS / "validate_managed_cluster_rbac.yml").read_text(encoding="utf-8"))
    namespace_check = next(
        task for task in helper_tasks if task.get("name") == "Verify managed cluster agent namespace exists"
    )
    expansion = next(
        task for task in helper_tasks if task.get("name") == "Expand required RBAC permissions for managed cluster"
    )
    ssar = next(
        task for task in helper_tasks if task.get("name") == "Run SelfSubjectAccessReview checks for managed cluster"
    )
    collect = next(
        task for task in helper_tasks if task.get("name") == "Collect denied permissions for managed cluster"
    )

    namespace_args = namespace_check["kubernetes.core.k8s_info"]
    assert namespace_args["kind"] == "Namespace"
    assert namespace_args["name"] == "open-cluster-management-agent"
    assert namespace_args["kubeconfig"] == "{{ managed_cluster_target.value.kubeconfig }}"
    assert "managed_cluster_target.value.context | default('', true)" in namespace_args["context"]
    # Only a 403 is tolerated (#433); 401, 5xx and connection errors still fail the task.
    # Exactly these two conditions: a third clause, or an `or` widening the second one (for
    # example to tolerate 5xx), fails here.
    assert namespace_check["failed_when"] == [
        "_rbac_managed_cluster_agent_namespace.failed | default(false)",
        "not ((_rbac_managed_cluster_agent_namespace.msg | default('') | string)"
        ' is regex("^Exception \'403(?![0-9])"))',
    ]

    expansion_args = expansion["tomazb.acm_switchover.acm_rbac_validate"]
    assert expansion_args["hub"] == "managed-cluster {{ managed_cluster_target.key }}"
    assert expansion_args["scope"] == "managed_cluster"
    assert "_rbac_managed_cluster_agent_namespace.resources" in str(expansion.get("when"))

    assert ssar["ansible.builtin.include_tasks"] == "run_ssar.yml"
    ssar_vars = ssar["vars"]
    assert ssar_vars["acm_rbac_permissions"] == "{{ _rbac_expanded_managed_cluster.permissions }}"
    assert ssar_vars["_ssar_target_kubeconfig"] == "{{ managed_cluster_target.value.kubeconfig }}"
    assert ssar_vars["_ssar_target_context"] == "{{ managed_cluster_target.value.context | default('', true) }}"
    assert "_rbac_managed_cluster_agent_namespace.resources" in str(ssar.get("when"))

    assert collect["ansible.builtin.set_fact"]["_rbac_denied_permissions_managed_clusters"]
    summary_args = summary["tomazb.acm_switchover.acm_rbac_validate"]
    assert summary_args["scope"] == "managed_cluster"
    assert summary_args["denied_permissions"] == "{{ _rbac_denied_permissions_managed_clusters | default([]) }}"
    assert "_rbac_managed_cluster_targets" in str(summary.get("when"))


def test_managed_cluster_rbac_records_missing_agent_namespace():
    helper_tasks = yaml.safe_load((PREFLIGHT_TASKS / "validate_managed_cluster_rbac.yml").read_text(encoding="utf-8"))
    missing_namespace = next(
        task for task in helper_tasks if task.get("name") == "Record missing managed cluster agent namespace"
    )
    denied_expr = missing_namespace["ansible.builtin.set_fact"]["_rbac_denied_permissions_managed_clusters"]

    assert "managed_cluster_target.key" in denied_expr
    assert '"resource": "namespaces"' in denied_expr
    assert '"reason": "agent_namespace_missing"' in denied_expr
    assert "_rbac_managed_cluster_agent_namespace.msg" not in denied_expr
    assert "not (_rbac_managed_cluster_agent_namespace_forbidden | bool)" in str(missing_namespace["when"])


def test_managed_cluster_rbac_records_unavailable_namespace_api():
    """api_found false is not an empty read: the Namespace kind is not served (#433)."""
    helper_tasks = yaml.safe_load((PREFLIGHT_TASKS / "validate_managed_cluster_rbac.yml").read_text(encoding="utf-8"))
    unavailable = next(
        task for task in helper_tasks if task.get("name") == "Record unavailable managed cluster Namespace API"
    )
    missing_namespace = next(
        task for task in helper_tasks if task.get("name") == "Record missing managed cluster agent namespace"
    )
    denied_expr = unavailable["ansible.builtin.set_fact"]["_rbac_denied_permissions_managed_clusters"]

    assert "managed_cluster_target.key" in denied_expr
    assert '"resource": "namespaces"' in denied_expr
    assert '"reason": "agent_namespace_api_unavailable"' in denied_expr
    assert "_rbac_managed_cluster_agent_namespace.api_found" in str(unavailable["when"])
    assert "_rbac_managed_cluster_agent_namespace.api_found" in str(missing_namespace["when"])


def test_managed_cluster_rbac_records_forbidden_agent_namespace():
    """A forbidden agent Namespace read is a named denial, not a runtime error (#433)."""
    helper_tasks = yaml.safe_load((PREFLIGHT_TASKS / "validate_managed_cluster_rbac.yml").read_text(encoding="utf-8"))
    names = [task.get("name") for task in helper_tasks]
    classify = next(
        task for task in helper_tasks if task.get("name") == "Classify a forbidden managed cluster agent namespace read"
    )
    forbidden = next(
        task for task in helper_tasks if task.get("name") == "Record forbidden managed cluster agent namespace read"
    )
    denied_expr = forbidden["ansible.builtin.set_fact"]["_rbac_denied_permissions_managed_clusters"]

    assert names.index("Verify managed cluster agent namespace exists") < names.index(
        "Classify a forbidden managed cluster agent namespace read"
    )
    assert (
        "^Exception '403(?![0-9])"
        in classify["ansible.builtin.set_fact"]["_rbac_managed_cluster_agent_namespace_forbidden"]
    )
    assert "managed_cluster_target.key" in denied_expr
    assert '"resource": "namespaces"' in denied_expr
    assert '"verb": "get"' in denied_expr
    assert '"reason": "agent_namespace_forbidden"' in denied_expr
    assert "_rbac_managed_cluster_agent_namespace.msg" not in denied_expr
    assert str(forbidden["when"]) == "_rbac_managed_cluster_agent_namespace_forbidden | bool"


def test_managed_cluster_rbac_summary_says_when_to_reapply_the_policy():
    """Re-applying the shipped policy file is safe only where the policy is that file, unchanged (#433)."""
    tasks = yaml.safe_load((PREFLIGHT_TASKS / "validate_rbac.yml").read_text(encoding="utf-8"))
    summary = next(
        task for task in tasks if task.get("name") == "Summarize RBAC validation results for managed clusters"
    )
    action = summary["tomazb.acm_switchover.acm_rbac_validate"]["recommended_action"]

    assert action.startswith("On the hub that governs the managed cluster, apply ")
    assert "deploy/acm-policies/policy-managed-cluster-rbac.yaml from the project repository" in action
    assert "re-apply it only where the policy there is that file, unchanged" in action
    assert "already runs in enforce mode" not in action
    assert "without resourceNames" in action
    assert "docs/deployment/rbac-requirements.md in the project repository gives the check" in action


def test_run_ssar_omits_empty_context_for_managed_cluster_kubeconfigs():
    tasks = yaml.safe_load((PREFLIGHT_TASKS / "run_ssar.yml").read_text(encoding="utf-8"))
    ssar_task = next(task for task in tasks if task.get("name") == "Run SelfSubjectAccessReview for each permission")
    context_expr = ssar_task["kubernetes.core.k8s"]["context"]

    assert "_ssar_context" in context_expr
    assert "else omit" in context_expr


def test_operator_mco_delete_rule_matches_root_helm_and_collection_bundle():
    root_verbs = _operator_mco_verbs_from_clusterrole(REPO_ROOT / "deploy" / "rbac" / "clusterrole.yaml")
    bundled_verbs = _operator_mco_verbs_from_clusterrole(ROLE_DIR / "files" / "deploy" / "rbac" / "clusterrole.yaml")
    helm_clusterrole = (
        REPO_ROOT / "deploy" / "helm" / "acm-switchover-rbac" / "templates" / "clusterrole.yaml"
    ).read_text(encoding="utf-8")
    helm_snippet = (
        'apiGroups: ["observability.open-cluster-management.io"]\n'
        '    resources: ["multiclusterobservabilities"]\n'
        '    verbs: ["get", "list", "delete"]'
    )

    assert root_verbs == {"get", "list", "delete"}
    assert bundled_verbs == root_verbs
    assert helm_snippet in helm_clusterrole


def test_collection_bundled_rbac_manifests_match_root_manifests():
    root_dir = REPO_ROOT / "deploy" / "rbac"
    bundled_dir = ROLE_DIR / "files" / "deploy" / "rbac"
    root_files = _rbac_manifest_files(root_dir)
    bundled_files = _rbac_manifest_files(bundled_dir)

    assert root_files, "no RBAC manifests found in deploy/rbac"
    assert bundled_files, "no bundled RBAC manifests found in collection role"
    assert bundled_files == root_files
    for relative_path in root_files:
        assert (bundled_dir / relative_path).read_text(encoding="utf-8") == (root_dir / relative_path).read_text(
            encoding="utf-8"
        ), f"Bundled RBAC manifest drifted: {relative_path}"


def test_rbac_bootstrap_import_secret_read_switch_defaults_off_and_reaches_every_step():
    """#628: the extension switch is off by default, and a user dict without the key keeps it off."""
    defaults = yaml.safe_load((ROLE_DIR / "defaults" / "main.yml").read_text(encoding="utf-8"))
    assert defaults["acm_switchover_rbac_bootstrap"]["include_import_secret_read"] is False

    plan_task = next(
        task for task in _load_tasks("main.yml") if "tomazb.acm_switchover.acm_rbac_bootstrap" in task
    )
    plan_arg = plan_task["tomazb.acm_switchover.acm_rbac_bootstrap"]["include_import_secret_read"]
    # A user-supplied acm_switchover_rbac_bootstrap replaces the role default wholesale.
    assert "default(false)" in plan_arg

    target_tasks = _load_tasks("validate_permission_target.yml")
    subject_fact = next(task for task in target_tasks if "_rbac_bootstrap_subject" in task.get("ansible.builtin.set_fact", {}))
    switch_expr = subject_fact["ansible.builtin.set_fact"]["_rbac_bootstrap_target_include_import_secret_read"]
    assert "include_import_secret_read" in switch_expr
    assert "_rbac_bootstrap_role_target == 'operator'" in switch_expr
    validate_tasks = [task for task in target_tasks if "tomazb.acm_switchover.acm_rbac_validate" in task]
    assert len(validate_tasks) == 2
    for task in validate_tasks:
        assert (
            task["tomazb.acm_switchover.acm_rbac_validate"]["include_import_secret_read"]
            == "{{ _rbac_bootstrap_target_include_import_secret_read }}"
        )
