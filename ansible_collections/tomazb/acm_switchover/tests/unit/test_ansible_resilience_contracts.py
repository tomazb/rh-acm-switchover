"""Tests for high-signal Ansible resilience contracts."""

import json
import pathlib

import yaml
from jinja2 import Environment
from yaml_contract_helpers import _flatten_tasks, _when_text

COLLECTION_DIR = pathlib.Path(__file__).resolve().parents[2]
ROLES_DIR = COLLECTION_DIR / "roles"
PLAYBOOKS_DIR = COLLECTION_DIR / "playbooks"
TESTS_DIR = COLLECTION_DIR / "tests"

ARGOCD_TASKS = ROLES_DIR / "argocd_manage" / "tasks"
ACTIVATION_TASKS = ROLES_DIR / "activation" / "tasks"
COMMON_TASKS = ROLES_DIR / "common" / "tasks"
PREFLIGHT_TASKS = ROLES_DIR / "preflight" / "tasks"
PRIMARY_PREP_TASKS = ROLES_DIR / "primary_prep" / "tasks"
POST_ACTIVATION_TASKS = ROLES_DIR / "post_activation" / "tasks"
FINALIZATION_TASKS = ROLES_DIR / "finalization" / "tasks"
DECOMMISSION_TASKS = ROLES_DIR / "decommission" / "tasks"


def _load_yaml(path: pathlib.Path) -> list[dict]:
    return yaml.safe_load(path.read_text())


def test_activate_restore_verifies_patch_application_after_patch():
    """R4-04: an accepted guarded PATCH is bound only by a strict post-read and the post_patch decision."""
    text = (ACTIVATION_TASKS / "activate_restore.yml").read_text()
    patch_at = text.index("action: patch")
    post_read = text.index("_acm_read_fact: _acm_patch_post_read", patch_at)
    bind = text.index("operation: post_patch", post_read)
    persist = text.index('migration_backups: "{{ _acm_post_patch.candidate }}"', bind)
    assert patch_at < post_read < bind < persist
    assert "kubernetes.core.k8s:" not in text, "Restore mutations go only through acm_restore_guarded_mutation"
    tasks = str(_load_yaml(ACTIVATION_TASKS / "activate_restore.yml"))
    assert "http_accepted" not in tasks, "acceptance is decided from accepted/reason, never http_accepted"


def _all_tasks(tasks):
    for task in tasks:
        yield task
        for section in ("block", "rescue", "always"):
            yield from _all_tasks(task.get(section) or [])


def test_full_restore_waits_for_managed_cluster_presence_after_acm_restore():
    """R4-04: after the Restore completion proof, ManagedClusters are checked by strict reads;
    a full restore polls them first, and the fresh completion proof is taken only after that."""
    tasks = list(_all_tasks(_load_yaml(ACTIVATION_TASKS / "wait_for_restore.yml")))
    names = [task.get("name") for task in tasks]
    expectation_text = (COMMON_TASKS / "resolve_managed_cluster_expectation.yml").read_text()

    poll = tasks[names.index("Poll the journaled Restore until its completion proof holds")]
    mc_wait = tasks[names.index("Wait for full-restore ManagedCluster resources")]
    verify = tasks[names.index("Verify the ManagedCluster resources were restored")]
    bundle = tasks[names.index("Prove completion afresh and build the evidence bundle")]
    assert names.index(poll["name"]) < names.index(mc_wait["name"]) < names.index(verify["name"])
    assert names.index(verify["name"]) < names.index(bundle["name"])
    assert mc_wait["ansible.builtin.include_tasks"] == "poll_managed_clusters.yml"
    assert "(_acm_effective_operation | default(acm_switchover_operation | default({}), true)).method == 'full'" in str(
        mc_wait["when"]
    )
    assert verify["tomazb.acm_switchover.acm_migration_evidence"]["operation"] == "verify_managed_clusters"
    assert (
        "(_acm_effective_operation | default(acm_switchover_operation | default({}), true)).min_managed_clusters"
        " is defined"
    ) in expectation_text
    assert "acm_switchover_expected_managed_cluster_count" in expectation_text
    assert (
        "1\n          if ((_acm_effective_operation | default(acm_switchover_operation | default({}), true))"
        ".restore_only | default(false) | bool)"
    ) in expectation_text


def test_preflight_validate_rbac_detects_argocd_install_type():
    """preflight RBAC validation must detect Argo CD install type instead of hardcoding unknown."""
    hub_tasks = _load_yaml(PREFLIGHT_TASKS / "validate_rbac_hub.yml")
    hub_text = (PREFLIGHT_TASKS / "validate_rbac_hub.yml").read_text()
    main_text = (PREFLIGHT_TASKS / "validate_rbac.yml").read_text()
    argocds_crd = ".".join(("argocds", "argoproj", "io"))
    applications_crd = ".".join(("applications", "argoproj", "io"))

    crd_queries = [
        task for task in hub_tasks if task.get("kubernetes.core.k8s_info", {}).get("kind") == "CustomResourceDefinition"
    ]
    assert crd_queries, "validate_rbac_hub.yml must query Argo CD CRDs to determine install type"
    assert argocds_crd in hub_text, "validate_rbac_hub.yml must detect operator installs via the argocds CRD"
    for text in (main_text, hub_text):
        assert (
            "argocd_install_type: unknown" not in text
        ), "RBAC validation must stop widening permissions with a hardcoded unknown install type"
    assert (
        applications_crd in hub_text
    ), "validate_rbac_hub.yml must probe the applications CRD to distinguish vanilla Argo CD from no install"
    assert "'check'" in main_text, "validate_rbac.yml must support the read-only Argo CD RBAC check mode"
    assert "skip_gitops_check" in main_text, "validate_rbac.yml must derive Argo CD RBAC mode from skip_gitops_check"


def test_decommission_validates_rbac_before_destructive_steps():
    """decommission must perform RBAC validation before deleting resources."""
    assert (
        DECOMMISSION_TASKS / "validate_rbac.yml"
    ).exists(), "decommission must define a dedicated RBAC validation task file"

    # Flattened: the delete includes live inside the substep block whose rescue
    # records the failed outcome and whose always publishes the summary artifact.
    main_tasks = _flatten_tasks(_load_yaml(DECOMMISSION_TASKS / "main.yml"))
    includes = [task.get("ansible.builtin.include_tasks", "") for task in main_tasks]

    assert "validate_rbac.yml" in includes, "decommission/main.yml must include validate_rbac.yml"
    assert "delete_managed_clusters.yml" in includes, "decommission/main.yml must include delete_managed_clusters.yml"
    assert includes.index("validate_rbac.yml") < includes.index(
        "delete_managed_clusters.yml"
    ), "decommission RBAC validation must run before destructive delete tasks"
    validate_include = next(
        task for task in main_tasks if task.get("ansible.builtin.include_tasks") == "validate_rbac.yml"
    )
    assert validate_include["when"] == [
        "lookup('tomazb.acm_switchover.admit_internal_inputs')",
        "not (acm_switchover_features.skip_rbac_validation | default(false) | bool)",
    ]

    validate_text = (DECOMMISSION_TASKS / "validate_rbac.yml").read_text()
    assert "tomazb.acm_switchover.acm_rbac_validate" in validate_text
    assert "include_decommission: true" in validate_text
    assert "decommission_only: true" in validate_text
    assert "run_ssar" in validate_text, "decommission validate_rbac.yml must execute SSAR checks before proceeding"


def test_decommission_asserts_explicit_primary_hub_before_kubernetes_operations():
    """Decommission must not fall through to the implicit kube context when primary input is empty."""
    main_tasks = _load_yaml(DECOMMISSION_TASKS / "main.yml")
    flattened_tasks = _flatten_tasks(main_tasks)
    first_k8s_index = next(
        index
        for index, task in enumerate(flattened_tasks)
        if "kubernetes.core.k8s_info" in task or "kubernetes.core.k8s" in task
    )
    assert_tasks = [
        (index, task)
        for index, task in enumerate(flattened_tasks)
        if "ansible.builtin.assert" in task and index < first_k8s_index
    ]

    assert assert_tasks, "decommission/main.yml must assert primary hub inputs before Kubernetes calls"
    assert_text = "\n".join(str(task["ansible.builtin.assert"]) for _index, task in assert_tasks)
    assert "acm_switchover_hubs.primary.kubeconfig" in assert_text
    assert "acm_switchover_hubs.primary.context" in assert_text
    assert "| length) > 0" in assert_text
    assert "default kube context" in assert_text


def test_decommission_autodetects_observability_by_default_before_rbac():
    """Decommission should derive observability from the namespace unless explicitly overridden."""
    defaults = yaml.safe_load((ROLES_DIR / "decommission" / "defaults" / "main.yml").read_text())
    main_text = (DECOMMISSION_TASKS / "main.yml").read_text()
    main_tasks = _flatten_tasks(_load_yaml(DECOMMISSION_TASKS / "main.yml"))
    includes = [task.get("ansible.builtin.include_tasks", "") for task in main_tasks]

    assert defaults["acm_switchover_decommission"]["has_observability"] == "auto"
    assert "Namespace" in main_text
    assert "open-cluster-management-observability" in main_text
    assert "acm_switchover_decommission_effective_has_observability" in main_text

    namespace_lookup_index = next(
        index
        for index, task in enumerate(main_tasks)
        if task.get("kubernetes.core.k8s_info", {}).get("kind") == "Namespace"
    )
    observability_fact_index = next(
        index
        for index, task in enumerate(main_tasks)
        if "acm_switchover_decommission_effective_has_observability" in str(task.get("ansible.builtin.set_fact", {}))
    )
    validate_index = includes.index("validate_rbac.yml")

    assert namespace_lookup_index < observability_fact_index < validate_index
    assert validate_index < includes.index("delete_observability.yml")


def test_decommission_observability_autodetection_fails_closed():
    """Auto detection must not convert 403/timeouts/API errors into no-observability."""
    main_tasks = _load_yaml(DECOMMISSION_TASKS / "main.yml")
    namespace_task = next(
        task for task in main_tasks if task.get("kubernetes.core.k8s_info", {}).get("kind") == "Namespace"
    )

    assert "failed_when" not in namespace_task
    assert "ignore_errors" not in namespace_task


def test_decommission_playbook_exposes_precheck_role_path():
    """decommission playbook must still run through the decommission role entrypoint.

    The playbook moved from a bare ``roles:`` list to ``tasks:`` so it can own the
    standalone checkpoint lifecycle around the role (enter, then the include and pass
    in a block, with fail in a rescue). The entrypoint contract this test exists for
    is unchanged: the shared role is still what performs the teardown.
    """
    playbook = yaml.safe_load((PLAYBOOKS_DIR / "decommission.yml").read_text())
    included = [
        task["ansible.builtin.include_role"]["name"]
        for task in _flatten_tasks(playbook[0].get("tasks", []))
        if "ansible.builtin.include_role" in task
    ]
    assert "tomazb.acm_switchover.decommission" in included


def test_decommission_defaults_missing_execution_mode_to_dry_run_for_destructive_tasks():
    """Missing execution.mode must not fall through to live deletes."""
    files = [
        DECOMMISSION_TASKS / "main.yml",
        DECOMMISSION_TASKS / "teardown_one_managed_cluster.yml",
        DECOMMISSION_TASKS / "delete_multiclusterhub.yml",
        DECOMMISSION_TASKS / "delete_observability.yml",
    ]

    for path in files:
        text = path.read_text()
        assert "default('') != 'dry_run'" not in text
        assert "default('') == 'dry_run'" not in text
        assert "default('dry_run')" in text, f"{path.name} must treat missing execution.mode as dry_run"


def test_decommission_summary_uses_report_artifact_safe_path_policy():
    """Optional decommission summaries must use the shared report artifact writer."""
    main_tasks = _flatten_tasks(_load_yaml(DECOMMISSION_TASKS / "main.yml"))
    summary_tasks = [task for task in main_tasks if task.get("name") == "Write decommission summary when requested"]

    assert summary_tasks, "decommission/main.yml must write the optional summary"
    summary_task = summary_tasks[0]
    artifact_args = summary_task.get("tomazb.acm_switchover.acm_report_artifact")
    assert artifact_args, "decommission summary writes must use acm_report_artifact"
    assert artifact_args["path"] == "{{ _acm_summary_path_abs }}"
    assert artifact_args["report"] == "{{ acm_switchover_decommission_result }}"
    assert artifact_args["mode"] == "0644"
    summary_when = _when_text(summary_task)
    assert "_acm_decommission_summary_path | default('') | length > 0" in summary_when
    assert "not ansible_check_mode" in summary_when, (
        "the summary writer must be skipped in check mode: acm_report_artifact reports a "
        "prospective changed=true, and check mode may report no change at all"
    )
    assert not any(
        task.get("ansible.builtin.copy", {}).get("dest") == "{{ _acm_summary_path_abs }}" for task in main_tasks
    ), "decommission summary writes must not bypass artifact path validation"


def test_discovery_summary_uses_report_artifact_safe_path_policy():
    """Optional discovery summaries must use the shared report artifact writer."""
    main_tasks = _load_yaml(ROLES_DIR / "discovery" / "tasks" / "main.yml")
    summary_tasks = [task for task in main_tasks if task.get("name") == "Write summary when requested"]

    assert summary_tasks, "discovery/main.yml must write the optional summary"
    summary_task = summary_tasks[0]
    artifact_args = summary_task.get("tomazb.acm_switchover.acm_report_artifact")
    assert artifact_args, "discovery summary writes must use acm_report_artifact"
    assert artifact_args["path"] == "{{ _acm_summary_path_abs }}"
    assert artifact_args["report"] == "{{ acm_switchover_discovery_result }}"
    assert artifact_args["mode"] == "0644"
    assert not any(
        task.get("ansible.builtin.copy", {}).get("dest") == "{{ _acm_summary_path_abs }}" for task in main_tasks
    ), "discovery summary writes must not bypass artifact path validation"


def test_rbac_bootstrap_summary_uses_report_artifact_safe_path_policy():
    """Optional RBAC bootstrap summaries must use the shared report artifact writer."""
    main_tasks = _load_yaml(ROLES_DIR / "rbac_bootstrap" / "tasks" / "main.yml")
    summary_tasks = [task for task in main_tasks if task.get("name") == "Write summary when requested"]

    assert summary_tasks, "rbac_bootstrap/main.yml must write the optional summary"
    summary_task = summary_tasks[0]
    artifact_args = summary_task.get("tomazb.acm_switchover.acm_report_artifact")
    assert artifact_args, "rbac_bootstrap summary writes must use acm_report_artifact"
    assert artifact_args["path"] == "{{ _acm_summary_path_abs }}"
    assert artifact_args["report"] == "{{ acm_switchover_rbac_bootstrap_result }}"
    assert artifact_args["mode"] == "0644"
    assert not any(
        task.get("ansible.builtin.copy", {}).get("dest") == "{{ _acm_summary_path_abs }}" for task in main_tasks
    ), "rbac_bootstrap summary writes must not bypass artifact path validation"


def test_argocd_manage_test_summary_uses_report_artifact_safe_path_policy():
    """The optional Argo CD test summary must use the shared report artifact writer."""
    play_tasks = _flatten_tasks(_load_yaml(PLAYBOOKS_DIR / "argocd_manage_test.yml")[0]["tasks"])
    summary_tasks = [task for task in play_tasks if task.get("name") == "Write summary file"]

    assert summary_tasks, "argocd_manage_test.yml must write the optional summary"
    summary_task = summary_tasks[0]
    artifact_args = summary_task.get("tomazb.acm_switchover.acm_report_artifact")
    assert artifact_args, "argocd_manage_test summary writes must use acm_report_artifact"
    assert artifact_args["path"] == "{{ _acm_summary_path_abs }}"
    assert artifact_args["mode"] == "0644"
    assert not any(
        task.get("ansible.builtin.copy", {}).get("dest") == "{{ _acm_summary_path_abs }}" for task in play_tasks
    ), "argocd_manage_test summary writes must not bypass artifact path validation"


def test_decommission_waits_for_non_local_managed_clusters_before_mch_delete():
    """ManagedCluster absence must be proved before MultiClusterHub deletion starts.

    R4-03 PR D moved polling into ``acm_uid_guarded_delete`` plus a final strict
    named GET; family YAML no longer uses a post-delete ``k8s_info`` until loop.
    """
    family = (DECOMMISSION_TASKS / "delete_managed_clusters.yml").read_text()
    one = (DECOMMISSION_TASKS / "teardown_one_managed_cluster.yml").read_text()
    main = (DECOMMISSION_TASKS / "main.yml").read_text()

    assert "acm_uid_guarded_delete" in one
    assert "wait_timeout:" in one
    assert "Re-read this ManagedCluster for final absence proof" in one
    assert "local-cluster" in family
    assert "include_tasks: teardown_one_managed_cluster.yml" in family
    assert main.index("delete_managed_clusters.yml") < main.index("delete_multiclusterhub.yml")


def test_decommission_checks_clusterdeployments_before_managedcluster_delete():
    """ManagedCluster deletion must have a just-in-time Hive preserveOnDelete safety gate."""
    tasks = _load_yaml(DECOMMISSION_TASKS / "delete_managed_clusters.yml")
    flattened_tasks = _flatten_tasks(tasks)
    text = (DECOMMISSION_TASKS / "delete_managed_clusters.yml").read_text()

    clusterdeployment_reads = [
        task
        for task in flattened_tasks
        if task.get("tomazb.acm_switchover.acm_k8s_read_outcome", {}).get("kind") == "ClusterDeployment"
    ]
    fail_tasks = [task for task in flattened_tasks if task.get("ansible.builtin.fail")]

    assert clusterdeployment_reads, "delete_managed_clusters.yml must re-read Hive ClusterDeployments"
    assert fail_tasks, "delete_managed_clusters.yml must fail before unsafe deletes"
    assert text.index("Read Hive ClusterDeployments before ManagedCluster deletion") < text.index(
        "Block unsafe ManagedCluster deletion"
    )
    assert text.index("Block unsafe ManagedCluster deletion") < text.index(
        "Tear down each ManagedCluster in the work set"
    )
    assert "_acm_mc_live_names" in text
    assert "preserveOnDelete" in text
    assert "clusterMetadata" in text
    assert "clusterInstallRef" in text
    assert "Cannot verify ManagedCluster relationship" in text
    assert "local-cluster" in text
    assert "from_json" in text
    assert "to_json" in text


def _render_clusterdeployment_delete_safety(clusterdeployments: list[dict], target_names: list[str]) -> dict:
    tasks = _load_yaml(DECOMMISSION_TASKS / "delete_managed_clusters.yml")
    classify_task = next(
        task
        for task in tasks
        if task.get("name") == "Classify matching ClusterDeployments before ManagedCluster deletion"
    )
    expression = classify_task["vars"]["_acm_mc_cd_delete_safety_json"]
    environment = Environment()
    environment.filters["bool"] = bool
    environment.filters["to_json"] = json.dumps
    environment.filters["unique"] = lambda values: list(dict.fromkeys(values))
    rendered = environment.from_string(expression).render(
        _acm_mc_cd_read={"resources": clusterdeployments},
        _acm_mc_live_names=target_names,
    )

    return json.loads(rendered)


def test_decommission_clusterdeployment_safety_classifier_behavior():
    """The actual Jinja classifier must preserve safe matches and fail closed on ambiguous relationships."""
    by_metadata_name = {
        "metadata": {"namespace": "hive-ns", "name": "cluster-a"},
        "spec": {"preserveOnDelete": False},
    }
    by_spec_cluster_name = {
        "metadata": {"namespace": "hive-ns", "name": "install-b"},
        "spec": {"clusterName": "cluster-b", "preserveOnDelete": False},
    }
    by_cluster_metadata = {
        "metadata": {"namespace": "hive-ns", "name": "install-c"},
        "spec": {
            "clusterMetadata": {"clusterName": "cluster-c"},
            "preserveOnDelete": False,
        },
    }
    by_install_ref_convention = {
        "metadata": {"namespace": "cluster-d", "name": "install-d"},
        "spec": {"clusterInstallRef": {"name": "cluster-d"}, "preserveOnDelete": False},
    }
    preserved = {
        "metadata": {"namespace": "hive-ns", "name": "cluster-e"},
        "spec": {"preserveOnDelete": True},
    }
    ambiguous = {
        "metadata": {"namespace": "cluster-g", "name": "cluster-f"},
        "spec": {"preserveOnDelete": True},
    }
    plausible = {
        "metadata": {"namespace": "cluster-h", "name": "install-h"},
        "spec": {"preserveOnDelete": True},
    }

    safety = _render_clusterdeployment_delete_safety(
        [
            by_metadata_name,
            by_spec_cluster_name,
            by_cluster_metadata,
            by_install_ref_convention,
            preserved,
            ambiguous,
            plausible,
        ],
        [
            "cluster-a",
            "cluster-b",
            "cluster-c",
            "cluster-d",
            "cluster-e",
            "cluster-f",
            "cluster-g",
            "cluster-h",
        ],
    )

    assert "cluster-a (hive-ns/cluster-a)" in safety["unsafe"]
    assert "cluster-b (hive-ns/install-b)" in safety["unsafe"]
    assert "cluster-c (hive-ns/install-c)" in safety["unsafe"]
    assert "cluster-d (cluster-d/install-d)" in safety["unsafe"]
    assert not any("cluster-e" in item for item in safety["unsafe"])
    assert any(
        "cluster-g/cluster-f: conflicting ManagedCluster identifiers" in item
        and "metadata.name=cluster-f" in item
        and "metadata.namespace=cluster-g" in item
        for item in safety["unverified"]
    )
    assert any(
        "cluster-h/install-h: plausible but unverified ManagedCluster relationship" in item
        and "metadata.namespace=cluster-h" in item
        for item in safety["unverified"]
    )


def test_decommission_missing_clusterdeployment_api_fails_before_delete():
    """Missing Hive ClusterDeployment API must fail before ManagedCluster deletion."""
    text = (DECOMMISSION_TASKS / "delete_managed_clusters.yml").read_text()

    assert "Unable to verify ClusterDeployment preserveOnDelete safety" in text
    assert "kind_not_served" in text
    assert "Record verified absence of Hive ClusterDeployment API" not in text
    assert "_clusterdeployments_verified_absent" not in text
    assert text.index("Unable to verify ClusterDeployment preserveOnDelete safety") < text.index(
        "Tear down each ManagedCluster in the work set"
    )


def test_decommission_uses_fixed_guarded_mco_and_strictly_resolved_mch_targets():
    """Both families delete exactly one UID-guarded target; neither loops a discovery.

    Inverted for R4-03 PR E / E6: the MCH path no longer enumerates resources with
    `k8s_info` and deletes them by name in a loop. It resolves one target strictly and
    deletes it through the guarded module, like MCO.
    """
    mco_tasks = _load_yaml(DECOMMISSION_TASKS / "delete_observability.yml")
    guarded = [task for task in mco_tasks if "tomazb.acm_switchover.acm_uid_guarded_delete" in task]
    assert len(guarded) == 1
    guarded_args = guarded[0]["tomazb.acm_switchover.acm_uid_guarded_delete"]
    assert guarded_args["name"] == "observability"
    assert guarded_args["resource_name"] == "multiclusterobservabilities"
    assert "loop" not in guarded[0]

    # Flattened: E6 wraps the guarded delete in the block/rescue section 11 requires to
    # preserve an accepted DELETE's `changed` across the module failure, and an
    # unflattened load cannot see a task inside a block.
    mch_tasks = _flatten_tasks(_load_yaml(DECOMMISSION_TASKS / "delete_multiclusterhub.yml"))
    assert not [task for task in mch_tasks if task.get("kubernetes.core.k8s_info", {}).get("kind") == "MultiClusterHub"]
    assert not [task for task in mch_tasks if task.get("kubernetes.core.k8s", {}).get("kind") == "MultiClusterHub"]
    mch_guarded = [task for task in mch_tasks if "tomazb.acm_switchover.acm_uid_guarded_delete" in task]
    assert len(mch_guarded) == 1
    mch_args = mch_guarded[0]["tomazb.acm_switchover.acm_uid_guarded_delete"]
    assert mch_args["resource_name"] == "multiclusterhubs"
    assert "expected_uid" in mch_args
    assert "loop" not in mch_guarded[0]


def test_decommission_drains_observability_pods_and_classifies_acm_pods():
    """Both families drain before they finish; only the MCH family classifies ownership.

    Renamed for R4-03 PR E / E6: the MultiClusterHub half is no longer a raw Pod "wait"
    that warns, so the old name described behaviour the role must not have.
    """
    obs_text = (DECOMMISSION_TASKS / "delete_observability.yml").read_text()
    obs_tasks = _load_yaml(DECOMMISSION_TASKS / "delete_observability.yml")
    mch_text = (DECOMMISSION_TASKS / "delete_multiclusterhub.yml").read_text()
    mch_tasks = _flatten_tasks(_load_yaml(DECOMMISSION_TASKS / "delete_multiclusterhub.yml"))

    assert "kind: Pod" in obs_text
    assert "until" in obs_text
    # Asserted on the PARSED task, not on the file text: a literal "failed_when: false"
    # search misses every other YAML spelling of the same value (`no`, `off`, `False`,
    # `0`) and over-reaches to any other task in the file. Unlike the MultiClusterHub
    # wait below, a lingering observability pod must FAIL the drain, so this task must
    # carry no failure absorption at all.
    obs_pod_wait = next(task for task in obs_tasks if task.get("name") == "Wait for observability pods to terminate")
    assert "failed_when" not in obs_pod_wait
    assert "ignore_errors" not in obs_pod_wait
    assert "Fail closed when the scoped observability pod inventory is unverifiable" in obs_text
    assert "open-cluster-management-observability" in obs_text
    # E6 inverts the MultiClusterHub half: the drain is a bounded classifier loop whose
    # timeout FAILS, not a raw Pod wait that warns. A lingering ACM Pod is unfinished
    # teardown, and the name prefix proves nothing about ownership.
    assert not [task for task in mch_tasks if task.get("kubernetes.core.k8s_info", {}).get("kind") == "Pod"]
    assert "rejectattr" not in mch_text
    assert "Some ACM pods still running" not in mch_text
    classify = [
        task
        for task in mch_tasks
        if task.get("tomazb.acm_switchover.acm_pod_owner_classify", {}).get("operation") == "classify"
    ]
    assert classify
    drain = [task for task in classify if "until" in task]
    assert drain, "the MCH drain must be a bounded until loop over classification passes"
    for task in drain:
        assert task.get("failed_when") is not False


def test_decommission_result_reports_actual_delete_changes():
    """Decommission result changed state must come from delete tasks, not status alone."""
    main_text = (DECOMMISSION_TASKS / "main.yml").read_text()
    managed_text = (DECOMMISSION_TASKS / "delete_managed_clusters.yml").read_text()
    one_text = (DECOMMISSION_TASKS / "teardown_one_managed_cluster.yml").read_text()
    obs_text = (DECOMMISSION_TASKS / "delete_observability.yml").read_text()
    mch_text = (DECOMMISSION_TASKS / "delete_multiclusterhub.yml").read_text()

    assert "changed:" in main_text
    assert "_acm_mc_changed" in main_text
    assert "(_acm_mc_changed | default(false) | bool)" in main_text
    assert "_multiclusterhub_delete_results" not in main_text
    assert "_acm_mch_changed" in main_text
    assert "_acm_mch_would_change" in main_text

    assert "acm_uid_guarded_delete" in one_text
    assert "_acm_mc_changed" in managed_text
    assert "register: acm_switchover_mco_delete" in obs_text
    assert "acm_switchover_mco_delete.changed | default(false) | bool" in main_text
    assert "_multiclusterhub_delete_results" not in mch_text
    assert "_acm_mch_changed" in mch_text


def test_rbac_bootstrap_defaults_missing_execution_mode_to_dry_run_for_mutations():
    """Missing execution.mode must not trigger bootstrap mutations implicitly."""
    files = [
        ROLES_DIR / "rbac_bootstrap" / "tasks" / "main.yml",
        ROLES_DIR / "rbac_bootstrap" / "tasks" / "deploy_manifests.yml",
        ROLES_DIR / "rbac_bootstrap" / "tasks" / "generate_kubeconfigs.yml",
    ]

    for path in files:
        text = path.read_text()
        assert "default('') != 'dry_run'" not in text
        assert "default('') == 'dry_run'" not in text
        assert "default('dry_run')" in text, f"{path.name} must treat missing execution.mode as dry_run"


def test_run_ssar_records_failed_or_malformed_reviews_as_denied_permissions():
    """Failed SSAR calls and malformed API replies must fail closed in RBAC summaries."""
    text = (PREFLIGHT_TASKS / "run_ssar.yml").read_text()

    assert "result.failed | default(false)" in text
    assert "result.result is not defined" in text
    assert "result.result.status is not defined" in text
    assert "reason" in text


def test_collection_ssar_tasks_split_resource_subresources():
    """Kubernetes access reviews require resource and subresource fields to be separate."""
    for path in [
        PREFLIGHT_TASKS / "run_ssar.yml",
        ROLES_DIR / "rbac_bootstrap" / "tasks" / "validate_permission_target.yml",
    ]:
        text = path.read_text()
        assert "resource: \"{{ item.1.split('/')[0] }}\"" in text
        assert "subresource: \"{{ item.1.split('/')[1] | default(omit, true) }}\"" in text


def test_collection_rbac_validation_runs_ssars_in_dry_run():
    """Dry-run must still validate RBAC with non-mutating SSAR/SAR requests."""
    for path in [
        PREFLIGHT_TASKS / "validate_rbac.yml",
        PREFLIGHT_TASKS / "validate_rbac_hub.yml",
        DECOMMISSION_TASKS / "validate_rbac.yml",
    ]:
        text = path.read_text()
        assert "mode | default('dry_run') == 'dry_run'" not in text
        assert "mode | default('dry_run') != 'dry_run'" not in text

    for path in [
        PREFLIGHT_TASKS / "validate_rbac_hub.yml",
        DECOMMISSION_TASKS / "validate_rbac.yml",
    ]:
        assert "run_ssar" in path.read_text()


def test_fixture_playbook_runs_use_per_test_ansible_temp_dirs():
    """Integration fixtures must avoid shared /tmp ansible dirs across parallel test runs."""
    text = (TESTS_DIR / "conftest.py").read_text()

    assert '"/tmp/ansible-local"' not in text
    assert '"/tmp/ansible-remote"' not in text
    assert 'tmp_path / "ansible-local"' in text
    assert 'tmp_path / "ansible-remote"' in text


def test_checkpoint_fixture_seed_matches_runtime_checkpoint_contract():
    """Pre-seeded checkpoint fixtures must use the runtime checkpoint fields."""
    text = (TESTS_DIR / "conftest.py").read_text()

    assert '"phase": pre_completed_phases[-1]' in text
    assert '"created_at": "2026-01-01T00:00:00+00:00"' in text
    assert '"phase_status": "pass"' not in text


def test_activation_rediscovers_restore_facts_before_passive_selection():
    """Checkpoint resume can skip preflight, so activation strictly reads the destination hub itself."""
    discover_text = (ACTIVATION_TASKS / "discover_resources.yml").read_text()
    verify_text = (ACTIVATION_TASKS / "verify_passive_sync.yml").read_text()
    main_tasks = _load_yaml(ACTIVATION_TASKS / "main.yml")
    block_tasks = next(task["block"] for task in main_tasks if "block" in task)
    includes = [task.get("ansible.builtin.include_tasks", "") for task in block_tasks]

    assert "key: multiclusterhubs" in discover_text and "strict_read.yml" in discover_text
    assert "acm_activation_mch_info:" in discover_text
    assert "key: restores" in verify_text and "operation: passive_restore" in verify_text
    assert includes.index("discover_resources.yml") < includes.index("verify_passive_sync.yml")


def test_activation_uses_live_restore_facts_instead_of_preflight_restore_facts():
    """Activation must not select or mutate Restores from stale preflight variables or pre-seeded facts."""
    for path in [
        ACTIVATION_TASKS / "verify_passive_sync.yml",
        ACTIVATION_TASKS / "activate_restore.yml",
    ]:
        text = path.read_text()
        assert "strict_read.yml" in text
        for stale in ("acm_secondary_restore_info", "acm_secondary_restores_info", "acm_activation_restores_info"):
            assert stale not in text, f"{path.name} must not read {stale}"
    # The only pre-seed seam is the non-live override, honoured in dry_run and validate only.
    strict_read = (ACTIVATION_TASKS / "strict_read.yml").read_text()
    assert "in ['dry_run', 'validate']" in strict_read


def test_resumable_roles_use_phase_local_discovery_facts():
    """Checkpoint resumes must not depend on facts owned by skipped preflight."""
    expected_phase_facts = {
        PRIMARY_PREP_TASKS
        / "discover_resources.yml": [
            "acm_primary_prep_mch_info",
            "acm_primary_prep_backup_schedules_info",
        ],
        PRIMARY_PREP_TASKS
        / "pause_backups.yml": [
            "_acm_primary_prep_inputs.mch",
            "_acm_primary_prep_inputs.backup_schedules",
        ],
        ACTIVATION_TASKS / "discover_resources.yml": ["acm_activation_mch_info"],
        ACTIVATION_TASKS / "resolve_auto_import_support.yml": ["acm_activation_mch_info"],
        FINALIZATION_TASKS
        / "discover_resources.yml": [
            "acm_finalization_backup_schedules_info",
            "acm_finalization_mch_info",
            "acm_finalization_restores_info",
        ],
        FINALIZATION_TASKS / "cleanup_restores.yml": ["acm_finalization_restores_info"],
        FINALIZATION_TASKS
        / "enable_backups.yml": [
            "acm_finalization_backup_schedules_info",
            "acm_finalization_mch_info",
        ],
        FINALIZATION_TASKS
        / "repair_backup_schedule_collision.yml": [
            "acm_finalization_backup_schedules_info",
        ],
        FINALIZATION_TASKS / "verify_backups.yml": ["acm_finalization_backup_schedules_info"],
    }
    stale_preflight_facts = {
        "acm_primary_mch_info",
        "acm_primary_backup_schedules_info",
        "acm_secondary_mch_info",
        "acm_secondary_backup_schedules_info",
        "acm_secondary_restore_info",
        "acm_secondary_restores_info",
    }

    for path, expected_facts in expected_phase_facts.items():
        text = path.read_text()
        for expected_fact in expected_facts:
            assert expected_fact in text, f"{path.name} must use {expected_fact}"
        for stale_fact in stale_preflight_facts:
            assert stale_fact not in text, f"{path.name} must not read {stale_fact}"


def test_phase_local_facts_are_not_direct_register_targets():
    """Skipped discovery tasks must not overwrite pre-seeded phase-local facts."""
    phase_local_facts = [
        "acm_primary_prep_mch_info",
        "acm_primary_prep_backup_schedules_info",
        "acm_primary_compactor_info",
        "acm_activation_mch_info",
        "acm_finalization_backup_schedules_info",
        "acm_finalization_mch_info",
        "acm_finalization_restores_info",
    ]
    files = [
        PRIMARY_PREP_TASKS / "discover_resources.yml",
        ACTIVATION_TASKS / "discover_resources.yml",
        FINALIZATION_TASKS / "discover_resources.yml",
        FINALIZATION_TASKS / "enable_backups.yml",
        FINALIZATION_TASKS / "repair_backup_schedule_collision.yml",
    ]

    for path in files:
        text = path.read_text()
        for fact in phase_local_facts:
            assert f"register: {fact}" not in text, (
                f"{path.name} must register to a temporary variable and publish " f"{fact} only with guarded set_fact"
            )


def test_activation_requires_passive_restore_ready_before_mutation_tasks():
    """Passive readiness must be asserted before auto-import or Restore mutations run."""
    verify_text = (ACTIVATION_TASKS / "verify_passive_sync.yml").read_text()
    assert "operation: verify_passive_sync" in verify_text

    main_tasks = _load_yaml(ACTIVATION_TASKS / "main.yml")
    block_tasks = next(task["block"] for task in main_tasks if "block" in task)
    includes = [task.get("ansible.builtin.include_tasks", "") for task in block_tasks]

    assert includes.index("verify_passive_sync.yml") < includes.index("manage_auto_import.yml")
    assert includes.index("verify_passive_sync.yml") < includes.index("activate_restore.yml")


def test_restore_wait_has_no_benign_error_allow_list():
    """August section 5: the migration-evidence completion accepts no FinishedWithErrors allow-list;
    the method-specific phase rule lives in acm_migration_evidence."""
    text = (ACTIVATION_TASKS / "wait_for_restore.yml").read_text()
    poll = (ACTIVATION_TASKS / "poll_restore_completion.yml").read_text()
    assert "already available" not in text + poll
    assert "operation: completion_poll" in poll


def test_collection_mutation_tasks_default_missing_execution_mode_to_dry_run():
    """Missing execution.mode must not trigger live pause, import, or reset mutations."""
    files = [
        ARGOCD_TASKS / "pause.yml",
        ARGOCD_TASKS / "resume.yml",
        ACTIVATION_TASKS / "manage_auto_import.yml",
        ACTIVATION_TASKS / "apply_immediate_import.yml",
        ACTIVATION_TASKS / "clear_destination_auto_import.yml",
        FINALIZATION_TASKS / "reset_auto_import.yml",
        POST_ACTIVATION_TASKS / "verify_observability.yml",
        POST_ACTIVATION_TASKS / "cleanup_auto_import_annotations.yml",
        FINALIZATION_TASKS / "disable_old_hub_observability.yml",
        PRIMARY_PREP_TASKS / "manage_auto_import.yml",
    ]

    for path in files:
        text = path.read_text()
        assert "default('') != 'dry_run'" not in text
        assert "default('') == 'dry_run'" not in text
        assert "default('execute')" not in text, (
            f"{path.name} uses default('execute') which allows live mutations "
            f"when execution.mode is missing; must use default('dry_run')"
        )
        assert (
            "acm_switchover_execution.mode | default('dry_run')" in text
        ), f"{path.name} must guard live mutations with dry_run-safe default"


def test_post_identity_checkpoint_validation_defaults_to_execute():
    """Checkpoint data validation is read-only; defaulting to execute over-validates safely."""
    text = (PREFLIGHT_TASKS / "post_identity.yml").read_text()
    assert "default('execute') == 'execute'" in text
    assert "read-only validation assert" in text


def test_post_activation_main_skips_live_checks_in_dry_run():
    """Dry-run activation creates no Restore, so post_activation must not perform live waits/remediation."""
    text = (POST_ACTIVATION_TASKS / "main.yml").read_text()
    assert "reason: dry_run" in text
    assert "acm_switchover_execution.mode | default('dry_run') != 'dry_run'" in text


def test_argocd_resume_splits_checkpoint_path_facts():
    """Ansible evaluates set_fact values before assigning them, so dependent facts must be split."""
    playbook = _load_yaml(PLAYBOOKS_DIR / "argocd_resume.yml")
    pre_tasks = playbook[0].get("pre_tasks", [])
    path_fact_tasks = [
        task for task in pre_tasks if "_argocd_resume_checkpoint_path" in task.get("ansible.builtin.set_fact", {})
    ]
    abs_fact_tasks = [
        task for task in pre_tasks if "_argocd_resume_checkpoint_path_abs" in task.get("ansible.builtin.set_fact", {})
    ]

    assert path_fact_tasks
    assert abs_fact_tasks
    for task in pre_tasks:
        facts = task.get("ansible.builtin.set_fact", {})
        assert not (
            "_argocd_resume_checkpoint_path" in facts and "_argocd_resume_checkpoint_path_abs" in facts
        ), "checkpoint path and absolute path facts must be assigned in separate tasks"


def test_preflight_validate_rbac_fails_closed_on_argocd_401():
    """The shared hub RBAC task file must fail closed on HTTP 401 during Argo CD CRD discovery.

    401 indicates broken/expired credentials, not merely missing CRD read permission
    (which is 403). Silently deferring 401 to RBAC validation would hide auth problems
    and potentially produce misleading "missing permissions" results. This mirrors the
    Python CLI behavior in preflight_coordinator.py. Since the hub-loop refactor
    (Thermos PR 39 / R2-H3), both hubs run the same shared fail-closed tasks, driven
    by the _rbac_hub_validations table in validate_rbac.yml.
    """
    hub_tasks = _load_yaml(PREFLIGHT_TASKS / "validate_rbac_hub.yml")
    main_tasks = _load_yaml(PREFLIGHT_TASKS / "validate_rbac.yml")

    loop_task = next(t for t in main_tasks if t.get("ansible.builtin.include_tasks") == "validate_rbac_hub.yml")
    assert loop_task["loop"] == "{{ _rbac_hub_validations }}"
    table_task = next(t for t in main_tasks if "_rbac_hub_validations" in t.get("ansible.builtin.set_fact", {}))
    hubs = [entry["hub"] for entry in table_task["ansible.builtin.set_fact"]["_rbac_hub_validations"]]
    assert hubs == ["primary", "secondary"], "the 401 fail-closed path must cover both hubs via the hub table"

    fail_tasks = [t for t in hub_tasks if "ansible.builtin.fail" in t]
    auth_fail_tasks = [
        t
        for t in fail_tasks
        if "authorization denied" in t.get("ansible.builtin.fail", {}).get("msg", "").lower()
        or "401" in t.get("ansible.builtin.fail", {}).get("msg", "")
    ]
    assert auth_fail_tasks, "validate_rbac_hub.yml must have a fail-closed task for 401/unauthorized"
    for task in auth_fail_tasks:
        assert (
            "{{ rbac_hub.hub }}" in task["ansible.builtin.fail"]["msg"]
        ), "401 fail-closed message must name the hub being validated"
        when = _when_text(task).lower()
        assert ".msg" in when, "401 fail-closed task must inspect the CRD discovery error message"
        assert (
            "'401'" in when and "unauthorized" in when
        ), "401 fail-closed task must be gated on 401/unauthorized discovery errors"

    unexpected_fail_tasks = [
        t for t in fail_tasks if "unable to inspect" in t.get("ansible.builtin.fail", {}).get("msg", "").lower()
    ]
    assert unexpected_fail_tasks, "validate_rbac_hub.yml must fail on unexpected CRD discovery errors"
    for task in unexpected_fail_tasks:
        assert "{{ rbac_hub.hub }}" in task["ansible.builtin.fail"]["msg"]
        when = _when_text(task)
        assert (
            "'401' not in" not in when
        ), "Unexpected-error fail task must not exclude 401 — the dedicated 401 task handles it"
        assert (
            "'unauthorized' not in" not in when
        ), "Unexpected-error fail task must not exclude unauthorized — the dedicated 401 task handles it"
        assert "'403' not in" in when, "Unexpected-error fail task must still exclude 403 (deferred to RBAC validation)"

    for task in auth_fail_tasks + unexpected_fail_tasks:
        when = _when_text(task)
        assert ".failed" not in when, (
            "Error detection must use .msg presence, not .failed — "
            "failed_when: false on k8s_info overrides .failed to False"
        )

    for task in unexpected_fail_tasks:
        when = _when_text(task)
        assert ".msg" in when, (
            "Unexpected-error fail task must gate on .msg presence " "since failed_when: false overrides .failed"
        )

    auth_indices = [i for i, t in enumerate(hub_tasks) if t in auth_fail_tasks]
    unexpected_indices = [i for i, t in enumerate(hub_tasks) if t in unexpected_fail_tasks]
    assert auth_indices and unexpected_indices
    assert auth_indices[0] < unexpected_indices[0], "401 fail task must precede the unexpected-error fail task"


def test_primary_prep_discovery_refreshes_mch_and_schedules_in_execute_mode():
    """#454: execute mode must ignore pre-seeded MCH and BackupSchedule facts."""
    discover_tasks = _load_yaml(PRIMARY_PREP_TASKS / "discover_resources.yml")
    mch_read = next(
        task for task in discover_tasks if task.get("kubernetes.core.k8s_info", {}).get("kind") == "MultiClusterHub"
    )
    bs_read = next(
        task for task in discover_tasks if task.get("kubernetes.core.k8s_info", {}).get("kind") == "BackupSchedule"
    )
    compactor_read = next(
        task for task in discover_tasks if task.get("kubernetes.core.k8s_info", {}).get("kind") == "StatefulSet"
    )
    for task in (mch_read, bs_read, compactor_read):
        when = _when_text(task)
        assert "acm_switchover_execution.mode | default('dry_run') == 'execute'" in when

    # #517: the entry's reads are attested for its attempt, and the planner takes the attested lists.
    attest = discover_tasks[-1]["tomazb.acm_switchover.checkpoint_phase"]
    assert attest["primary_prep_proof"] == "discovered"
    assert "_acm_primary_prep_mch_live_info" in attest["mch_live"]
    assert "_acm_primary_prep_backup_schedules_live_info" in attest["backup_schedules_live"]

    pause_tasks = _load_yaml(PRIMARY_PREP_TASKS / "pause_backups.yml")
    assert pause_tasks[0]["tomazb.acm_switchover.checkpoint_phase"]["primary_prep_proof"] == "inputs"
    planner = next(task for task in pause_tasks if "tomazb.acm_switchover.acm_backup_schedule" in task)
    assert planner["tomazb.acm_switchover.acm_backup_schedule"]["schedules"] == (
        "{{ _acm_primary_prep_inputs.backup_schedules.resources }}"
    )
