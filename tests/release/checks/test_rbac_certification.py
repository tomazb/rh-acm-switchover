"""Tests for live RBAC certification."""

from __future__ import annotations

import json
import os
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from lib.rbac_validator import RBACValidator
from tests.release.checks.rbac_certification import (
    CertificationAssertion,
    CertificationResult,
    PermissionCheck,
    SARCheckResult,
    _certification_enabled,
    _check_permission_via_sar,
    _get_required_permissions,
    certify_rbac_permissions,
)
from tests.release.contracts.models import HubProfile


def test_permission_check_as_sar_spec_cluster_scoped():
    """Cluster-scoped permission creates SAR spec without namespace."""
    check = PermissionCheck(
        api_group="cluster.open-cluster-management.io",
        resource="managedclusters",
        verb="get",
    )
    spec = check.as_sar_spec()
    assert spec["resourceAttributes"]["verb"] == "get"
    assert spec["resourceAttributes"]["resource"] == "managedclusters"
    assert spec["resourceAttributes"]["group"] == "cluster.open-cluster-management.io"
    assert "namespace" not in spec["resourceAttributes"]


def test_permission_check_as_sar_spec_namespace_scoped():
    """Namespace-scoped permission includes namespace in SAR spec."""
    check = PermissionCheck(api_group="", resource="pods", verb="list", namespace="open-cluster-management")
    spec = check.as_sar_spec()
    assert spec["resourceAttributes"]["verb"] == "list"
    assert spec["resourceAttributes"]["resource"] == "pods"
    assert "group" not in spec["resourceAttributes"]
    assert spec["resourceAttributes"]["namespace"] == "open-cluster-management"


def test_get_required_permissions_operator_basic():
    """Operator role includes write permissions."""
    perms = _get_required_permissions(
        role="operator",
        include_decommission=False,
        include_old_hub_finalization=False,
    )
    # Should include managedclusters patch
    assert any(
        p.resource == "managedclusters" and p.verb == "patch" and p.api_group == "cluster.open-cluster-management.io"
        for p in perms
    )


# The namespaced reads the measured decommission teardown issues in the ACM namespace.
# Written out literally so a shared omission cannot pass both these tests and the
# table-derived comparison below.
MEASURED_DECOMMISSION_ACM_READS = (
    ("operators.coreos.com", "clusterserviceversions", "list", "open-cluster-management"),
    ("operators.coreos.com", "clusterserviceversions", "get", "open-cluster-management"),
    ("apps", "deployments", "get", "open-cluster-management"),
    ("apps", "replicasets", "get", "open-cluster-management"),
)


def test_decommission_requires_the_measured_acm_namespace_reads():
    """Certifying decommission must check the namespaced reads the validators require.

    Without these the certification would pass an operator identity that both the
    Python and collection validators reject.
    """
    perms = _get_required_permissions(
        role="operator",
        include_decommission=True,
        include_old_hub_finalization=False,
    )

    actual = {(p.api_group, p.resource, p.verb, p.namespace) for p in perms}
    missing = sorted(set(MEASURED_DECOMMISSION_ACM_READS) - actual)

    assert not missing, f"Decommission certification omits measured namespaced reads: {missing}"


def test_without_decommission_the_measured_acm_namespace_reads_are_absent():
    """Least privilege: the teardown-only reads must not be certified for ordinary runs."""
    perms = _get_required_permissions(
        role="operator",
        include_decommission=False,
        include_old_hub_finalization=False,
    )

    actual = {(p.api_group, p.resource, p.verb, p.namespace) for p in perms}
    unexpected = sorted(actual & set(MEASURED_DECOMMISSION_ACM_READS))

    assert not unexpected, f"Baseline certification requires teardown-only reads: {unexpected}"


def test_validator_role_cannot_request_decommission():
    """The validator role has no decommission surface; the scope is rejected, not trimmed."""
    with pytest.raises(ValueError, match="only valid for the operator role"):
        _get_required_permissions(
            role="validator",
            include_decommission=True,
            include_old_hub_finalization=False,
        )


def _expand_permissions(entries, namespace=None):
    return {(api_group, resource, verb, namespace) for api_group, resource, verbs in entries for verb in verbs}


def _expected_python_hub_permissions(
    role,
    *,
    include_decommission=False,
    include_old_hub_finalization=False,
):
    cluster = (
        RBACValidator.OPERATOR_CLUSTER_PERMISSIONS
        if role == "operator"
        else RBACValidator.VALIDATOR_CLUSTER_PERMISSIONS
    )
    namespaces = (
        RBACValidator.OPERATOR_HUB_NAMESPACE_PERMISSIONS
        if role == "operator"
        else RBACValidator.VALIDATOR_HUB_NAMESPACE_PERMISSIONS
    )

    expected = _expand_permissions(cluster)
    for namespace, entries in namespaces.items():
        expected.update(_expand_permissions(entries, namespace=namespace))
    if include_decommission:
        expected.update(_expand_permissions(RBACValidator.DECOMMISSION_PERMISSIONS))
        for namespace, entries in RBACValidator.DECOMMISSION_NAMESPACE_PERMISSIONS.items():
            expected.update(_expand_permissions(entries, namespace=namespace))
    if include_old_hub_finalization:
        expected.update(_expand_permissions(RBACValidator.OLD_HUB_FINALIZATION_PERMISSIONS))
    return expected


@pytest.mark.parametrize(
    (
        "role",
        "include_decommission",
        "include_old_hub_finalization",
    ),
    [
        ("operator", False, False),
        ("operator", False, True),
        ("operator", True, False),
        ("operator", True, True),
        ("validator", False, False),
    ],
)
def test_required_permissions_match_python_rbac_validator(
    role,
    include_decommission,
    include_old_hub_finalization,
):
    perms = _get_required_permissions(
        role=role,
        include_decommission=include_decommission,
        include_old_hub_finalization=include_old_hub_finalization,
    )

    assert {(p.api_group, p.resource, p.verb, p.namespace) for p in perms} == _expected_python_hub_permissions(
        role,
        include_decommission=include_decommission,
        include_old_hub_finalization=include_old_hub_finalization,
    )
    # #694: each check carries the name the Python matrix gives its row, and only that one.
    assert {p.name for p in perms if p.name} <= set(RBACValidator.NAMED_OBJECT_PERMISSIONS.values())
    for p in perms:
        assert p.name == RBACValidator.NAMED_OBJECT_PERMISSIONS.get((p.namespace, p.api_group, p.resource))


def test_get_required_permissions_validator_readonly():
    """Validator role excludes write permissions."""
    perms = _get_required_permissions(
        role="validator",
        include_decommission=False,
        include_old_hub_finalization=False,
    )
    # Should NOT include managedclusters patch
    assert not any(
        p.resource == "managedclusters" and p.verb == "patch" and p.api_group == "cluster.open-cluster-management.io"
        for p in perms
    )


def test_get_required_permissions_mco_delete_with_old_hub_finalization():
    """Old hub finalization adds MCO delete permission."""
    perms = _get_required_permissions(
        role="operator",
        include_decommission=False,
        include_old_hub_finalization=True,
    )
    # Should include multiclusterobservabilities delete
    assert any(
        p.resource == "multiclusterobservabilities"
        and p.verb == "delete"
        and p.api_group == "observability.open-cluster-management.io"
        for p in perms
    )


def test_get_required_permissions_full_decommission():
    """Decommission adds delete permissions for ManagedCluster and MCH."""
    perms = _get_required_permissions(
        role="operator",
        include_decommission=True,
        include_old_hub_finalization=False,
    )
    # Should include managedclusters delete
    assert any(
        p.resource == "managedclusters" and p.verb == "delete" and p.api_group == "cluster.open-cluster-management.io"
        for p in perms
    )
    # Should include multiclusterhubs delete
    assert any(
        p.resource == "multiclusterhubs" and p.verb == "delete" and p.api_group == "operator.open-cluster-management.io"
        for p in perms
    )
    # Should include multiclusterobservabilities delete
    assert any(
        p.resource == "multiclusterobservabilities"
        and p.verb == "delete"
        and p.api_group == "observability.open-cluster-management.io"
        for p in perms
    )


def test_certification_enabled_false_by_default():
    """Certification is disabled when env var is not set."""
    with patch.dict(os.environ, {}, clear=True):
        assert _certification_enabled() is False


@pytest.mark.parametrize(
    "value",
    ["1", "true", "TRUE", "yes", "YES"],
)
def test_certification_enabled_truthy_values(value):
    """Certification is enabled with truthy env var values."""
    with patch.dict(os.environ, {"ACM_ENABLE_LIVE_RBAC_CERTIFICATION": value}):
        assert _certification_enabled() is True


@pytest.mark.parametrize(
    "value",
    ["0", "false", "no", ""],
)
def test_certification_enabled_falsy_values(value):
    """Certification is disabled with falsy env var values."""
    with patch.dict(os.environ, {"ACM_ENABLE_LIVE_RBAC_CERTIFICATION": value}):
        assert _certification_enabled() is False


def test_certify_rbac_permissions_skipped_when_disabled(tmp_path):
    """Certification returns skipped status when env var is not set."""
    with patch.dict(os.environ, {}, clear=True):
        hub = HubProfile(
            kubeconfig="/path/to/kubeconfig",
            context="test-context",
            acm_namespace="open-cluster-management",
        )
        result = certify_rbac_permissions(
            hub=hub,
            hub_name="test-hub",
            artifact_dir=tmp_path,
        )
        assert result.status == "skipped"
        assert result.reason == "ACM_ENABLE_LIVE_RBAC_CERTIFICATION is not set"
        assert len(result.assertions) == 0


def test_certify_rbac_permissions_invalid_role(tmp_path):
    """Certification fails with invalid role."""
    with patch.dict(os.environ, {"ACM_ENABLE_LIVE_RBAC_CERTIFICATION": "1"}, clear=True):
        hub = HubProfile(
            kubeconfig="/path/to/kubeconfig",
            context="test-context",
            acm_namespace="open-cluster-management",
        )
        result = certify_rbac_permissions(
            hub=hub,
            hub_name="test-hub",
            artifact_dir=tmp_path,
            role="invalid-role",
        )
        assert result.status == "failed"
        assert result.reason is not None
        assert "Invalid role" in result.reason
        assert len(result.assertions) == 1
        assert result.assertions[0].status == "failed"


def test_certification_result_dataclass():
    """CertificationResult can be constructed with expected fields."""
    assertion = CertificationAssertion(
        capability="rbac-certification",
        name="test-permission",
        status="passed",
        expected="allowed",
        actual="allowed",
        evidence_path="/path/to/evidence",
        message="Test message",
    )
    result = CertificationResult(
        status="passed",
        assertions=[assertion],
        reason=None,
    )
    assert result.status == "passed"
    assert len(result.assertions) == 1
    assert result.reason is None


def test_sar_evidence_paths_are_unique_and_include_response(monkeypatch, tmp_path):
    """Distinct permissions with the same resource/verb do not overwrite evidence."""

    class Completed:
        returncode = 0
        stdout = json.dumps({"status": {"allowed": True}})
        stderr = ""

    monkeypatch.setattr(
        "tests.release.checks.rbac_certification.subprocess.run",
        lambda *args, **kwargs: Completed(),
    )

    result_a = _check_permission_via_sar(
        kubeconfig="/path/to/kubeconfig",
        context="ctx",
        permission=PermissionCheck("", "pods", "get", namespace="namespace-a"),
        service_account="system:serviceaccount:acm-switchover:acm-switchover-operator",
        artifact_dir=tmp_path,
    )
    result_b = _check_permission_via_sar(
        kubeconfig="/path/to/kubeconfig",
        context="ctx",
        permission=PermissionCheck("", "pods", "get", namespace="namespace-b"),
        service_account="system:serviceaccount:acm-switchover:acm-switchover-operator",
        artifact_dir=tmp_path,
    )

    assert result_a.allowed is True
    assert result_b.allowed is True
    assert result_a.evidence_path != result_b.evidence_path
    payload = json.loads(Path(result_a.evidence_path).read_text(encoding="utf-8"))
    assert payload["request"]["kind"] == "SubjectAccessReview"
    assert payload["result"]["returncode"] == 0
    assert payload["result"]["response"]["status"]["allowed"] is True


def test_certification_reports_sar_operational_errors(monkeypatch, tmp_path):
    """Operational SAR failures are distinct from RBAC denials."""

    class Completed:
        returncode = 1
        stdout = ""
        stderr = "forbidden: cannot create subjectaccessreviews"

    monkeypatch.setattr(
        "tests.release.checks.rbac_certification.subprocess.run",
        lambda *args, **kwargs: Completed(),
    )
    monkeypatch.setattr(
        "tests.release.checks.rbac_certification._get_required_permissions",
        lambda **kwargs: [PermissionCheck("", "namespaces", "get")],
    )
    monkeypatch.setattr(
        "tests.release.checks.rbac_certification._get_forbidden_permissions",
        lambda: [],
    )

    with patch.dict(os.environ, {"ACM_ENABLE_LIVE_RBAC_CERTIFICATION": "1"}, clear=True):
        hub = HubProfile(
            kubeconfig="/path/to/kubeconfig",
            context="test-context",
            acm_namespace="open-cluster-management",
        )
        result = certify_rbac_permissions(
            hub=hub,
            hub_name="test-hub",
            artifact_dir=tmp_path,
        )

    assert result.status == "failed"
    assert result.assertions[0].expected == "allowed"
    assert result.assertions[0].actual == "error"
    assert "SAR check failed" in result.assertions[0].message


def test_certification_fails_when_forbidden_permission_is_allowed(monkeypatch, tmp_path):
    """Live certification rejects over-permissioned service accounts."""

    def fake_check_permission(**kwargs):
        resource = kwargs["permission"].resource.replace("/", "-")
        evidence = tmp_path / f"{resource}-{kwargs['permission'].verb}.json"
        evidence.write_text("{}", encoding="utf-8")
        return SARCheckResult(True, str(evidence))

    monkeypatch.setattr(
        "tests.release.checks.rbac_certification._check_permission_via_sar",
        fake_check_permission,
    )

    with patch.dict(os.environ, {"ACM_ENABLE_LIVE_RBAC_CERTIFICATION": "1"}, clear=True):
        hub = HubProfile(
            kubeconfig="/path/to/kubeconfig",
            context="test-context",
            acm_namespace="open-cluster-management",
        )
        result = certify_rbac_permissions(
            hub=hub,
            hub_name="test-hub",
            artifact_dir=tmp_path,
        )

    assert result.status == "failed"
    assert any(assertion.expected == "denied" and assertion.actual == "allowed" for assertion in result.assertions)


def test_get_required_permissions_includes_namespace_scoped():
    """Permission matrix includes namespace-scoped permissions."""
    perms = _get_required_permissions(
        role="operator",
        include_decommission=False,
        include_old_hub_finalization=False,
    )
    # Should include backup namespace permissions
    backup_perms = [p for p in perms if p.namespace == "open-cluster-management-backup"]
    assert len(backup_perms) > 0
    # Should include pods get in backup namespace
    assert any(
        p.resource == "pods" and p.verb == "get" and p.namespace == "open-cluster-management-backup" for p in perms
    )


@pytest.mark.parametrize(
    ("expect_allowed", "allowed", "error", "exp_status", "exp_actual", "exp_message", "exp_unexpected", "exp_errors"),
    [
        (True, True, None, "passed", "allowed", "Permission allowed for {sa}", 0, 0),
        (True, False, None, "failed", "denied", "Permission denied for {sa}", 1, 0),
        (True, False, "boom", "failed", "error", "SAR check failed for {sa}: boom", 0, 1),
        (False, False, None, "passed", "denied", "Forbidden permission denied for {sa}", 0, 0),
        (False, True, None, "failed", "allowed", "Forbidden permission allowed for {sa}", 1, 0),
        (False, True, "boom", "failed", "error", "SAR check failed for {sa}: boom", 0, 1),
    ],
)
def test_evaluate_permissions_polarity_matrix(
    monkeypatch,
    tmp_path,
    expect_allowed,
    allowed,
    error,
    exp_status,
    exp_actual,
    exp_message,
    exp_unexpected,
    exp_errors,
):
    from tests.release.checks import rbac_certification as module
    from tests.release.checks.rbac_certification import _evaluate_permissions

    sa = "system:serviceaccount:ns:sa"

    def fake_sar(**kwargs):
        return SARCheckResult(allowed=allowed, evidence_path="ev.json", error=error)

    monkeypatch.setattr(module, "_check_permission_via_sar", fake_sar)
    hub = HubProfile(kubeconfig="kc", context="ctx")
    permission = _get_required_permissions(
        role="validator", include_decommission=False, include_old_hub_finalization=False
    )[0]

    assertions, unexpected, errors = _evaluate_permissions(
        permissions=[permission],
        expect_allowed=expect_allowed,
        hub=hub,
        service_account=sa,
        artifact_dir=tmp_path,
    )

    assert len(assertions) == 1
    a = assertions[0]
    assert a.status == exp_status
    assert a.expected == ("allowed" if expect_allowed else "denied")
    assert a.actual == exp_actual
    assert a.message == exp_message.format(sa=sa)
    assert unexpected == exp_unexpected
    assert errors == exp_errors


@pytest.mark.parametrize("role", ["operator", "validator"])
def test_certification_reviews_the_thanos_secret_by_name_and_nothing_in_backup(role):
    """#694: the narrowed observability rule is certified with a named SAR; backup Secrets and ConfigMaps are not required."""
    perms = _get_required_permissions(role=role, include_decommission=False, include_old_hub_finalization=False)
    secret_checks = [p for p in perms if p.resource == "secrets"]
    assert secret_checks == [
        PermissionCheck(
            api_group="",
            resource="secrets",
            verb="get",
            namespace="open-cluster-management-observability",
            name="thanos-object-storage",
        )
    ]
    assert secret_checks[0].as_sar_spec() == {
        "resourceAttributes": {
            "verb": "get",
            "resource": "secrets",
            "namespace": "open-cluster-management-observability",
            "name": "thanos-object-storage",
        }
    }
    assert not [
        p for p in perms if p.namespace == "open-cluster-management-backup" and p.resource in {"secrets", "configmaps"}
    ]
