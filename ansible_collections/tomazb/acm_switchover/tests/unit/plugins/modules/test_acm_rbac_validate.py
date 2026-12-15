"""Tests for the acm_rbac_validate collection module."""

import ast
import json
from pathlib import Path

import pytest
import yaml
from ansible.module_utils import basic
from ansible.module_utils.basic import AnsibleModule as RealAnsibleModule
from jinja2 import Environment

import ansible_collections.tomazb.acm_switchover.plugins.modules.acm_rbac_validate as acm_rbac_validate_module
from ansible_collections.tomazb.acm_switchover.plugins.module_utils.constants import (
    ACM_NAMESPACE,
    APPS,
    CSV_API_GROUP,
    CSV_PLURAL,
    MANAGED_CLUSTER_AGENT_NAMESPACE,
)
from ansible_collections.tomazb.acm_switchover.plugins.modules.acm_rbac_validate import (
    expand_rbac_requirements,
    main,
    summarize_rbac_results,
)

RUN_SSAR_TASK = Path(__file__).resolve().parents[4] / "roles" / "preflight" / "tasks" / "run_ssar.yml"

#: Stand-in for the raw SelfSubjectAccessReview request/response body. Denial reporting must
#: surface the review's ``reason`` only, so this sentinel must not reach any operator output.
_RAW_SSAR_BODY_SENTINEL = "evaluation-error: raw ssar response body must not be reported"


class ModuleExit(Exception):
    def __init__(self, results):
        super().__init__("module exited")
        self.results = results


class ModuleFail(Exception):
    def __init__(self, results):
        super().__init__("module failed")
        self.results = results


def _render_denied_permissions_from_run_ssar(results):
    tasks = yaml.safe_load(RUN_SSAR_TASK.read_text(encoding="utf-8"))
    collect_task = next(task for task in tasks if task.get("name") == "Collect denied permissions")
    template = collect_task["ansible.builtin.set_fact"]["_rbac_denied_permissions"]
    rendered = Environment().from_string(template).render(_ssar_results={"results": results})
    return ast.literal_eval(rendered)


def test_manage_mode_adds_application_patch_permission():
    permissions = expand_rbac_requirements(
        role="operator",
        include_decommission=False,
        skip_observability=False,
        argocd_mode="manage",
        argocd_install_type="operator",
    )
    assert ("argoproj.io", "applications", "patch", None) in permissions


def test_check_mode_adds_argocd_read_permissions_only():
    permissions = expand_rbac_requirements(
        role="operator",
        include_decommission=False,
        skip_observability=False,
        argocd_mode="check",
        argocd_install_type="operator",
    )

    assert ("argoproj.io", "applications", "get", None) in permissions
    assert ("argoproj.io", "applications", "list", None) in permissions
    assert ("argoproj.io", "argocds", "get", None) in permissions
    assert ("argoproj.io", "argocds", "list", None) in permissions
    assert (
        "apiextensions.k8s.io",
        "customresourcedefinitions",
        "get",
        None,
    ) in permissions
    assert ("argoproj.io", "applications", "patch", None) not in permissions


def test_argocd_none_install_type_skips_all_argocd_permissions():
    permissions = expand_rbac_requirements(
        role="operator",
        include_decommission=False,
        skip_observability=False,
        argocd_mode="check",
        argocd_install_type="none",
    )

    assert ("argoproj.io", "applications", "get", None) not in permissions
    assert ("argoproj.io", "applications", "list", None) not in permissions
    assert ("argoproj.io", "argocds", "get", None) not in permissions
    assert (
        "apiextensions.k8s.io",
        "customresourcedefinitions",
        "get",
        None,
    ) not in permissions


def test_decommission_adds_delete_permissions():
    permissions = expand_rbac_requirements(
        role="operator",
        include_decommission=True,
        include_old_hub_finalization=False,
        skip_observability=True,
        argocd_mode="none",
        argocd_install_type="unknown",
    )
    assert (
        "cluster.open-cluster-management.io",
        "managedclusters",
        "delete",
        None,
    ) in permissions


def test_decommission_skips_mco_delete_permission_when_observability_absent():
    permissions = expand_rbac_requirements(
        role="operator",
        include_decommission=True,
        include_old_hub_finalization=False,
        skip_observability=True,
        argocd_mode="none",
        argocd_install_type="unknown",
    )

    assert (
        "observability.open-cluster-management.io",
        "multiclusterobservabilities",
        "delete",
        None,
    ) not in permissions


def test_old_hub_finalization_adds_mco_delete_permission():
    permissions = expand_rbac_requirements(
        role="operator",
        include_decommission=False,
        include_old_hub_finalization=True,
        skip_observability=False,
        argocd_mode="none",
        argocd_install_type="unknown",
    )

    assert (
        "observability.open-cluster-management.io",
        "multiclusterobservabilities",
        "delete",
        None,
    ) in permissions


def test_decommission_and_old_hub_finalization_do_not_duplicate_mco_delete_permission():
    permissions = expand_rbac_requirements(
        role="operator",
        include_decommission=True,
        include_old_hub_finalization=True,
        skip_observability=False,
        argocd_mode="none",
        argocd_install_type="unknown",
    )

    assert (
        permissions.count(
            (
                "observability.open-cluster-management.io",
                "multiclusterobservabilities",
                "delete",
                None,
            )
        )
        == 1
    )


def test_verified_observability_absence_skips_old_hub_mco_delete_permission():
    permissions = expand_rbac_requirements(
        role="operator",
        include_decommission=False,
        include_old_hub_finalization=True,
        skip_observability=True,
        argocd_mode="none",
        argocd_install_type="unknown",
    )

    assert (
        "observability.open-cluster-management.io",
        "multiclusterobservabilities",
        "delete",
        None,
    ) not in permissions


@pytest.mark.parametrize("role", ["operator", "validator"])
def test_hub_validation_requires_namespace_list_for_preflight_discovery(role):
    permissions = expand_rbac_requirements(
        role=role,
        include_decommission=False,
        include_old_hub_finalization=False,
        skip_observability=False,
        argocd_mode="none",
        argocd_install_type="unknown",
    )

    assert ("", "namespaces", "get", None) in permissions
    assert ("", "namespaces", "list", None) in permissions


def test_decommission_only_excludes_switchover_permissions():
    permissions = expand_rbac_requirements(
        role="operator",
        include_decommission=True,
        include_old_hub_finalization=False,
        skip_observability=True,
        argocd_mode="none",
        argocd_install_type="unknown",
        decommission_only=True,
    )

    assert (
        "cluster.open-cluster-management.io",
        "managedclusters",
        "delete",
        None,
    ) in permissions
    assert (
        "cluster.open-cluster-management.io",
        "managedclusters",
        "patch",
        None,
    ) not in permissions
    assert (
        "cluster.open-cluster-management.io",
        "backupschedules",
        "get",
        "open-cluster-management-backup",
    ) not in permissions
    assert (
        "operator.open-cluster-management.io",
        "multiclusterhubs",
        "delete",
        None,
    ) in permissions
    assert (
        "operator.open-cluster-management.io",
        "multiclusterhubs",
        "delete",
        "open-cluster-management",
    ) not in permissions
    assert (
        "hive.openshift.io",
        "clusterdeployments",
        "list",
        None,
    ) in permissions
    assert (
        "hive.openshift.io",
        "clusterdeployments",
        "get",
        None,
    ) not in permissions


def test_summary_reports_failure_when_permission_missing():
    summary = summarize_rbac_results(
        hub="primary",
        denied_permissions=[
            {
                "permission": "patch argoproj.io/applications",
                "scope": "cluster",
                "reason": "Forbidden",
            }
        ],
    )
    assert summary["passed"] is False
    assert any(item["id"] == "preflight-rbac-primary" for item in summary["results"])
    assert summary["critical_failures"] == 1


def test_summary_counts_each_denied_permission_as_critical_failure():
    summary = summarize_rbac_results(
        hub="primary",
        denied_permissions=[
            {
                "permission": "patch argoproj.io/applications",
                "scope": "cluster",
                "reason": "Forbidden",
            },
            {
                "permission": "delete operator.open-cluster-management.io/multiclusterhubs",
                "scope": "cluster",
            },
        ],
    )

    assert summary["passed"] is False
    assert summary["critical_failures"] == 2


def test_summary_accepts_workflow_specific_metadata():
    summary = summarize_rbac_results(
        hub="primary",
        denied_permissions=[
            {
                "api_group": "operator.open-cluster-management.io",
                "resource": "multiclusterhubs",
                "verb": "delete",
                "namespace": None,
                "reason": "Forbidden",
            }
        ],
        result_id="rbac-bootstrap-primary",
        failure_message="RBAC bootstrap cannot verify required permissions on primary hub",
        success_message="RBAC bootstrap permissions validated on primary hub",
        recommended_action="Run rbac_bootstrap with an account that can grant the documented role",
    )

    result = summary["results"][0]
    assert result["id"] == "rbac-bootstrap-primary"
    assert result["message"] == "RBAC bootstrap cannot verify required permissions on primary hub"
    assert result["recommended_action"] == "Run rbac_bootstrap with an account that can grant the documented role"


def test_summary_reports_pass_when_all_permissions_allowed():
    summary = summarize_rbac_results(hub="secondary", denied_permissions=[])
    assert summary["passed"] is True
    assert summary["critical_failures"] == 0
    assert summary["results"][0]["status"] == "pass"


def test_main_fails_closed_when_denied_permissions_present(monkeypatch):
    captured = {}
    denied_permissions = [
        {
            "api_group": "argoproj.io",
            "resource": "applications",
            "verb": "patch",
            "namespace": None,
            "reason": "Forbidden",
        }
    ]

    class FakeModule:
        def __init__(self, *args, **kwargs):
            self.params = {
                "hub": "primary",
                "role": "operator",
                "include_decommission": False,
                "include_old_hub_finalization": False,
                "decommission_only": False,
                "scope": "hub",
                "skip_observability": False,
                "argocd_mode": "none",
                "argocd_install_type": "unknown",
                "denied_permissions": denied_permissions,
                "result_id": None,
                "failure_message": None,
                "success_message": None,
                "recommended_action": None,
            }
            self.check_mode = False

        def exit_json(self, **kwargs):
            captured["exit"] = kwargs

        def fail_json(self, **kwargs):
            raise AssertionError(f"unexpected fail_json: {kwargs}")

    monkeypatch.setattr(acm_rbac_validate_module, "AnsibleModule", FakeModule)

    main()

    assert captured["exit"]["changed"] is False
    assert captured["exit"]["passed"] is False
    assert captured["exit"]["critical_failures"] == 1
    assert captured["exit"]["results"][0]["status"] == "fail"
    assert captured["exit"]["results"][0]["details"]["denied_permissions"] == denied_permissions


def test_main_check_mode_returns_validation_without_change(monkeypatch):
    captured = {}
    expected_permissions = [("argoproj.io", "applications", "get", None)]
    expanded = {}

    def fake_expand_rbac_requirements(**kwargs):
        expanded["kwargs"] = kwargs
        return expected_permissions

    class FakeModule:
        def __init__(self, *args, **kwargs):
            assert kwargs["supports_check_mode"] is True
            self.params = {
                "hub": "primary",
                "role": "operator",
                "include_decommission": False,
                "include_old_hub_finalization": False,
                "decommission_only": False,
                "scope": "hub",
                "skip_observability": False,
                "argocd_mode": "none",
                "argocd_install_type": "unknown",
                "denied_permissions": [],
                "result_id": None,
                "failure_message": None,
                "success_message": None,
                "recommended_action": None,
            }
            self.check_mode = True

        def exit_json(self, **kwargs):
            captured["exit"] = kwargs

        def fail_json(self, **kwargs):
            raise AssertionError(f"unexpected fail_json: {kwargs}")

    monkeypatch.setattr(acm_rbac_validate_module, "AnsibleModule", FakeModule)
    monkeypatch.setattr(
        acm_rbac_validate_module,
        "expand_rbac_requirements",
        fake_expand_rbac_requirements,
    )

    main()

    assert expanded["kwargs"] == {
        "role": "operator",
        "include_decommission": False,
        "include_old_hub_finalization": False,
        "skip_observability": False,
        "argocd_mode": "none",
        "argocd_install_type": "unknown",
        "decommission_only": False,
        "scope": "hub",
        "include_import_secret_read": False,
        "managed_cluster_namespaces": None,
    }
    assert captured["exit"]["changed"] is False
    assert captured["exit"]["permissions"] == expected_permissions
    assert captured["exit"]["passed"] is True


def test_main_requires_hub_argument_at_module_boundary(monkeypatch):
    class CapturingAnsibleModule(RealAnsibleModule):
        def exit_json(self, **kwargs):
            raise ModuleExit(kwargs)

        def fail_json(self, **kwargs):
            raise ModuleFail(kwargs)

    monkeypatch.setattr(acm_rbac_validate_module, "AnsibleModule", CapturingAnsibleModule)
    monkeypatch.setattr(basic, "_ANSIBLE_ARGS", json.dumps({"ANSIBLE_MODULE_ARGS": {}}).encode("utf-8"))
    if hasattr(basic, "_ANSIBLE_PROFILE"):
        monkeypatch.setattr(basic, "_ANSIBLE_PROFILE", "legacy")

    with pytest.raises(ModuleFail) as excinfo:
        main()

    assert excinfo.value.results["msg"] == "missing required arguments: hub"


def test_statefulset_scale_permission_uses_ssar_subresource_split_contract(monkeypatch, capsys):
    # Python module preserves the slash-form; the resource/subresource split occurs in roles/preflight/tasks/run_ssar.yml
    monkeypatch.setattr(
        basic,
        "_ANSIBLE_ARGS",
        json.dumps(
            {
                "ANSIBLE_MODULE_ARGS": {
                    "hub": "primary",
                    "role": "operator",
                    "denied_permissions": [
                        {
                            "api_group": "apps",
                            "resource": "statefulsets/scale",
                            "verb": "patch",
                            "namespace": "open-cluster-management-observability",
                            "reason": "Forbidden",
                        }
                    ],
                }
            }
        ).encode("utf-8"),
    )
    if hasattr(basic, "_ANSIBLE_PROFILE"):
        monkeypatch.setattr(basic, "_ANSIBLE_PROFILE", "legacy")
    monkeypatch.setattr(acm_rbac_validate_module, "AnsibleModule", RealAnsibleModule)

    with pytest.raises(SystemExit) as excinfo:
        main()

    result = json.loads(capsys.readouterr().out)

    assert excinfo.value.code == 0
    assert result.get("failed") is not True
    assert result["results"][0]["details"]["denied_permissions"][0]["resource"] == "statefulsets/scale"
    assert [
        "apps",
        "statefulsets/scale",
        "patch",
        "open-cluster-management-observability",
    ] in result["permissions"]


def test_run_ssar_api_failures_are_recorded_and_fail_closed():
    # acm_rbac_validate.py does not call the Kubernetes SSAR API directly.
    # The actual fail-closed translation from a failed SSAR call into denied_permissions
    # happens in roles/preflight/tasks/run_ssar.yml, so render that template here.
    denied_permissions = _render_denied_permissions_from_run_ssar(
        [
            {
                "failed": True,
                "msg": "authorization API unavailable",
                "item": [
                    "apps",
                    "statefulsets/scale",
                    "patch",
                    "open-cluster-management-observability",
                ],
            }
        ]
    )

    expected_denied_permissions = [
        {
            "api_group": "apps",
            "resource": "statefulsets/scale",
            "verb": "patch",
            "namespace": "open-cluster-management-observability",
            "reason": "authorization API unavailable",
        }
    ]

    assert denied_permissions == expected_denied_permissions

    summary = summarize_rbac_results(hub="primary", denied_permissions=denied_permissions)

    assert summary["passed"] is False
    assert summary["critical_failures"] == 1
    assert summary["results"][0]["details"]["denied_permissions"] == expected_denied_permissions


def test_main_maps_invalid_role_combination_to_fail_json(monkeypatch):
    captured = {}

    class FakeModule:
        def __init__(self, *args, **kwargs):
            self.params = {
                "hub": "primary",
                "role": "validator",
                "include_decommission": True,
                "include_old_hub_finalization": False,
                "decommission_only": False,
                "scope": "hub",
                "skip_observability": False,
                "argocd_mode": "none",
                "argocd_install_type": "unknown",
                "denied_permissions": [],
            }

        def exit_json(self, **kwargs):
            raise AssertionError(f"unexpected exit_json: {kwargs}")

        def fail_json(self, **kwargs):
            captured["fail"] = kwargs

    monkeypatch.setattr(
        "ansible_collections.tomazb.acm_switchover.plugins.modules.acm_rbac_validate.AnsibleModule",
        FakeModule,
    )

    main()

    assert captured["fail"] == {"msg": "include_decommission is only valid for the operator role"}


def test_validator_role_has_readonly_managedcluster_permission():
    """Validator role should only have get/list, not patch on managedclusters."""
    permissions = expand_rbac_requirements(
        role="validator",
        include_decommission=False,
        include_old_hub_finalization=False,
        skip_observability=False,
        argocd_mode="none",
        argocd_install_type="unknown",
    )
    # Validator should NOT have patch on managedclusters
    assert (
        "cluster.open-cluster-management.io",
        "managedclusters",
        "patch",
        None,
    ) not in permissions
    # Validator should have get/list on managedclusters
    assert (
        "cluster.open-cluster-management.io",
        "managedclusters",
        "get",
        None,
    ) in permissions
    assert (
        "cluster.open-cluster-management.io",
        "managedclusters",
        "list",
        None,
    ) in permissions


def test_hub_validation_surface_excludes_managed_cluster_namespace_permissions():
    permissions = expand_rbac_requirements(
        role="operator",
        include_decommission=False,
        skip_observability=False,
        argocd_mode="none",
        argocd_install_type="unknown",
    )

    managed_cluster_perms = [p for p in permissions if p[3] == "open-cluster-management-agent"]
    assert managed_cluster_perms == []


def test_managed_cluster_validation_scope_includes_agent_namespace_permissions():
    permissions = expand_rbac_requirements(
        role="operator",
        include_decommission=False,
        skip_observability=False,
        argocd_mode="none",
        argocd_install_type="unknown",
        scope="managed_cluster",
    )

    assert (
        "",
        "secrets",
        "create",
        "open-cluster-management-agent",
    ) in permissions
    assert (
        "apps",
        "deployments",
        "patch",
        "open-cluster-management-agent",
    ) in permissions
    assert (
        "cluster.open-cluster-management.io",
        "backupschedules",
        "get",
        "open-cluster-management-backup",
    ) not in permissions


@pytest.mark.parametrize("role", ["operator", "validator"])
def test_managed_cluster_scope_includes_agent_namespace_read(role):
    """Preflight reads the agent Namespace before the reviews; both roles need that read (#433)."""
    permissions = expand_rbac_requirements(
        role=role,
        include_decommission=False,
        skip_observability=False,
        argocd_mode="none",
        argocd_install_type="unknown",
        scope="managed_cluster",
    )

    assert ("", "namespaces", "get", "open-cluster-management-agent") in permissions


def test_validator_managed_cluster_scope_is_read_only():
    permissions = expand_rbac_requirements(
        role="validator",
        include_decommission=False,
        skip_observability=False,
        argocd_mode="none",
        argocd_install_type="unknown",
        scope="managed_cluster",
    )

    assert (
        "",
        "secrets",
        "get",
        "open-cluster-management-agent",
    ) in permissions
    assert (
        "",
        "secrets",
        "create",
        "open-cluster-management-agent",
    ) not in permissions
    assert (
        "apps",
        "deployments",
        "patch",
        "open-cluster-management-agent",
    ) not in permissions


def test_validator_role_no_write_on_backupschedules():
    """Validator role should not have create/patch/delete on backupschedules."""
    permissions = expand_rbac_requirements(
        role="validator",
        include_decommission=False,
        skip_observability=False,
        argocd_mode="none",
        argocd_install_type="unknown",
    )
    # Filter to backup namespace permissions
    backup_perms = [p for p in permissions if p[3] == "open-cluster-management-backup" and p[1] == "backupschedules"]
    # Should only have get/list, no write operations
    verbs = {p[2] for p in backup_perms}
    assert verbs == {"get", "list"}
    assert "create" not in verbs
    assert "patch" not in verbs
    assert "delete" not in verbs


def test_validator_role_rejects_decommission_permissions():
    with pytest.raises(ValueError, match="include_decommission"):
        expand_rbac_requirements(
            role="validator",
            include_decommission=True,
            skip_observability=False,
            argocd_mode="none",
            argocd_install_type="unknown",
        )


@pytest.mark.parametrize("argocd_install_type", ["none", "vanilla", "operator", "unknown"])
def test_validator_role_rejects_argocd_manage_permissions(argocd_install_type):
    with pytest.raises(ValueError, match="validator.*manage"):
        expand_rbac_requirements(
            role="validator",
            include_decommission=False,
            skip_observability=False,
            argocd_mode="manage",
            argocd_install_type=argocd_install_type,
        )


def test_main_maps_validator_argocd_manage_to_failed_module_output(monkeypatch, capsys):
    monkeypatch.setattr(
        basic,
        "_ANSIBLE_ARGS",
        json.dumps(
            {
                "ANSIBLE_MODULE_ARGS": {
                    "hub": "primary",
                    "role": "validator",
                    "argocd_mode": "manage",
                    "argocd_install_type": "operator",
                }
            }
        ).encode("utf-8"),
    )
    if hasattr(basic, "_ANSIBLE_PROFILE"):
        monkeypatch.setattr(basic, "_ANSIBLE_PROFILE", "legacy")
    monkeypatch.setattr(acm_rbac_validate_module, "AnsibleModule", RealAnsibleModule)

    with pytest.raises(SystemExit):
        main()

    output = capsys.readouterr().out
    result = json.loads(output)

    assert result["failed"] is True
    assert result["msg"] == "validator role cannot use argocd_mode=manage"


def test_operator_role_has_patch_on_managedclusters():
    """Operator role should have patch on managedclusters for activation."""
    permissions = expand_rbac_requirements(
        role="operator",
        include_decommission=False,
        skip_observability=False,
        argocd_mode="none",
        argocd_install_type="unknown",
    )
    assert (
        "cluster.open-cluster-management.io",
        "managedclusters",
        "patch",
        None,
    ) in permissions


def test_operator_role_has_write_on_backupschedules():
    """Operator role should have write permissions on backupschedules."""
    permissions = expand_rbac_requirements(
        role="operator",
        include_decommission=False,
        skip_observability=False,
        argocd_mode="none",
        argocd_install_type="unknown",
    )
    # Filter to backup namespace permissions
    backup_perms = [p for p in permissions if p[3] == "open-cluster-management-backup" and p[1] == "backupschedules"]
    verbs = {p[2] for p in backup_perms}
    assert "create" in verbs
    assert "patch" in verbs
    assert "delete" in verbs


def test_operator_managed_cluster_secret_permissions_patch_without_delete():
    """Operator remediation should patch or create bootstrap secrets, not delete them."""
    permissions = expand_rbac_requirements(
        role="operator",
        include_decommission=False,
        skip_observability=False,
        argocd_mode="none",
        argocd_install_type="unknown",
        scope="managed_cluster",
    )
    secret_perms = [p for p in permissions if p[3] == MANAGED_CLUSTER_AGENT_NAMESPACE and p[1] == "secrets"]
    verbs = {p[2] for p in secret_perms}

    assert "get" in verbs
    assert "create" in verbs
    assert "patch" in verbs
    assert "delete" not in verbs


def test_decommission_only_requires_mco_named_get_when_observability_present():
    """The standalone decommission expansion must carry the MCO named GET.

    ``roles/decommission/tasks/validate_rbac.yml:2-9`` calls this module with
    ``decommission_only: true`` and ``skip_observability`` derived from
    ``acm_switchover_decommission_effective_has_observability``. When observability IS
    present that flag is false, and this is the exact expansion the role's
    SelfSubjectAccessReview sweep issues. Without ``get`` in
    ``DECOMMISSION_CLUSTER_PERMISSIONS`` the sweep never asks for the strict named read the
    standalone MCO teardown performs, and the missing grant goes undetected until the live
    API call fails.

    The pre-existing ``decommission_only`` case only covers ``skip_observability=True``,
    which drops every observability entry, so it cannot see this.
    """
    permissions = expand_rbac_requirements(
        role="operator",
        include_decommission=True,
        include_old_hub_finalization=False,
        skip_observability=False,
        argocd_mode="none",
        argocd_install_type="unknown",
        decommission_only=True,
    )

    assert (
        "observability.open-cluster-management.io",
        "multiclusterobservabilities",
        "get",
        None,
    ) in permissions
    assert (
        "observability.open-cluster-management.io",
        "multiclusterobservabilities",
        "delete",
        None,
    ) in permissions


def test_decommission_only_drops_mco_named_get_when_observability_absent():
    """Verified observability absence must drop the named GET with the rest of the MCO surface.

    Pins that the new grant is gated by the same ``skip_observability`` guard as MCO
    ``list``/``delete``, so an observability-free hub is not asked for a permission it has
    no reason to hold.
    """
    permissions = expand_rbac_requirements(
        role="operator",
        include_decommission=True,
        include_old_hub_finalization=False,
        skip_observability=True,
        argocd_mode="none",
        argocd_install_type="unknown",
        decommission_only=True,
    )

    assert (
        "observability.open-cluster-management.io",
        "multiclusterobservabilities",
        "get",
        None,
    ) not in permissions


def test_denied_mco_named_get_fails_decommission_rbac_closed_with_sanitized_output(monkeypatch):
    """A denied MCO named GET must fail the decommission RBAC gate, without leaking the API body.

    Mirrors the Python-side negative-authorization test on the collection lane. The denial is
    built by rendering the REAL ``roles/preflight/tasks/run_ssar.yml`` template over an SSAR
    response, so this tracks the shipped translation rather than a snapshot of it, and is then
    handed to ``main()`` the way ``roles/decommission/tasks/validate_rbac.yml:23-31`` hands it.

    "Before any DELETE" is structural in this lane: ``roles/decommission/tasks/main.yml``
    includes ``validate_rbac.yml`` at :57 and only reaches ``delete_observability.yml`` at
    :119, gated by the ``Fail when RBAC permissions are missing for decommission`` task at
    ``validate_rbac.yml:34-38``, which fires on exactly the ``passed: false`` asserted here.
    """
    denied_permissions = _render_denied_permissions_from_run_ssar(
        [
            {
                "item": [
                    "observability.open-cluster-management.io",
                    "multiclusterobservabilities",
                    "get",
                    None,
                ],
                "result": {
                    # The raw request/response body the SSAR call carries. Only the review's
                    # `reason` may be reported; none of this may reach the operator output.
                    "spec": {"resourceAttributes": {"note": _RAW_SSAR_BODY_SENTINEL}},
                    "status": {
                        "allowed": False,
                        "reason": "Permission denied",
                        "evaluationError": _RAW_SSAR_BODY_SENTINEL,
                    },
                },
            }
        ]
    )

    assert denied_permissions == [
        {
            "api_group": "observability.open-cluster-management.io",
            "resource": "multiclusterobservabilities",
            "verb": "get",
            "namespace": None,
            "reason": "Permission denied",
        }
    ]

    captured = {}

    class FakeModule:
        def __init__(self, *args, **kwargs):
            self.params = {
                "hub": "primary",
                "role": "operator",
                "include_decommission": True,
                "include_old_hub_finalization": False,
                "decommission_only": True,
                "scope": "hub",
                "skip_observability": False,
                "argocd_mode": "none",
                "argocd_install_type": "vanilla",
                "denied_permissions": denied_permissions,
                "result_id": None,
                "failure_message": None,
                "success_message": None,
                "recommended_action": None,
            }
            self.check_mode = False

        def exit_json(self, **kwargs):
            captured["exit"] = kwargs

        def fail_json(self, **kwargs):
            raise AssertionError(f"unexpected fail_json: {kwargs}")

    monkeypatch.setattr(acm_rbac_validate_module, "AnsibleModule", FakeModule)

    main()

    exit_result = captured["exit"]

    # The permission the sweep denied is one the standalone expansion actually asks for.
    # `main()` hands `exit_json` the expansion as-is, so these are the raw tuples; a real
    # AnsibleModule would JSON-encode them into lists on the wire.
    assert (
        "observability.open-cluster-management.io",
        "multiclusterobservabilities",
        "get",
        None,
    ) in exit_result["permissions"]

    # Fail closed: the role's `Fail when RBAC permissions are missing for decommission` task
    # keys off `passed`, so the teardown never reaches its delete tasks.
    assert exit_result["passed"] is False
    assert exit_result["critical_failures"] == 1
    assert exit_result["results"][0]["status"] == "fail"
    assert exit_result["results"][0]["severity"] == "critical"
    assert exit_result["results"][0]["details"]["denied_permissions"] == denied_permissions

    # Sanitized: the resource and verb are named, the raw SSAR body is not reported.
    rendered = json.dumps(exit_result, default=str)
    assert "multiclusterobservabilities" in rendered
    assert _RAW_SSAR_BODY_SENTINEL not in rendered


MEASURED_ACM_DECOMMISSION_READS = [
    (CSV_API_GROUP, CSV_PLURAL, "get", ACM_NAMESPACE),
    (CSV_API_GROUP, CSV_PLURAL, "list", ACM_NAMESPACE),
    (APPS, "deployments", "get", ACM_NAMESPACE),
    (APPS, "replicasets", "get", ACM_NAMESPACE),
]


def test_decommission_namespace_table_requires_the_measured_acm_reads():
    """The ACM-namespace decommission table mirrors the Python table entry for entry.

    Same order as ``lib/rbac_validator.py`` so the parity suites can compare the expanded
    lists, not just their sets.
    """
    assert acm_rbac_validate_module.DECOMMISSION_NAMESPACE_PERMISSIONS[ACM_NAMESPACE] == [
        ("", "pods", ["get", "list"]),
        (CSV_API_GROUP, CSV_PLURAL, ["get", "list"]),
        (APPS, "deployments", ["get"]),
        (APPS, "replicasets", ["get"]),
    ]


def test_decommission_cluster_table_requires_multiclusterhub_named_get():
    """The standalone teardown reads the MultiClusterHub by name before and after deleting it."""
    mch_entry = next(
        entry for entry in acm_rbac_validate_module.DECOMMISSION_CLUSTER_PERMISSIONS if entry[1] == "multiclusterhubs"
    )

    assert mch_entry == (
        "operator.open-cluster-management.io",
        "multiclusterhubs",
        ["get", "list", "delete"],
    )


@pytest.mark.parametrize("permission", MEASURED_ACM_DECOMMISSION_READS)
def test_decommission_only_requires_the_measured_acm_reads(permission):
    """The standalone decommission sweep must ask for every measured ACM-namespace read."""
    permissions = expand_rbac_requirements(
        role="operator",
        include_decommission=True,
        include_old_hub_finalization=False,
        skip_observability=True,
        argocd_mode="none",
        argocd_install_type="unknown",
        decommission_only=True,
    )

    assert permission in permissions


def test_decommission_only_requires_the_named_multiclusterhub_read():
    """The named MultiClusterHub GET must survive expansion, not merely sit in the table.

    The standalone teardown reads the hub by name before the UID-preconditioned delete and
    again for its absence proof; the sweep only checks what the expansion emits.
    """
    permissions = expand_rbac_requirements(
        role="operator",
        include_decommission=True,
        include_old_hub_finalization=False,
        skip_observability=True,
        argocd_mode="none",
        argocd_install_type="unknown",
        decommission_only=True,
    )

    assert ("operator.open-cluster-management.io", "multiclusterhubs", "get", None) in permissions


@pytest.mark.parametrize("permission", MEASURED_ACM_DECOMMISSION_READS)
def test_integrated_decommission_requires_the_measured_acm_reads(permission):
    """The integrated preflight sweep must ask for them too.

    ``roles/preflight`` expands with ``decommission_only=false`` and runs the
    SelfSubjectAccessReview sweep over exactly this list, so a permission missing here is a
    permission the integrated path never checks.
    """
    permissions = expand_rbac_requirements(
        role="operator",
        include_decommission=True,
        include_old_hub_finalization=False,
        skip_observability=True,
        argocd_mode="none",
        argocd_install_type="unknown",
    )

    assert permission in permissions


@pytest.mark.parametrize("permission", MEASURED_ACM_DECOMMISSION_READS)
def test_integrated_expansion_without_decommission_omits_the_measured_acm_reads(permission):
    """Least privilege: ordinary preflight must not ask for the teardown-only reads."""
    permissions = expand_rbac_requirements(
        role="operator",
        include_decommission=False,
        include_old_hub_finalization=False,
        skip_observability=False,
        argocd_mode="none",
        argocd_install_type="unknown",
    )

    assert permission not in permissions


def test_measured_acm_reads_are_never_granted_write_or_watch_verbs():
    """The three new resources are read-only in every decommission table."""
    measured_resources = {CSV_PLURAL, "deployments", "replicasets"}
    entries = [
        *acm_rbac_validate_module.DECOMMISSION_CLUSTER_PERMISSIONS,
        *acm_rbac_validate_module.DECOMMISSION_PERMISSIONS,
    ]
    for namespace_entries in acm_rbac_validate_module.DECOMMISSION_NAMESPACE_PERMISSIONS.values():
        entries.extend(namespace_entries)

    offending = {
        (resource, verb)
        for _api_group, resource, verbs in entries
        for verb in verbs
        if resource in measured_resources and verb not in {"get", "list"}
    }

    assert not offending, f"Non-read verbs on measured decommission reads: {sorted(offending)}"


def test_denied_csv_list_fails_integrated_decommission_rbac_closed(monkeypatch):
    """A denied ClusterServiceVersion ``list`` must fail the integrated preflight RBAC gate.

    The sweep can only deny a permission the expansion asked for: the discriminating
    assertion is that the integrated expansion this run reports actually contains the
    namespaced CSV ``list``, so a hub missing that grant is caught in preflight rather than
    mid-teardown.
    """
    denied_permissions = _render_denied_permissions_from_run_ssar(
        [
            {
                "item": [CSV_API_GROUP, CSV_PLURAL, "list", ACM_NAMESPACE],
                "result": {
                    "status": {
                        "allowed": False,
                        "reason": "Permission denied",
                        "evaluationError": _RAW_SSAR_BODY_SENTINEL,
                    },
                },
            }
        ]
    )

    captured = {}

    class FakeModule:
        def __init__(self, *args, **kwargs):
            self.params = {
                "hub": "primary",
                "role": "operator",
                "include_decommission": True,
                "include_old_hub_finalization": False,
                "decommission_only": False,
                "scope": "hub",
                "skip_observability": True,
                "argocd_mode": "none",
                "argocd_install_type": "vanilla",
                "denied_permissions": denied_permissions,
                "result_id": None,
                "failure_message": None,
                "success_message": None,
                "recommended_action": None,
            }
            self.check_mode = False

        def exit_json(self, **kwargs):
            captured["exit"] = kwargs

        def fail_json(self, **kwargs):
            raise AssertionError(f"unexpected fail_json: {kwargs}")

    monkeypatch.setattr(acm_rbac_validate_module, "AnsibleModule", FakeModule)

    main()

    exit_result = captured["exit"]

    assert (CSV_API_GROUP, CSV_PLURAL, "list", ACM_NAMESPACE) in exit_result["permissions"]
    assert exit_result["passed"] is False
    assert exit_result["critical_failures"] == 1

    rendered = json.dumps(exit_result, default=str)
    assert CSV_PLURAL in rendered
    assert _RAW_SSAR_BODY_SENTINEL not in rendered


# #628: the opt-in import Secret read extension.
_IMPORT_SECRET_READ_CLUSTER_WIDE = ("", "secrets", "get", None)


def _hub_options(**overrides):
    options = dict(
        role="operator",
        include_decommission=False,
        skip_observability=False,
        argocd_mode="none",
        argocd_install_type="unknown",
    )
    options.update(overrides)
    return options


def test_import_secret_read_extension_adds_one_cluster_wide_secret_get():
    without = expand_rbac_requirements(**_hub_options())
    with_extension = expand_rbac_requirements(**_hub_options(include_import_secret_read=True))

    assert _IMPORT_SECRET_READ_CLUSTER_WIDE not in without
    assert [entry for entry in with_extension if entry not in without] == [_IMPORT_SECRET_READ_CLUSTER_WIDE]


def test_validator_role_rejects_import_secret_read():
    with pytest.raises(ValueError, match="include_import_secret_read"):
        expand_rbac_requirements(**_hub_options(role="validator", include_import_secret_read=True))


def test_decommission_only_refuses_import_secret_read_instead_of_dropping_it():
    """The standalone decommission matrix has no place for the read; refuse rather than omit it."""
    with pytest.raises(ValueError, match="include_import_secret_read is not valid with decommission_only"):
        expand_rbac_requirements(
            **_hub_options(include_decommission=True, decommission_only=True, include_import_secret_read=True)
        )


@pytest.mark.parametrize("namespaces", [[], ["spoke-a", "spoke-b"]])
def test_import_secret_read_scope_expands_one_get_per_managed_cluster_namespace(namespaces):
    permissions = expand_rbac_requirements(
        **_hub_options(scope="import_secret_read", managed_cluster_namespaces=namespaces)
    )

    assert permissions == [("", "secrets", "get", namespace) for namespace in namespaces]


@pytest.mark.parametrize(
    "overrides",
    [
        {"role": "validator"},
        {"include_decommission": True},
        {"include_import_secret_read": True},
        {"argocd_mode": "check"},
    ],
)
def test_import_secret_read_scope_refuses_unrelated_options(overrides):
    with pytest.raises(ValueError):
        expand_rbac_requirements(
            **_hub_options(scope="import_secret_read", managed_cluster_namespaces=["spoke-a"], **overrides)
        )


def test_namespaces_are_refused_outside_the_import_secret_read_scope():
    with pytest.raises(ValueError, match="managed_cluster_namespaces"):
        expand_rbac_requirements(**_hub_options(managed_cluster_namespaces=["spoke-a"]))


# --- #694: no backup Secret/ConfigMap grant; the observability Secret review is named ---------

_OBSERVABILITY = "open-cluster-management-observability"
_BACKUP = "open-cluster-management-backup"
_THANOS = "thanos-object-storage"
RBAC_BOOTSTRAP_SAR_TASK = (
    Path(__file__).resolve().parents[4] / "roles" / "rbac_bootstrap" / "tasks" / "validate_permission_target.yml"
)


@pytest.mark.parametrize("role", ["operator", "validator"])
def test_hub_expansion_names_the_thanos_secret_and_skips_backup_secrets_and_configmaps(role):
    permissions = expand_rbac_requirements(
        role=role,
        include_decommission=False,
        skip_observability=False,
        argocd_mode="none",
        argocd_install_type="unknown",
    )

    assert [p for p in permissions if p[1] == "secrets"] == [("", "secrets", "get", _OBSERVABILITY, _THANOS)]
    assert not [p for p in permissions if p[3] == _BACKUP and p[1] in {"secrets", "configmaps"}]
    # Only the named row carries a fifth element.
    assert [p for p in permissions if len(p) != 4] == [("", "secrets", "get", _OBSERVABILITY, _THANOS)]


@pytest.mark.parametrize("task_file", [RUN_SSAR_TASK, RBAC_BOOTSTRAP_SAR_TASK], ids=["run_ssar", "rbac_bootstrap"])
def test_access_review_tasks_send_the_object_name_of_a_named_row(task_file):
    tasks = yaml.safe_load(task_file.read_text(encoding="utf-8"))
    review_task = next(task for task in tasks if "kubernetes.core.k8s" in task)
    attributes = review_task["kubernetes.core.k8s"]["definition"]["spec"]["resourceAttributes"]
    template = Environment().from_string(attributes["name"])

    assert template.render(item=["", "secrets", "get", _OBSERVABILITY, _THANOS], omit="__omit__") == _THANOS
    assert template.render(item=["", "pods", "get", _OBSERVABILITY], omit="__omit__") == "__omit__"


@pytest.mark.parametrize("task_file", [RUN_SSAR_TASK, RBAC_BOOTSTRAP_SAR_TASK], ids=["run_ssar", "rbac_bootstrap"])
def test_a_denied_named_review_reports_the_name_and_an_unnamed_one_does_not(task_file):
    tasks = yaml.safe_load(task_file.read_text(encoding="utf-8"))
    collect_task = next(task for task in tasks if task.get("name", "").startswith("Collect denied permissions"))
    template = collect_task["ansible.builtin.set_fact"]["_rbac_denied_permissions"]
    results_var = "_ssar_results" if task_file == RUN_SSAR_TASK else "_rbac_sar_results"
    denied_status = {"result": {"status": {"allowed": False, "reason": "denied"}}}
    rendered = (
        Environment()
        .from_string(template)
        .render(
            **{
                results_var: {
                    "results": [
                        {**denied_status, "item": ["", "secrets", "get", _OBSERVABILITY, _THANOS]},
                        {**denied_status, "item": ["", "pods", "get", _OBSERVABILITY]},
                        # A review that failed outright keeps the name too.
                        {
                            "failed": True,
                            "msg": "review failed",
                            "item": ["", "secrets", "get", _OBSERVABILITY, _THANOS],
                        },
                    ]
                }
            }
        )
    )

    assert ast.literal_eval(rendered) == [
        {
            "api_group": "",
            "resource": "secrets",
            "verb": "get",
            "namespace": _OBSERVABILITY,
            "reason": "denied",
            "name": _THANOS,
        },
        {"api_group": "", "resource": "pods", "verb": "get", "namespace": _OBSERVABILITY, "reason": "denied"},
        {
            "api_group": "",
            "resource": "secrets",
            "verb": "get",
            "namespace": _OBSERVABILITY,
            "reason": "review failed",
            "name": _THANOS,
        },
    ]


def test_import_secret_read_scope_never_names_a_review_even_in_a_named_namespace():
    """#694: a managed cluster whose namespace matches a named hub row keeps an unnamed import read.

    The import Secret read extension grants Secrets unnamed, and RBACValidator reviews it unnamed;
    borrowing the Thanos name would pass preflight while the real read is denied.
    """
    namespaces = ["spoke-a", _OBSERVABILITY]
    permissions = expand_rbac_requirements(
        **_hub_options(scope="import_secret_read", managed_cluster_namespaces=namespaces)
    )

    assert permissions == [("", "secrets", "get", "spoke-a"), ("", "secrets", "get", _OBSERVABILITY)]
