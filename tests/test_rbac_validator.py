"""
Unit tests for RBAC validator module.
"""

import logging
from types import SimpleNamespace
from unittest.mock import MagicMock, call, patch

import pytest
from kubernetes.client.rest import ApiException

from lib import rbac_validator
from lib.constants import (
    ACM_NAMESPACE,
    BACKUP_NAMESPACE,
    CSV_API_GROUP,
    CSV_PLURAL,
    MANAGED_CLUSTER_AGENT_NAMESPACE,
    MANAGED_CLUSTER_API_GROUP,
    MANAGED_CLUSTER_PLURAL,
    MCE_NAMESPACE,
    MULTICLUSTEROBSERVABILITIES_PLURAL,
    OBSERVABILITY_API_GROUP,
    OBSERVABILITY_NAMESPACE,
)
from lib.exceptions import ValidationError
from lib.rbac_validator import (
    RBACValidator,
    validate_decommission_permissions,
    validate_rbac_permissions,
)

#: Stand-in for the raw SelfSubjectAccessReview API payload. Denial reporting must surface the
#: review's ``reason`` only, never the response body, so this sentinel must not reach any report.
_RAW_SSAR_BODY_SENTINEL = "evaluation-error: raw ssar response body must not be reported"


def _named_args(namespace, api_group, resource):
    """The trailing object-name argument `validate_namespace_permissions` passes for a named row (#694)."""
    name = RBACValidator.NAMED_OBJECT_PERMISSIONS.get((namespace, api_group, resource))
    return (name,) if name else ()


class TestRBACValidator:
    """Test cases for RBACValidator class."""

    @pytest.fixture
    def mock_client(self):
        """Create a mock KubeClient."""
        client = MagicMock()
        client.context = "test-context"
        client.namespace_exists = MagicMock(return_value=True)
        return client

    @pytest.fixture
    def validator(self, mock_client):
        """Create an RBACValidator instance."""
        return RBACValidator(mock_client)

    @patch("lib.rbac_validator.k8s_client")
    def test_check_permission_allowed(self, mock_k8s_client, validator):
        """Test check_permission when permission is allowed."""
        # Mock SelfSubjectAccessReview response
        mock_response = MagicMock()
        mock_response.status.allowed = True
        mock_response.status.reason = None

        mock_api = MagicMock()
        mock_api.create_self_subject_access_review.return_value = mock_response
        mock_k8s_client.AuthorizationV1Api.return_value = mock_api

        has_perm, error = validator.check_permission("", "pods", "get", "default")

        assert has_perm is True
        assert error == ""

    @patch("lib.rbac_validator.k8s_client")
    def test_check_permission_denied(self, mock_k8s_client, validator):
        """Test check_permission when permission is denied."""
        # Mock SelfSubjectAccessReview response
        mock_response = MagicMock()
        mock_response.status.allowed = False
        mock_response.status.reason = "Forbidden"

        mock_api = MagicMock()
        mock_api.create_self_subject_access_review.return_value = mock_response
        mock_k8s_client.AuthorizationV1Api.return_value = mock_api

        has_perm, error = validator.check_permission("", "pods", "delete", "default")

        assert has_perm is False
        assert "Forbidden" in error

    @patch("lib.rbac_validator.k8s_client")
    def test_check_permission_splits_subresource_for_ssar(self, mock_k8s_client, validator):
        """Kubernetes SSAR resourceAttributes require resource and subresource to be separate fields."""
        mock_response = MagicMock()
        mock_response.status.allowed = True
        mock_response.status.reason = None

        mock_api = MagicMock()
        mock_api.create_self_subject_access_review.return_value = mock_response
        mock_k8s_client.AuthorizationV1Api.return_value = mock_api

        validator.check_permission("apps", "statefulsets/scale", "patch", OBSERVABILITY_NAMESPACE)

        mock_k8s_client.V1ResourceAttributes.assert_called_once_with(
            verb="patch",
            resource="statefulsets",
            subresource="scale",
            group="apps",
            namespace=OBSERVABILITY_NAMESPACE,
        )

    @patch("lib.rbac_validator.k8s_client")
    def test_check_permission_builds_resource_attributes_for_plain_resource(self, mock_k8s_client, validator):
        """Non-subresource checks must pass the real resource (not None) into the SSAR spec.

        Kills mutants that null out resource_name or resource_attributes: those would send a
        SelfSubjectAccessReview for an undefined resource, silently checking the wrong permission.
        """
        mock_response = MagicMock()
        mock_response.status.allowed = True
        mock_response.status.reason = None

        mock_api = MagicMock()
        mock_api.create_self_subject_access_review.return_value = mock_response
        mock_k8s_client.AuthorizationV1Api.return_value = mock_api

        validator.check_permission("", "pods", "get", "default")

        mock_k8s_client.V1ResourceAttributes.assert_called_once_with(
            verb="get",
            resource="pods",
            subresource=None,
            group=None,
            namespace="default",
        )
        mock_k8s_client.V1SelfSubjectAccessReviewSpec.assert_called_once_with(
            resource_attributes=mock_k8s_client.V1ResourceAttributes.return_value
        )

    @patch("lib.rbac_validator.k8s_client")
    def test_check_permission_raises_validation_error_on_api_failure(self, mock_k8s_client, validator):
        """Infrastructure failures should not be reported as missing permissions."""
        mock_api = MagicMock()
        mock_api.create_self_subject_access_review.side_effect = ApiException(
            status=500, reason="Internal Server Error"
        )
        mock_k8s_client.AuthorizationV1Api.return_value = mock_api

        with pytest.raises(ValidationError, match="Unable to check permission get core/pods"):
            validator.check_permission("", "pods", "get", "default")

    @pytest.mark.parametrize(
        ("failure", "detail"),
        [
            (ApiException(status=500, reason="Internal Server Error"), "500 Internal Server Error"),
            (RuntimeError("boom"), "boom"),
        ],
    )
    @patch("lib.rbac_validator.k8s_client")
    def test_check_permission_failure_names_the_object_of_a_named_review(
        self, mock_k8s_client, validator, failure, detail
    ):
        """#694: a review that cannot complete names the object it asked about."""
        mock_api = MagicMock()
        mock_api.create_self_subject_access_review.side_effect = failure
        mock_k8s_client.AuthorizationV1Api.return_value = mock_api

        with pytest.raises(ValidationError) as error:
            validator.check_permission("", "secrets", "get", OBSERVABILITY_NAMESPACE, "thanos-object-storage")

        assert str(error.value) == (
            "Unable to check permission get core/secrets 'thanos-object-storage' "
            f"on namespace '{OBSERVABILITY_NAMESPACE}': {detail}"
        )

    @patch("lib.rbac_validator.k8s_client")
    def test_check_permission_cached_api_failure_reraises_fresh_validation_error(self, mock_k8s_client, validator):
        """Cached infrastructure failures should keep the message but not reuse the same exception instance."""
        mock_api = MagicMock()
        mock_api.create_self_subject_access_review.side_effect = ApiException(
            status=500, reason="Internal Server Error"
        )
        mock_k8s_client.AuthorizationV1Api.return_value = mock_api

        with pytest.raises(ValidationError, match="Unable to check permission get core/pods") as first_error:
            validator.check_permission("", "pods", "get", "default")

        with pytest.raises(ValidationError, match="Unable to check permission get core/pods") as second_error:
            validator.check_permission("", "pods", "get", "default")

        assert str(first_error.value) == str(second_error.value)
        assert first_error.value is not second_error.value
        assert mock_api.create_self_subject_access_review.call_count == 1

    @patch("lib.rbac_validator.k8s_client")
    def test_check_permission_reuses_cached_ssar_result(self, mock_k8s_client, validator):
        """Identical permission tuples should not trigger duplicate SSAR API calls."""
        mock_response = MagicMock()
        mock_response.status.allowed = True
        mock_response.status.reason = None

        mock_api = MagicMock()
        mock_api.create_self_subject_access_review.return_value = mock_response
        mock_k8s_client.AuthorizationV1Api.return_value = mock_api

        assert validator.check_permission("", "pods", "get", "default") == (True, "")
        assert validator.check_permission("", "pods", "get", "default") == (True, "")

        assert mock_api.create_self_subject_access_review.call_count == 1

    @patch("lib.rbac_validator.k8s_client")
    def test_check_permission_cache_is_keyed_by_full_permission_tuple(self, mock_k8s_client, validator):
        """Different permission tuples must not share a cache slot.

        Kills the cache_key = None mutant: a collapsed cache key would return the first-ever
        result for every subsequent, unrelated permission check on the same validator instance.
        """
        allowed_response = MagicMock()
        allowed_response.status.allowed = True
        allowed_response.status.reason = None

        denied_response = MagicMock()
        denied_response.status.allowed = False
        denied_response.status.reason = "Forbidden"

        mock_api = MagicMock()
        mock_api.create_self_subject_access_review.side_effect = [
            allowed_response,
            denied_response,
        ]
        mock_k8s_client.AuthorizationV1Api.return_value = mock_api

        first = validator.check_permission("", "pods", "get", "default")
        second = validator.check_permission("", "secrets", "delete", "default")

        assert first == (True, "")
        assert second == (False, "Forbidden")
        assert mock_api.create_self_subject_access_review.call_count == 2

    def test_validate_cluster_permissions_success(self, validator):
        """validate_cluster_permissions must check the exact OPERATOR_CLUSTER_PERMISSIONS set."""
        validator.check_permission = MagicMock(return_value=(True, ""))

        all_valid, errors = validator.validate_cluster_permissions()

        assert all_valid is True
        assert errors == []

        # expected is built dynamically from the class constant; mutmut 3.x does not mutate class-level
        # attributes, only function bodies — so this correctly targets loop/iteration mutations in
        # validate_cluster_permissions while still asserting exact call shape and coverage.
        expected = frozenset((ag, r, v) for ag, r, verbs in RBACValidator.OPERATOR_CLUSTER_PERMISSIONS for v in verbs)
        all_calls = validator.check_permission.call_args_list
        assert all(
            len(c.args) == 3 for c in all_calls
        ), f"Unexpected check_permission call shape: {[len(c.args) for c in all_calls if len(c.args) != 3]}"
        actual = frozenset((c.args[0], c.args[1], c.args[2]) for c in all_calls)
        assert actual == expected, (
            f"Permission set mismatch.\n" f"  Missing: {expected - actual}\n" f"  Unexpected: {actual - expected}"
        )

    @pytest.mark.parametrize(
        "permissions",
        [
            RBACValidator.OPERATOR_CLUSTER_PERMISSIONS,
            RBACValidator.VALIDATOR_CLUSTER_PERMISSIONS,
        ],
    )
    def test_cluster_permissions_require_namespace_list_for_preflight_discovery(self, permissions):
        """Preflight lists Namespace objects, so RBAC validation must require list."""
        namespace_rule = next(rule for rule in permissions if rule[0] == "" and rule[1] == "namespaces")

        assert "get" in namespace_rule[2]
        assert "list" in namespace_rule[2]

    def test_validate_cluster_permissions_failure(self, validator):
        """Test validate_cluster_permissions when some permissions missing."""

        # Mock check_permission to return False for specific permission
        def mock_check(api_group, resource, verb, namespace=None, name=None):
            if resource == "managedclusters" and verb == "patch":
                return (False, "Permission denied")
            return (True, "")

        validator.check_permission = MagicMock(side_effect=mock_check)

        all_valid, errors = validator.validate_cluster_permissions()

        assert all_valid is False
        assert len(errors) > 0
        assert any("managedclusters" in error for error in errors)

    def test_validate_cluster_permissions_argocd_none_does_not_check_argocd_permissions(self, validator):
        """Test that argocd_mode=none does not add Argo CD permissions."""
        validator.check_permission = MagicMock(return_value=(True, ""))

        all_valid, errors = validator.validate_cluster_permissions(argocd_mode="none")

        assert all_valid is True
        assert len(errors) == 0
        checked = {(call.args[0], call.args[1], call.args[2]) for call in validator.check_permission.call_args_list}
        assert ("argoproj.io", "applications", "get") not in checked
        assert ("argoproj.io", "applications", "patch") not in checked

    def test_validate_cluster_permissions_argocd_check_adds_read_permissions(self, validator):
        """Test that argocd_mode=check validates Argo CD read-only permissions.

        This covers the auto-detection scenario where preflight discovers ArgoCD
        CRDs on the cluster and automatically enables argocd_mode="check". In that
        mode only read-only permissions (get/list) are validated — never patch,
        which is reserved for the explicit "manage" mode.
        """
        validator.check_permission = MagicMock(return_value=(True, ""))

        all_valid, errors = validator.validate_cluster_permissions(argocd_mode="check")

        assert all_valid is True
        assert len(errors) == 0
        checked = {(call.args[0], call.args[1], call.args[2]) for call in validator.check_permission.call_args_list}
        assert ("argoproj.io", "applications", "get") in checked
        assert ("argoproj.io", "applications", "list") in checked
        assert ("argoproj.io", "argocds", "get") in checked
        assert ("argoproj.io", "argocds", "list") in checked
        assert ("apiextensions.k8s.io", "customresourcedefinitions", "get") in checked
        assert ("argoproj.io", "applications", "patch") not in checked

    def test_validate_cluster_permissions_argocd_manage_requires_patch_for_operator(self, validator):
        """Test that argocd_mode=manage validates Application patch permission for operator role."""

        def mock_check(api_group, resource, verb, namespace=None, name=None):
            if api_group == "argoproj.io" and resource == "applications" and verb == "patch":
                return (False, "Permission denied")
            return (True, "")

        validator.check_permission = MagicMock(side_effect=mock_check)

        all_valid, errors = validator.validate_cluster_permissions(argocd_mode="manage")

        assert all_valid is False
        assert any("Missing Argo CD permission: patch argoproj.io/applications" in error for error in errors)

    @pytest.mark.parametrize("argocd_install_type", ["none", "vanilla", "operator", "unknown"])
    def test_validate_cluster_permissions_argocd_manage_validator_role_raises(self, mock_client, argocd_install_type):
        """Validator role must reject argocd_mode=manage instead of silently downgrading it."""
        validator = RBACValidator(mock_client, role="validator")

        with pytest.raises(ValueError, match="validator.*manage"):
            validator.validate_cluster_permissions(
                argocd_mode="manage",
                argocd_install_type=argocd_install_type,
            )

    def test_validate_cluster_permissions_invalid_argocd_mode_raises(self, validator):
        """Test validate_cluster_permissions rejects invalid argocd_mode values."""
        with pytest.raises(ValueError):
            validator.validate_cluster_permissions(argocd_mode="invalid")

    def test_validate_cluster_permissions_argocd_check_skips_operator_crd_for_vanilla(self, validator):
        """Vanilla Argo CD installs must not require argocds.argoproj.io permissions."""
        validator.check_permission = MagicMock(return_value=(True, ""))

        all_valid, errors = validator.validate_cluster_permissions(
            argocd_mode="check",
            argocd_install_type="vanilla",
        )

        assert all_valid is True
        assert len(errors) == 0
        checked = {(call.args[0], call.args[1], call.args[2]) for call in validator.check_permission.call_args_list}
        assert ("argoproj.io", "applications", "get") in checked
        assert ("argoproj.io", "applications", "list") in checked
        assert ("apiextensions.k8s.io", "customresourcedefinitions", "get") in checked
        assert ("argoproj.io", "argocds", "get") not in checked
        assert ("argoproj.io", "argocds", "list") not in checked

    def test_validate_cluster_permissions_argocd_check_skips_all_checks_when_not_installed(self, validator):
        """Clusters without Argo CD must not validate any Argo CD permissions."""
        validator.check_permission = MagicMock(return_value=(True, ""))

        all_valid, errors = validator.validate_cluster_permissions(
            argocd_mode="check",
            argocd_install_type="none",
        )

        assert all_valid is True
        assert len(errors) == 0
        checked = {(call.args[0], call.args[1], call.args[2]) for call in validator.check_permission.call_args_list}
        assert ("argoproj.io", "applications", "get") not in checked
        assert ("argoproj.io", "applications", "list") not in checked
        assert ("argoproj.io", "argocds", "get") not in checked
        assert (
            "apiextensions.k8s.io",
            "customresourcedefinitions",
            "get",
        ) not in checked

    def test_validate_cluster_permissions_requires_mco_delete_for_old_hub_finalization(self, validator):
        """Normal old-hub finalization deletes MCO when observability was detected."""
        validator.check_permission = MagicMock(return_value=(True, ""))

        all_valid, errors = validator.validate_cluster_permissions(include_old_hub_finalization=True)

        assert all_valid is True
        assert errors == []
        assert (
            call(
                "observability.open-cluster-management.io",
                "multiclusterobservabilities",
                "delete",
            )
            in validator.check_permission.call_args_list
        )

    def test_validate_cluster_permissions_skips_mco_delete_when_observability_absent(self, validator):
        """Verified observability absence must avoid requiring MCO delete."""
        validator.check_permission = MagicMock(return_value=(True, ""))

        all_valid, errors = validator.validate_cluster_permissions(
            include_old_hub_finalization=True,
            skip_observability=True,
        )

        assert all_valid is True
        assert errors == []
        assert (
            call(
                "observability.open-cluster-management.io",
                "multiclusterobservabilities",
                "delete",
            )
            not in validator.check_permission.call_args_list
        )

    def test_validate_cluster_permissions_skips_decommission_mco_delete_when_observability_absent(self, validator):
        """Decommission checks should not require MCO delete after verified observability absence."""
        validator.check_permission = MagicMock(return_value=(True, ""))

        all_valid, errors = validator.validate_cluster_permissions(
            include_decommission=True,
            skip_observability=True,
        )

        assert all_valid is True
        assert errors == []
        assert (
            call(
                "observability.open-cluster-management.io",
                "multiclusterobservabilities",
                "delete",
            )
            not in validator.check_permission.call_args_list
        )

    def test_validate_cluster_permissions_decommission_checks_mco_delete_when_observability_present(self, validator):
        """Decommission-only path (no old-hub finalization) must still check MCO delete by default.

        Isolates the decommission loop's skip_observability/api-group guard from the old-hub
        finalization loop, which also happens to check the same permission and would otherwise
        mask an `and` -> `or` mutation that makes the decommission loop over-skip.
        """
        validator.check_permission = MagicMock(return_value=(True, ""))

        all_valid, errors = validator.validate_cluster_permissions(include_decommission=True)

        assert all_valid is True
        assert errors == []
        assert (
            call(
                "observability.open-cluster-management.io",
                "multiclusterobservabilities",
                "delete",
            )
            in validator.check_permission.call_args_list
        )

    def test_validate_cluster_permissions_decommission_failure_sets_all_valid_false(self, validator):
        """A missing decommission permission must flip all_valid, isolated from other permission paths.

        Kills all_valid inversion mutants inside the decommission block that survive when the
        base cluster-permission loop already set all_valid=False for an unrelated reason.
        """

        def mock_check(api_group, resource, verb, namespace=None, name=None):
            if resource == "multiclusterobservabilities" and verb == "delete":
                return (False, "Permission denied")
            return (True, "")

        validator.check_permission = MagicMock(side_effect=mock_check)

        all_valid, errors = validator.validate_cluster_permissions(include_decommission=True)

        assert all_valid is False
        assert errors == [
            "Missing decommission permission: delete "
            "observability.open-cluster-management.io/multiclusterobservabilities - Permission denied"
        ]

    def test_validate_cluster_permissions_old_hub_finalization_failure_sets_all_valid_false(self, validator):
        """A missing old-hub finalization permission must flip all_valid, isolated from other paths."""

        def mock_check(api_group, resource, verb, namespace=None, name=None):
            if resource == "multiclusterobservabilities" and verb == "delete":
                return (False, "Permission denied")
            return (True, "")

        validator.check_permission = MagicMock(side_effect=mock_check)

        all_valid, errors = validator.validate_cluster_permissions(include_old_hub_finalization=True)

        assert all_valid is False
        assert errors == [
            "Missing old-hub finalization permission: delete "
            "observability.open-cluster-management.io/multiclusterobservabilities - Permission denied"
        ]

    def test_validate_cluster_permissions_decommission_dedupe_does_not_skip_later_verbs(self, validator):
        """Deduplicating an already-checked permission must skip only that verb, not the rest of the list.

        Kills the `continue` -> `break` mutant in the decommission dedupe guard and the
        `checked_extra_permissions.add(permission_key)` -> `add(None)` mutant (which would make
        the dedup check never match a real repeat, causing the duplicate to be re-checked).
        """
        validator.DECOMMISSION_PERMISSIONS = [
            ("test.io", "widgets", ["get", "get", "list"]),
        ]
        validator.check_permission = MagicMock(return_value=(True, ""))

        validator.validate_cluster_permissions(include_decommission=True)

        calls = validator.check_permission.call_args_list
        assert calls.count(call("test.io", "widgets", "get")) == 1
        assert call("test.io", "widgets", "list") in calls

    def test_validate_cluster_permissions_old_hub_dedupe_does_not_skip_later_verbs(self, validator):
        """Same dedupe guarantee as the decommission loop, for the old-hub finalization loop."""
        validator.OLD_HUB_FINALIZATION_PERMISSIONS = [
            ("test.io", "widgets", ["get", "get", "list"]),
        ]
        validator.check_permission = MagicMock(return_value=(True, ""))

        validator.validate_cluster_permissions(include_old_hub_finalization=True)

        calls = validator.check_permission.call_args_list
        assert calls.count(call("test.io", "widgets", "get")) == 1
        assert call("test.io", "widgets", "list") in calls

    def test_validate_cluster_permissions_skips_base_observability_permissions(self, validator):
        """skip_observability=True must filter out observability-tagged entries in the base cluster loop.

        The 'observability' string check guards the standard cluster_permissions loop (not just
        the finalization path). This test catches mutations that change that string.
        """
        validator.check_permission = MagicMock(return_value=(True, ""))

        all_valid, errors = validator.validate_cluster_permissions(skip_observability=True)

        assert all_valid is True
        assert errors == []
        checked = {(c.args[0], c.args[1], c.args[2]) for c in validator.check_permission.call_args_list}
        # Base cluster permissions include multiclusterobservabilities get/list — both must be skipped.
        assert (
            "observability.open-cluster-management.io",
            "multiclusterobservabilities",
            "get",
        ) not in checked
        assert (
            "observability.open-cluster-management.io",
            "multiclusterobservabilities",
            "list",
        ) not in checked

    def test_validate_cluster_permissions_deduplicates_mco_delete_when_both_paths_request_it(self, validator):
        """MCO delete should be checked once when decommission and finalization both require it."""
        validator.check_permission = MagicMock(return_value=(True, ""))

        all_valid, errors = validator.validate_cluster_permissions(
            include_decommission=True,
            include_old_hub_finalization=True,
        )

        assert all_valid is True
        assert errors == []
        assert (
            validator.check_permission.call_args_list.count(
                call(
                    "observability.open-cluster-management.io",
                    "multiclusterobservabilities",
                    "delete",
                )
            )
            == 1
        )

    def test_validate_namespace_permissions_success(self, validator):
        """validate_namespace_permissions must check the exact OPERATOR_HUB_NAMESPACE_PERMISSIONS set."""
        validator.client.namespace_exists.return_value = True
        validator.check_permission = MagicMock(return_value=(True, ""))

        all_valid, errors = validator.validate_namespace_permissions()

        assert all_valid is True
        assert errors == []

        # expected is built dynamically from the class constant; mutmut 3.x does not mutate class-level
        # attributes, only function bodies — so this correctly targets loop/iteration mutations.
        # A named rule (#694) adds the object name as a fifth argument; other rows keep four.
        expected = frozenset(
            (ag, r, v, ns, *named)
            for ns, rules in RBACValidator.OPERATOR_HUB_NAMESPACE_PERMISSIONS.items()
            for ag, r, verbs in rules
            for named in [_named_args(ns, ag, r)]
            for v in verbs
        )
        all_calls = validator.check_permission.call_args_list
        assert all(
            not c.kwargs and len(c.args) in (4, 5) for c in all_calls
        ), f"Unexpected check_permission call shape: {[c for c in all_calls if c.kwargs or len(c.args) not in (4, 5)]}"
        actual = frozenset(tuple(c.args) for c in all_calls)
        assert actual == expected, (
            f"Namespace permission set mismatch.\n"
            f"  Missing: {expected - actual}\n"
            f"  Unexpected: {actual - expected}"
        )

    def test_validate_namespace_permissions_namespace_missing(self, validator):
        """Test validate_namespace_permissions when namespace doesn't exist."""
        # Mock namespace_exists to return False
        validator.client.namespace_exists.return_value = False
        validator.check_permission = MagicMock(return_value=(True, ""))

        all_valid, errors = validator.validate_namespace_permissions()

        # Missing namespaces should cause validation failure
        assert all_valid is False
        assert len(errors) > 0
        assert any("does not exist" in error for error in errors)

    def test_validate_namespace_permissions_skip_observability(self, validator):
        """Test validate_namespace_permissions with skip_observability=True."""
        validator.client.namespace_exists.return_value = True
        validator.check_permission = MagicMock(return_value=(True, ""))

        all_valid, errors = validator.validate_namespace_permissions(skip_observability=True)

        assert all_valid is True
        # Should not check observability namespace
        validator.client.namespace_exists.assert_any_call("open-cluster-management-backup")
        # This will not be called for observability namespace when skipped
        namespaces_checked = [call[0][0] for call in validator.client.namespace_exists.call_args_list]
        assert "open-cluster-management-observability" not in namespaces_checked

    def test_validate_namespace_permissions_reuses_cached_namespace_exists_results(self, validator):
        """Repeated namespace validation should not re-probe the same namespaces."""
        validator.client.namespace_exists.return_value = True
        validator.check_permission = MagicMock(return_value=(True, ""))

        assert validator.validate_namespace_permissions(skip_observability=True) == (
            True,
            [],
        )
        assert validator.validate_namespace_permissions(skip_observability=True) == (
            True,
            [],
        )

        assert validator.client.namespace_exists.call_args_list.count(call(BACKUP_NAMESPACE)) == 1
        assert validator.client.namespace_exists.call_args_list.count(call(ACM_NAMESPACE)) == 1
        assert validator.client.namespace_exists.call_args_list.count(call(MCE_NAMESPACE)) == 1

    def test_validator_role_gets_read_only_namespace_permissions(self, mock_client):
        """Validator role must receive read-only namespace permissions, not operator write permissions."""
        mock_client.context = "test-context"
        validator = RBACValidator(mock_client, role="validator")

        perms = validator._get_hub_namespace_permissions()

        assert perms is RBACValidator.VALIDATOR_HUB_NAMESPACE_PERMISSIONS
        assert perms is not RBACValidator.OPERATOR_HUB_NAMESPACE_PERMISSIONS

        backup_ns_perms = perms.get("open-cluster-management-backup", [])
        backup_schedule_rule = next(
            (
                rule
                for rule in backup_ns_perms
                if rule[0] == "cluster.open-cluster-management.io" and rule[1] == "backupschedules"
            ),
            None,
        )
        assert backup_schedule_rule is not None, "backupschedules rule missing from validator permissions"
        assert "create" not in backup_schedule_rule[2], "validator must not have create on backupschedules"
        assert "patch" not in backup_schedule_rule[2], "validator must not have patch on backupschedules"
        assert "delete" not in backup_schedule_rule[2], "validator must not have delete on backupschedules"

    def test_validator_role_gets_read_only_cluster_permissions(self, mock_client):
        """Validator role must receive read-only cluster permissions, not operator write permissions."""
        mock_client.context = "test-context"
        validator = RBACValidator(mock_client, role="validator")

        perms = validator._get_cluster_permissions()

        assert perms is RBACValidator.VALIDATOR_CLUSTER_PERMISSIONS
        assert perms is not RBACValidator.OPERATOR_CLUSTER_PERMISSIONS

        # Spot-check: validator must NOT have delete on managedclusters (an operator-only write permission)
        mc_rule = next(
            (r for r in perms if r[0] == "cluster.open-cluster-management.io" and r[1] == "managedclusters"),
            None,
        )
        assert mc_rule is not None, "managedclusters rule missing from validator cluster permissions"
        assert "delete" not in mc_rule[2], "validator must not have delete on managedclusters"
        assert "patch" not in mc_rule[2], "validator must not have patch on managedclusters"

    def test_validate_all_permissions_success(self, validator):
        """Test validate_all_permissions when all checks pass."""
        validator.check_permission = MagicMock(return_value=(True, ""))
        validator.client.namespace_exists.return_value = True

        all_valid, all_errors = validator.validate_all_permissions()

        assert all_valid is True
        assert len(all_errors) == 0

    def test_validate_all_permissions_failure(self, validator):
        """Test validate_all_permissions when checks fail."""

        # Some permissions fail
        def mock_check(api_group, resource, verb, namespace=None, name=None):
            if resource == "managedclusters":
                return (False, "Denied")
            return (True, "")

        validator.check_permission = MagicMock(side_effect=mock_check)
        validator.client.namespace_exists.return_value = True

        all_valid, all_errors = validator.validate_all_permissions()

        assert all_valid is False
        assert "cluster" in all_errors
        assert len(all_errors["cluster"]) > 0

    def test_generate_permission_report(self, validator):
        """Test generate_permission_report output."""
        validator.check_permission = MagicMock(return_value=(True, ""))
        validator.client.namespace_exists.return_value = True

        report = validator.generate_permission_report()

        assert "RBAC PERMISSION VALIDATION REPORT" in report
        assert "STATUS:" in report
        assert "=" * 80 in report

    def test_generate_permission_report_with_errors(self, validator):
        """Test generate_permission_report with validation errors."""

        def mock_check(api_group, resource, verb, namespace=None, name=None):
            return (False, "Permission denied")

        validator.check_permission = MagicMock(side_effect=mock_check)
        validator.client.namespace_exists.return_value = True

        report = validator.generate_permission_report()

        assert "PERMISSION VALIDATION FAILED" in report
        assert "REMEDIATION" in report
        assert "deploy/rbac/" in report

    def test_generate_permission_report_with_decommission_errors(self, validator):
        """Decommission reports should include the extension remediation guidance."""

        def mock_check(api_group, resource, verb, namespace=None, name=None):
            return (False, "Permission denied")

        validator.check_permission = MagicMock(side_effect=mock_check)
        validator.client.namespace_exists.return_value = True

        report = validator.generate_permission_report(include_decommission=True)

        assert "deploy/rbac/extensions/decommission/" in report
        assert "rbac.includeDecommissionClusterRole=true" in report

    def test_generate_permission_report_reuses_cached_validation_summary(self, validator):
        """Report generation should reuse the prior full validation result on the same validator."""
        validator.client.namespace_exists.return_value = True

        def mock_check(api_group, resource, verb, namespace=None, name=None):
            if resource == "managedclusters" and verb == "get" and namespace is None:
                return (False, "Denied")
            if resource == "pods" and verb == "get" and namespace == BACKUP_NAMESPACE:
                return (False, "Denied")
            return (True, "")

        validator.check_permission = MagicMock(side_effect=mock_check)

        all_valid, all_errors = validator.validate_all_permissions(skip_observability=True)
        first_call_count = len(validator.check_permission.call_args_list)
        all_errors["cluster"][0] = "mutated cluster error"
        all_errors["namespaces"][0] = "mutated namespace error"
        all_errors["extra"] = ["mutated extra error"]

        second_valid, second_errors = validator.validate_all_permissions(skip_observability=True)

        report = validator.generate_permission_report(skip_observability=True)

        assert all_valid is False
        assert second_valid is False
        assert "cluster" in second_errors
        assert "namespaces" in second_errors
        assert second_errors["cluster"] == [
            "Missing permission: get cluster.open-cluster-management.io/managedclusters - Denied"
        ]
        assert second_errors["namespaces"] == [f"Missing permission in {BACKUP_NAMESPACE}: get core/pods - Denied"]
        assert "extra" not in second_errors
        assert len(validator.check_permission.call_args_list) == first_call_count
        assert "Missing permission: get cluster.open-cluster-management.io/managedclusters - Denied" in report
        assert f"Missing permission in {BACKUP_NAMESPACE}: get core/pods - Denied" in report
        assert "mutated cluster error" not in report
        assert "mutated namespace error" not in report
        assert "mutated extra error" not in report

    def test_generate_permission_report_forwards_all_kwargs_to_validate_all_permissions(self, validator):
        """generate_permission_report must forward all keyword arguments unchanged to validate_all_permissions.

        Mutations that drop or replace an argument (e.g. include_decommission=None instead of
        include_decommission=include_decommission) change which permissions are validated without
        any error being raised.
        """
        validator.validate_all_permissions = MagicMock(return_value=(True, {}))

        validator.generate_permission_report(
            include_decommission=True,
            include_old_hub_finalization=True,
            skip_observability=True,
            argocd_mode="check",
            argocd_install_type="operator",
            include_import_secret_read=True,
        )

        validator.validate_all_permissions.assert_called_once_with(
            include_decommission=True,
            include_old_hub_finalization=True,
            skip_observability=True,
            argocd_mode="check",
            argocd_install_type="operator",
            include_import_secret_read=True,
        )

    def test_validate_decommission_permissions_reuses_cached_summary(self, validator):
        """Repeated decommission validation should reuse the first summary for the same options."""
        validator.client.namespace_exists.return_value = True
        validator.check_permission = MagicMock(return_value=(True, ""))

        assert validator.validate_decommission_permissions(skip_observability=True) == (
            True,
            {},
        )
        first_call_count = len(validator.check_permission.call_args_list)
        cached_valid, cached_errors = validator.validate_decommission_permissions(skip_observability=True)
        cached_errors["cluster"] = ["mutated cluster error"]
        cached_errors["namespaces"] = ["mutated namespace error"]

        assert cached_valid is True
        assert validator.validate_decommission_permissions(skip_observability=True) == (
            True,
            {},
        )
        assert len(validator.check_permission.call_args_list) == first_call_count
        assert validator.client.namespace_exists.call_args_list.count(call(ACM_NAMESPACE)) == 1

    def test_validate_decommission_permissions_checks_exact_permission_set(self, validator):
        """validate_decommission_permissions must check the complete DECOMMISSION permission sets.

        Mutations that skip loop iterations, change permission names/verbs, or alter namespace
        routing are caught because this test asserts the exact frozenset of check_permission calls.
        """
        validator.client.namespace_exists.return_value = True
        validator.check_permission = MagicMock(return_value=(True, ""))

        all_valid, errors = validator.validate_decommission_permissions(skip_observability=False)

        assert all_valid is True
        assert errors == {}

        expected = frozenset(
            (ag, r, v, None) for ag, r, vbs in RBACValidator.DECOMMISSION_CLUSTER_PERMISSIONS for v in vbs
        ) | frozenset(
            (ag, r, v, ns)
            for ns, perms in RBACValidator.DECOMMISSION_NAMESPACE_PERMISSIONS.items()
            for ag, r, vbs in perms
            for v in vbs
        )
        actual = frozenset(
            (c.args[0], c.args[1], c.args[2], c.args[3])
            for c in validator.check_permission.call_args_list
            if len(c.args) >= 4
        )
        assert actual == expected, (
            f"Decommission permission set mismatch.\n"
            f"  Missing: {expected - actual}\n"
            f"  Unexpected: {actual - expected}"
        )

    def test_validate_managed_cluster_permissions_success(self, validator):
        """Test validate_managed_cluster_permissions when all permissions exist."""
        validator.client.namespace_exists.return_value = True
        validator.check_permission = MagicMock(return_value=(True, ""))

        all_valid, errors = validator.validate_managed_cluster_permissions()

        assert all_valid is True
        assert len(errors) == 0
        # Verify it checked the agent namespace
        validator.client.namespace_exists.assert_called_with("open-cluster-management-agent")

    def test_validate_managed_cluster_permissions_checks_exact_permission_set(self, validator):
        """validate_managed_cluster_permissions must check the exact OPERATOR_MANAGED_CLUSTER_NAMESPACE_PERMISSIONS set."""
        validator.client.namespace_exists.return_value = True
        validator.check_permission = MagicMock(return_value=(True, ""))

        all_valid, errors = validator.validate_managed_cluster_permissions()

        assert all_valid is True
        assert errors == []

        expected = frozenset(
            (ag, r, v, ns)
            for ns, perms in RBACValidator.OPERATOR_MANAGED_CLUSTER_NAMESPACE_PERMISSIONS.items()
            for ag, r, vbs in perms
            for v in vbs
        )
        actual = frozenset(
            (c.args[0], c.args[1], c.args[2], c.args[3])
            for c in validator.check_permission.call_args_list
            if len(c.args) >= 4
        )
        assert actual == expected, (
            f"Managed cluster permission set mismatch.\n"
            f"  Missing: {expected - actual}\n"
            f"  Unexpected: {actual - expected}"
        )

    def test_validate_managed_cluster_permissions_namespace_missing(self, validator):
        """Test validate_managed_cluster_permissions when namespace doesn't exist."""
        validator.client.namespace_exists.return_value = False
        validator.check_permission = MagicMock(return_value=(True, ""))

        all_valid, errors = validator.validate_managed_cluster_permissions()

        assert all_valid is False
        assert len(errors) > 0
        assert any("does not exist" in error for error in errors)

    def test_validate_managed_cluster_permissions_forbidden_namespace_read_is_named(self, validator):
        """A 403 on the agent Namespace read is a named RBAC failure, not an exception (#433)."""
        validator.client.namespace_exists.side_effect = ApiException(status=403, reason="Forbidden")
        validator.check_permission = MagicMock(return_value=(True, ""))

        all_valid, errors = validator.validate_managed_cluster_permissions()

        assert all_valid is False
        assert errors == [
            "Missing permission in open-cluster-management-agent: get core/namespaces (agent_namespace_forbidden)"
        ]
        validator.check_permission.assert_not_called()

    def test_validate_managed_cluster_permissions_other_namespace_errors_still_raise(self, validator):
        """Only a 403 is an RBAC answer; every other 4xx and 5xx from the read still raises.

        Tolerating 401, 429, 503 or every 4xx would report an expired token, throttling or an
        outage as a missing permission. 404 is answered inside KubeClient.namespace_exists.
        """
        validator.check_permission = MagicMock(return_value=(True, ""))
        tolerated = []
        for status in range(400, 600):
            if status in (403, 404):
                continue
            validator.client.namespace_exists.side_effect = ApiException(status=status, reason="fixture")
            try:
                validator.validate_managed_cluster_permissions()
            except ApiException as e:
                assert e.status == status
            else:
                tolerated.append(status)

        assert tolerated == []

    def test_validate_managed_cluster_permissions_failure(self, validator):
        """Test validate_managed_cluster_permissions when some permissions missing."""
        validator.client.namespace_exists.return_value = True

        def mock_check(api_group, resource, verb, namespace=None, name=None):
            if resource == "secrets" and verb == "patch":
                return (False, "Permission denied")
            return (True, "")

        validator.check_permission = MagicMock(side_effect=mock_check)

        all_valid, errors = validator.validate_managed_cluster_permissions()

        assert all_valid is False
        assert len(errors) > 0
        assert any("secrets" in error for error in errors)

    def test_managed_cluster_tables_grant_get_on_the_agent_namespace(self):
        """Preflight reads the agent Namespace before the reviews; both roles need that read (#433)."""
        for table in (
            RBACValidator.OPERATOR_MANAGED_CLUSTER_NAMESPACE_PERMISSIONS,
            RBACValidator.VALIDATOR_MANAGED_CLUSTER_NAMESPACE_PERMISSIONS,
        ):
            assert ("", "namespaces", ["get"]) in table[MANAGED_CLUSTER_AGENT_NAMESPACE]

    def test_operator_managed_cluster_secret_permissions_patch_without_delete(self):
        """Operator remediation should patch or create bootstrap secrets, not delete them."""
        perms = RBACValidator.OPERATOR_MANAGED_CLUSTER_NAMESPACE_PERMISSIONS[MANAGED_CLUSTER_AGENT_NAMESPACE]
        secrets_perm = next((p for p in perms if p[1] == "secrets"), None)

        assert secrets_perm is not None
        assert "get" in secrets_perm[2]
        assert "create" in secrets_perm[2]
        assert "patch" in secrets_perm[2]
        assert "delete" not in secrets_perm[2]

    def test_validate_managed_cluster_permissions_validator_role(self, mock_client):
        """Test validate_managed_cluster_permissions with validator role (read-only)."""
        validator = RBACValidator(mock_client, role="validator")
        validator.client.namespace_exists.return_value = True
        validator.check_permission = MagicMock(return_value=(True, ""))

        all_valid, errors = validator.validate_managed_cluster_permissions()

        assert all_valid is True
        # Validator should only check get verbs, not create/delete
        calls = validator.check_permission.call_args_list
        verbs_checked = [c.args[2] if len(c.args) > 2 else c.kwargs.get("verb") for c in calls]
        assert "create" not in verbs_checked
        assert "patch" not in verbs_checked
        assert "delete" not in verbs_checked
        assert "get" in verbs_checked


class TestValidatorClusterTableDerivation:
    """H1: VALIDATOR_CLUSTER_PERMISSIONS is derived from OPERATOR_CLUSTER_PERMISSIONS."""

    EXPECTED_VALIDATOR_TABLE = [
        ("", "namespaces", ["get", "list"]),
        ("", "nodes", ["get", "list"]),
        ("config.openshift.io", "clusteroperators", ["get", "list"]),
        ("config.openshift.io", "clusterversions", ["get", "list"]),
        ("cluster.open-cluster-management.io", "managedclusters", ["get", "list"]),
        ("hive.openshift.io", "clusterdeployments", ["get", "list"]),
        ("operator.open-cluster-management.io", "multiclusterhubs", ["get", "list"]),
        (
            "observability.open-cluster-management.io",
            "multiclusterobservabilities",
            ["get", "list"],
        ),
    ]

    def test_validator_table_matches_pre_derivation_literal(self):
        """Regression pin: derived table equals the exact table shipped before H1."""
        assert RBACValidator.VALIDATOR_CLUSTER_PERMISSIONS == self.EXPECTED_VALIDATOR_TABLE

    def test_validator_table_is_derived_from_operator_table(self):
        derived = rbac_validator._derive_read_only_permissions(
            RBACValidator.OPERATOR_CLUSTER_PERMISSIONS,
            rbac_validator.VALIDATOR_CLUSTER_VERB_EXCEPTIONS,
        )
        assert derived == RBACValidator.VALIDATOR_CLUSTER_PERMISSIONS

    def test_managedclusters_patch_exception_is_explicit_data(self):
        assert rbac_validator.VALIDATOR_CLUSTER_VERB_EXCEPTIONS == {
            (MANAGED_CLUSTER_API_GROUP, MANAGED_CLUSTER_PLURAL): frozenset({"patch"})
        }

    def test_managedclusters_patch_stripped_for_validator(self):
        operator_rule = next(
            r
            for r in RBACValidator.OPERATOR_CLUSTER_PERMISSIONS
            if (r[0], r[1]) == (MANAGED_CLUSTER_API_GROUP, MANAGED_CLUSTER_PLURAL)
        )
        validator_rule = next(
            r
            for r in RBACValidator.VALIDATOR_CLUSTER_PERMISSIONS
            if (r[0], r[1]) == (MANAGED_CLUSTER_API_GROUP, MANAGED_CLUSTER_PLURAL)
        )
        assert "patch" in operator_rule[2]
        assert "patch" not in validator_rule[2]
        assert [v for v in operator_rule[2] if v != "patch"] == validator_rule[2]

    def test_unexpected_mutating_verb_fails_derivation(self):
        perms = [("group.example.io", "widgets", ["get", "delete"])]
        with pytest.raises(ValueError, match="drifted") as exc_info:
            rbac_validator._derive_read_only_permissions(perms, {})
        # The error must name the stripped verbs, not just the resource keys,
        # so an import-time drift failure is diagnosable from the message alone.
        assert "'delete'" in str(exc_info.value)

    def test_stale_exception_entry_fails_derivation(self):
        perms = [("group.example.io", "widgets", ["get", "list"])]
        expected = {("group.example.io", "widgets"): frozenset({"delete"})}
        with pytest.raises(ValueError, match="drifted") as exc_info:
            rbac_validator._derive_read_only_permissions(perms, expected)
        assert "'delete'" in str(exc_info.value)

    def test_mutating_verbs_match_write_verb_helper(self):
        client = MagicMock()
        client.context = "test-context"
        validator = RBACValidator(client)
        for verb in ("create", "update", "patch", "delete"):
            assert validator._is_write_verb(verb)
            assert verb in rbac_validator.MUTATING_VERBS
        for verb in ("get", "list", "watch"):
            assert not validator._is_write_verb(verb)
            assert verb not in rbac_validator.MUTATING_VERBS


class TestValidateRBACPermissions:
    """Test cases for validate_rbac_permissions function."""

    @pytest.fixture
    def mock_primary_client(self):
        """Create a mock primary KubeClient."""
        client = MagicMock()
        client.context = "primary-hub"
        client.namespace_exists = MagicMock(return_value=True)
        return client

    @pytest.fixture
    def mock_secondary_client(self):
        """Create a mock secondary KubeClient."""
        client = MagicMock()
        client.context = "secondary-hub"
        client.namespace_exists = MagicMock(return_value=True)
        return client

    @patch("lib.rbac_validator.RBACValidator")
    def test_validate_primary_only_success(self, mock_validator_class, mock_primary_client):
        """Test validate_rbac_permissions with only primary hub."""
        mock_validator = MagicMock()
        mock_validator.validate_all_permissions.return_value = (True, {})
        mock_validator_class.return_value = mock_validator

        # Should not raise exception
        validate_rbac_permissions(mock_primary_client)

    @patch("lib.rbac_validator.RBACValidator")
    def test_validate_both_hubs_success(self, mock_validator_class, mock_primary_client, mock_secondary_client):
        """Test validate_rbac_permissions with both hubs."""
        mock_validator = MagicMock()
        mock_validator.validate_all_permissions.return_value = (True, {})
        mock_validator_class.return_value = mock_validator

        # Should not raise exception
        validate_rbac_permissions(mock_primary_client, mock_secondary_client)

    @patch("lib.rbac_validator.RBACValidator")
    def test_validate_primary_failure(self, mock_validator_class, mock_primary_client):
        """Test validate_rbac_permissions when primary validation fails."""
        mock_validator = MagicMock()
        mock_validator.validate_all_permissions.return_value = (
            False,
            {"cluster": ["Missing permission: get pods"]},
        )
        mock_validator.generate_permission_report.return_value = "Error report"
        mock_validator_class.return_value = mock_validator

        with pytest.raises(ValidationError) as exc_info:
            validate_rbac_permissions(mock_primary_client)

        assert "primary hub" in str(exc_info.value)

    @patch("lib.rbac_validator.RBACValidator")
    def test_validate_secondary_failure(self, mock_validator_class, mock_primary_client, mock_secondary_client):
        """Test validate_rbac_permissions when secondary validation fails."""

        # Primary succeeds, secondary fails
        def mock_validate(
            include_decommission=False,
            include_old_hub_finalization=False,
            skip_observability=False,
            argocd_mode="none",
            argocd_install_type="unknown",
        ):
            if mock_validator_class.call_count == 1:
                # Primary validation
                return (True, {})
            else:
                # Secondary validation
                return (False, {"cluster": ["Missing permission"]})

        mock_validator = MagicMock()
        mock_validator.validate_all_permissions.side_effect = mock_validate
        mock_validator.generate_permission_report.return_value = "Error report"
        mock_validator_class.return_value = mock_validator

        with pytest.raises(ValidationError) as exc_info:
            validate_rbac_permissions(mock_primary_client, mock_secondary_client)

        assert "secondary hub" in str(exc_info.value)

    @patch("lib.rbac_validator.RBACValidator")
    def test_validate_with_decommission(self, mock_validator_class, mock_primary_client):
        """Test validate_rbac_permissions with decommission permissions."""
        mock_validator = MagicMock()
        mock_validator.validate_all_permissions.return_value = (True, {})
        mock_validator_class.return_value = mock_validator

        validate_rbac_permissions(mock_primary_client, include_decommission=True)

        # Verify decommission was passed
        mock_validator.validate_all_permissions.assert_called_with(
            include_decommission=True,
            include_old_hub_finalization=False,
            skip_observability=False,
            argocd_mode="none",
            argocd_install_type="unknown",
        )

    @patch("lib.rbac_validator.RBACValidator")
    def test_validate_old_hub_finalization_only_applies_to_primary(
        self, mock_validator_class, mock_primary_client, mock_secondary_client
    ):
        """Only the old hub needs MCO delete during normal finalization."""
        primary_validator = MagicMock()
        primary_validator.validate_all_permissions.return_value = (True, {})
        secondary_validator = MagicMock()
        secondary_validator.validate_all_permissions.return_value = (True, {})
        mock_validator_class.side_effect = [primary_validator, secondary_validator]

        validate_rbac_permissions(
            mock_primary_client,
            mock_secondary_client,
            include_old_hub_finalization=True,
        )

        primary_validator.validate_all_permissions.assert_called_once_with(
            include_decommission=False,
            include_old_hub_finalization=True,
            skip_observability=False,
            argocd_mode="none",
            argocd_install_type="unknown",
        )
        secondary_validator.validate_all_permissions.assert_called_once_with(
            include_decommission=False,
            include_old_hub_finalization=False,
            skip_observability=False,
            argocd_mode="none",
            argocd_install_type="unknown",
        )

    @patch("lib.rbac_validator.RBACValidator")
    def test_validate_primary_checker_failure_raises_contextual_error(self, mock_validator_class, mock_primary_client):
        """Infrastructure failures should bubble with primary-hub context."""
        mock_validator = MagicMock()
        mock_validator.validate_all_permissions.side_effect = ValidationError("auth check failed")
        mock_validator_class.return_value = mock_validator

        with pytest.raises(ValidationError, match="could not be completed on primary hub"):
            validate_rbac_permissions(mock_primary_client)

    @patch("lib.rbac_validator.RBACValidator")
    def test_validate_secondary_checker_failure_raises_contextual_error(
        self, mock_validator_class, mock_primary_client, mock_secondary_client
    ):
        """Infrastructure failures should bubble with secondary-hub context."""
        primary_validator = MagicMock()
        primary_validator.validate_all_permissions.return_value = (True, {})
        secondary_validator = MagicMock()
        secondary_validator.validate_all_permissions.side_effect = ValidationError("auth check failed")
        mock_validator_class.side_effect = [primary_validator, secondary_validator]

        with pytest.raises(ValidationError, match="could not be completed on secondary hub"):
            validate_rbac_permissions(mock_primary_client, mock_secondary_client)

    @patch("lib.rbac_validator.RBACValidator")
    def test_validate_skip_observability(self, mock_validator_class, mock_primary_client):
        """Test validate_rbac_permissions with skip_observability."""
        mock_validator = MagicMock()
        mock_validator.validate_all_permissions.return_value = (True, {})
        mock_validator_class.return_value = mock_validator

        validate_rbac_permissions(mock_primary_client, skip_observability=True)

        # Verify skip_observability was passed
        mock_validator.validate_all_permissions.assert_called_with(
            include_decommission=False,
            include_old_hub_finalization=False,
            skip_observability=True,
            argocd_mode="none",
            argocd_install_type="unknown",
        )

    @patch("lib.rbac_validator.RBACValidator")
    def test_validate_argocd_mode_manage(self, mock_validator_class, mock_primary_client):
        """Test validate_rbac_permissions forwards argocd_mode to validators."""
        mock_validator = MagicMock()
        mock_validator.validate_all_permissions.return_value = (True, {})
        mock_validator_class.return_value = mock_validator

        validate_rbac_permissions(mock_primary_client, argocd_mode="manage")

        mock_validator.validate_all_permissions.assert_called_with(
            include_decommission=False,
            include_old_hub_finalization=False,
            skip_observability=False,
            argocd_mode="manage",
            argocd_install_type="unknown",
        )

    @patch("lib.rbac_validator.RBACValidator")
    def test_validate_both_hubs_use_separate_argocd_install_types(
        self, mock_validator_class, mock_primary_client, mock_secondary_client
    ):
        """Primary and secondary hubs may require different Argo CD RBAC surfaces."""
        primary_validator = MagicMock()
        primary_validator.validate_all_permissions.return_value = (True, {})
        secondary_validator = MagicMock()
        secondary_validator.validate_all_permissions.return_value = (True, {})
        mock_validator_class.side_effect = [primary_validator, secondary_validator]

        validate_rbac_permissions(
            mock_primary_client,
            mock_secondary_client,
            argocd_mode="check",
            argocd_install_type="operator",
            secondary_argocd_install_type="vanilla",
        )

        primary_validator.validate_all_permissions.assert_called_once_with(
            include_decommission=False,
            include_old_hub_finalization=False,
            skip_observability=False,
            argocd_mode="check",
            argocd_install_type="operator",
        )
        secondary_validator.validate_all_permissions.assert_called_once_with(
            include_decommission=False,
            include_old_hub_finalization=False,
            skip_observability=False,
            argocd_mode="check",
            argocd_install_type="vanilla",
        )

    @patch("lib.rbac_validator.RBACValidator")
    def test_validate_invalid_argocd_mode_raises(self, mock_validator_class, mock_primary_client):
        """Test validate_rbac_permissions rejects invalid argocd_mode values."""
        with pytest.raises(ValueError):
            validate_rbac_permissions(mock_primary_client, argocd_mode="invalid")
        mock_validator_class.assert_not_called()

    def test_validate_both_clients_none_raises(self):
        """Test validate_rbac_permissions raises ValueError when both clients are None."""
        with pytest.raises(ValueError, match="At least one of primary_client or secondary_client"):
            validate_rbac_permissions(None, None)

    def test_validate_decommission_without_primary_raises(self, mock_secondary_client):
        """Test validate_rbac_permissions raises ValueError for decommission without primary."""
        with pytest.raises(ValueError, match="include_decommission requires primary_client"):
            validate_rbac_permissions(None, mock_secondary_client, include_decommission=True)

    @patch("lib.rbac_validator.RBACValidator")
    def test_validate_secondary_only_success(self, mock_validator_class, mock_secondary_client):
        """Test validate_rbac_permissions with only secondary hub (restore-only mode)."""
        mock_validator = MagicMock()
        mock_validator.validate_all_permissions.return_value = (True, {})
        mock_validator_class.return_value = mock_validator

        validate_rbac_permissions(None, mock_secondary_client)

        # Should only create one validator (for secondary)
        mock_validator_class.assert_called_once_with(mock_secondary_client)

    @patch("lib.rbac_validator.RBACValidator")
    def test_validate_secondary_only_failure(self, mock_validator_class, mock_secondary_client):
        """Test validate_rbac_permissions fails when secondary-only RBAC check fails."""
        mock_validator = MagicMock()
        mock_validator.validate_all_permissions.return_value = (
            False,
            {"cluster": ["Missing permission: create restores"]},
        )
        mock_validator.generate_permission_report.return_value = "Error report"
        mock_validator_class.return_value = mock_validator

        with pytest.raises(ValidationError, match="secondary hub"):
            validate_rbac_permissions(None, mock_secondary_client)


class TestValidateHubLoop:
    """H1: primary/secondary validation routes through one hub-parameterized helper."""

    @pytest.fixture
    def mock_primary_client(self):
        client = MagicMock()
        client.context = "primary-hub"
        return client

    @pytest.fixture
    def mock_secondary_client(self):
        client = MagicMock()
        client.context = "secondary-hub"
        return client

    def test_both_hubs_route_through_validate_hub_with_explicit_asymmetries(
        self, mock_primary_client, mock_secondary_client, monkeypatch
    ):
        calls = []
        monkeypatch.setattr(
            rbac_validator,
            "_validate_hub",
            lambda hub_role, client, **kwargs: calls.append((hub_role, client, kwargs)),
        )
        validate_rbac_permissions(
            mock_primary_client,
            mock_secondary_client,
            include_decommission=True,
            include_old_hub_finalization=True,
            skip_observability=True,
            argocd_mode="check",
            argocd_install_type="operator",
            secondary_argocd_install_type="vanilla",
        )
        assert [(hub_role, client) for hub_role, client, _ in calls] == [
            ("primary", mock_primary_client),
            ("secondary", mock_secondary_client),
        ]
        primary_kwargs = calls[0][2]
        secondary_kwargs = calls[1][2]
        # Primary-only asymmetries: decommission/old-hub-finalization pass through.
        assert primary_kwargs["include_decommission"] is True
        assert primary_kwargs["include_old_hub_finalization"] is True
        assert primary_kwargs["argocd_install_type"] == "operator"
        assert primary_kwargs["include_error_count"] is False
        # Secondary-only asymmetries: flags forced off, install-type override, error count.
        assert secondary_kwargs["include_decommission"] is False
        assert secondary_kwargs["include_old_hub_finalization"] is False
        assert secondary_kwargs["argocd_install_type"] == "vanilla"
        assert secondary_kwargs["include_error_count"] is True
        # Shared flags reach both hubs unchanged.
        for kwargs in (primary_kwargs, secondary_kwargs):
            assert kwargs["skip_observability"] is True
            assert kwargs["argocd_mode"] == "check"

    def test_secondary_install_type_falls_back_to_primary_install_type(self, mock_secondary_client, monkeypatch):
        calls = []
        monkeypatch.setattr(
            rbac_validator,
            "_validate_hub",
            lambda hub_role, client, **kwargs: calls.append((hub_role, kwargs)),
        )
        validate_rbac_permissions(None, mock_secondary_client, argocd_install_type="operator")
        assert calls[0][0] == "secondary"
        assert calls[0][1]["argocd_install_type"] == "operator"

    def test_primary_absent_logs_skip_and_still_validates_secondary(self, mock_secondary_client, monkeypatch, caplog):
        calls = []
        monkeypatch.setattr(
            rbac_validator,
            "_validate_hub",
            lambda hub_role, client, **kwargs: calls.append(hub_role),
        )
        with caplog.at_level(logging.INFO, logger="acm_switchover"):
            validate_rbac_permissions(None, mock_secondary_client)
        assert calls == ["secondary"]
        assert "Primary hub not available; skipping primary RBAC validation" in caplog.text

    @patch("lib.rbac_validator.RBACValidator")
    def test_secondary_failure_message_includes_error_count(self, mock_validator_class, mock_secondary_client):
        mock_validator = MagicMock()
        mock_validator.validate_all_permissions.return_value = (
            False,
            {"cluster": ["err one", "err two"], "namespaces": ["err three"]},
        )
        mock_validator.generate_permission_report.return_value = "Error report"
        mock_validator_class.return_value = mock_validator
        with pytest.raises(ValidationError) as exc_info:
            validate_rbac_permissions(None, mock_secondary_client)
        assert (
            str(exc_info.value)
            == "RBAC permission validation failed on secondary hub (3 error(s)). See report above for details."
        )

    @patch("lib.rbac_validator.RBACValidator")
    def test_primary_failure_message_has_no_error_count(self, mock_validator_class, mock_primary_client):
        mock_validator = MagicMock()
        mock_validator.validate_all_permissions.return_value = (
            False,
            {"cluster": ["err one"]},
        )
        mock_validator.generate_permission_report.return_value = "Error report"
        mock_validator_class.return_value = mock_validator
        with pytest.raises(ValidationError) as exc_info:
            validate_rbac_permissions(mock_primary_client)
        assert str(exc_info.value) == "RBAC permission validation failed on primary hub. See report above for details."

    @pytest.mark.parametrize(
        ("primary_skip", "secondary_skip", "expected_secondary"),
        [
            (False, True, True),
            (True, False, False),
            (False, None, False),
            (True, None, True),
        ],
    )
    def test_secondary_skip_observability_overrides_or_falls_back(
        self,
        mock_primary_client,
        mock_secondary_client,
        monkeypatch,
        primary_skip,
        secondary_skip,
        expected_secondary,
    ):
        calls = []
        monkeypatch.setattr(
            rbac_validator,
            "_validate_hub",
            lambda hub_role, client, **kwargs: calls.append((hub_role, kwargs)),
        )
        kwargs = {"skip_observability": primary_skip}
        if secondary_skip is not None:
            kwargs["secondary_skip_observability"] = secondary_skip
        validate_rbac_permissions(mock_primary_client, mock_secondary_client, **kwargs)
        assert [c[0] for c in calls] == ["primary", "secondary"]
        assert calls[0][1]["skip_observability"] is primary_skip
        assert calls[1][1]["skip_observability"] is expected_secondary

    @pytest.mark.parametrize("obs_hub", ["primary", "secondary"])
    def test_asymmetric_observability_passes_and_skips_missing_hub_ssars(self, obs_hub):
        """When only one hub has Observability, RBAC validation succeeds and checks Observability only there."""
        primary = MagicMock()
        primary.context = "primary-hub"
        primary.core_v1.api_client = "primary-api"
        primary.namespace_exists.side_effect = lambda ns: (ns != OBSERVABILITY_NAMESPACE) or (obs_hub == "primary")

        secondary = MagicMock()
        secondary.context = "secondary-hub"
        secondary.core_v1.api_client = "secondary-api"
        secondary.namespace_exists.side_effect = lambda ns: (ns != OBSERVABILITY_NAMESPACE) or (obs_hub == "secondary")

        recorded = {"primary-api": [], "secondary-api": []}

        def _make_auth_api(api_client):
            api = MagicMock()

            def _create_ssar(body):
                attrs = body.spec.resource_attributes
                recorded[api_client].append((attrs.group, attrs.resource, attrs.verb, attrs.namespace))
                if api_client != f"{obs_hub}-api" and (
                    attrs.namespace == OBSERVABILITY_NAMESPACE or attrs.group == OBSERVABILITY_API_GROUP
                ):
                    return SimpleNamespace(status=SimpleNamespace(allowed=False, reason="least privilege"))
                return SimpleNamespace(status=SimpleNamespace(allowed=True, reason=None))

            api.create_self_subject_access_review.side_effect = _create_ssar
            return api

        with patch("lib.rbac_validator.k8s_client") as mock_k8s_client:
            mock_k8s_client.V1ResourceAttributes.side_effect = lambda **kw: SimpleNamespace(**kw)
            mock_k8s_client.V1SelfSubjectAccessReviewSpec.side_effect = lambda **kw: SimpleNamespace(**kw)
            mock_k8s_client.V1SelfSubjectAccessReview.side_effect = lambda **kw: SimpleNamespace(**kw)
            mock_k8s_client.AuthorizationV1Api.side_effect = _make_auth_api

            validate_rbac_permissions(
                primary,
                secondary,
                include_decommission=(obs_hub == "primary"),
                skip_observability=(obs_hub != "primary"),
                secondary_skip_observability=(obs_hub != "secondary"),
            )

        non_obs_api = "secondary-api" if obs_hub == "primary" else "primary-api"
        obs_api = f"{obs_hub}-api"
        assert not [
            r for r in recorded[non_obs_api] if r[3] == OBSERVABILITY_NAMESPACE or r[0] == OBSERVABILITY_API_GROUP
        ]
        assert any(r[3] == OBSERVABILITY_NAMESPACE for r in recorded[obs_api])

    @pytest.mark.parametrize("obs_hub", ["primary", "secondary"])
    def test_asymmetric_observability_fails_when_obs_hub_denies_observability_grant(self, obs_hub):
        """Observability grants remain enforced on whichever hub has Observability installed."""
        primary = MagicMock()
        primary.context = "primary-hub"
        primary.core_v1.api_client = "primary-api"
        primary.namespace_exists.side_effect = lambda ns: (ns != OBSERVABILITY_NAMESPACE) or (obs_hub == "primary")

        secondary = MagicMock()
        secondary.context = "secondary-hub"
        secondary.core_v1.api_client = "secondary-api"
        secondary.namespace_exists.side_effect = lambda ns: (ns != OBSERVABILITY_NAMESPACE) or (obs_hub == "secondary")

        def _make_auth_api(api_client):
            api = MagicMock()

            def _create_ssar(body):
                attrs = body.spec.resource_attributes
                if api_client == f"{obs_hub}-api" and (
                    attrs.namespace == OBSERVABILITY_NAMESPACE or attrs.group == OBSERVABILITY_API_GROUP
                ):
                    return SimpleNamespace(status=SimpleNamespace(allowed=False, reason="Missing obs permission"))
                return SimpleNamespace(status=SimpleNamespace(allowed=True, reason=None))

            api.create_self_subject_access_review.side_effect = _create_ssar
            return api

        with patch("lib.rbac_validator.k8s_client") as mock_k8s_client:
            mock_k8s_client.V1ResourceAttributes.side_effect = lambda **kw: SimpleNamespace(**kw)
            mock_k8s_client.V1SelfSubjectAccessReviewSpec.side_effect = lambda **kw: SimpleNamespace(**kw)
            mock_k8s_client.V1SelfSubjectAccessReview.side_effect = lambda **kw: SimpleNamespace(**kw)
            mock_k8s_client.AuthorizationV1Api.side_effect = _make_auth_api

            with pytest.raises(ValidationError, match=f"{obs_hub} hub"):
                validate_rbac_permissions(
                    primary,
                    secondary,
                    skip_observability=(obs_hub != "primary"),
                    secondary_skip_observability=(obs_hub != "secondary"),
                )


class TestValidateDecommissionPermissions:
    """Tests for standalone decommission RBAC validation."""

    @pytest.fixture
    def mock_primary_client(self):
        client = MagicMock()
        client.context = "primary-hub"
        client.namespace_exists = MagicMock(return_value=True)
        return client

    @patch("lib.rbac_validator.RBACValidator")
    def test_validate_decommission_permissions_uses_dedicated_validation_path(
        self, mock_validator_class, mock_primary_client
    ):
        """Standalone decommission should use its dedicated RBAC surface."""
        validator = RBACValidator(mock_primary_client)
        validator.validate_decommission_permissions = MagicMock(return_value=(True, {}))
        mock_validator_class.return_value = validator

        validate_decommission_permissions(mock_primary_client, skip_observability=True)

        mock_validator_class.assert_called_once_with(mock_primary_client)
        validator.validate_decommission_permissions.assert_called_once_with(
            skip_observability=True,
        )

    def test_validate_decommission_permissions_fails_when_managedcluster_get_missing(self, mock_primary_client):
        """Named GET is required on the standalone decommission surface (R4-03 PR D)."""
        validator = RBACValidator(mock_primary_client)

        def check_permission(api_group, resource, verb, namespace=None, name=None):
            if api_group == "cluster.open-cluster-management.io" and resource == "managedclusters" and verb == "get":
                return (False, "Permission denied")
            return (True, "")

        validator.check_permission = MagicMock(side_effect=check_permission)

        with patch("lib.rbac_validator.RBACValidator", return_value=validator):
            with pytest.raises(ValidationError, match="Decommission RBAC permission validation failed"):
                validate_decommission_permissions(mock_primary_client, skip_observability=True)

    def test_validate_decommission_permissions_fails_when_teardown_namespace_permission_missing(
        self, mock_primary_client
    ):
        validator = RBACValidator(mock_primary_client)

        def check_permission(api_group, resource, verb, namespace=None, name=None):
            if namespace == ACM_NAMESPACE and api_group == "" and resource == "pods" and verb == "get":
                return (False, "Permission denied")
            return (True, "")

        validator.check_permission = MagicMock(side_effect=check_permission)

        with patch("lib.rbac_validator.RBACValidator", return_value=validator):
            with pytest.raises(ValidationError, match="Decommission RBAC permission validation failed"):
                validate_decommission_permissions(mock_primary_client, skip_observability=True)

    def test_validate_decommission_permissions_checks_only_teardown_surface(self, mock_primary_client):
        validator = RBACValidator(mock_primary_client)
        validator.check_permission = MagicMock(return_value=(True, ""))

        def namespace_exists(namespace):
            if namespace in {"open-cluster-management-backup", "multicluster-engine"}:
                raise AssertionError(f"unexpected namespace probe: {namespace}")
            return True

        mock_primary_client.namespace_exists.side_effect = namespace_exists

        with patch("lib.rbac_validator.RBACValidator", return_value=validator):
            validate_decommission_permissions(mock_primary_client, skip_observability=False)

        assert (
            call("cluster.open-cluster-management.io", "managedclusters", "get", None)
            in validator.check_permission.call_args_list
        )
        assert (
            call("cluster.open-cluster-management.io", "managedclusters", "delete", None)
            in validator.check_permission.call_args_list
        )
        assert (
            call("operator.open-cluster-management.io", "multiclusterhubs", "list", None)
            in validator.check_permission.call_args_list
        )
        assert (
            call("hive.openshift.io", "clusterdeployments", "list", None) in validator.check_permission.call_args_list
        )
        assert (
            call("hive.openshift.io", "clusterdeployments", "get", None)
            not in validator.check_permission.call_args_list
        )
        assert call("", "pods", "get", OBSERVABILITY_NAMESPACE) in validator.check_permission.call_args_list

    def test_validate_decommission_permissions_default_checks_observability_when_present(self, mock_primary_client):
        """RBACValidator.validate_decommission_permissions() must check observability permissions by
        default (skip_observability defaults to False) when the observability namespace exists.

        Without this assertion, flipping that default to True silently drops the observability
        cluster and namespace permission checks with no test catching it.
        """
        validator = RBACValidator(mock_primary_client)
        validator.check_permission = MagicMock(return_value=(True, ""))

        all_valid, errors = validator.validate_decommission_permissions()

        assert all_valid is True
        calls = validator.check_permission.call_args_list
        assert (
            call(
                "observability.open-cluster-management.io",
                "multiclusterobservabilities",
                "list",
                None,
            )
            in calls
        )
        assert (
            call(
                "observability.open-cluster-management.io",
                "multiclusterobservabilities",
                "delete",
                None,
            )
            in calls
        )
        assert call("", "pods", "get", OBSERVABILITY_NAMESPACE) in calls

    def test_validate_decommission_rbac_succeeds_when_acm_namespace_missing(self, mock_primary_client):
        """Missing ACM namespace on rerun should NOT fail validation (idempotent)."""
        mock_primary_client.namespace_exists.side_effect = lambda ns: {
            "open-cluster-management": False,
            "open-cluster-management-observability": True,
        }.get(ns, False)
        mock_primary_client.check_permission.return_value = (True, None)

        validator = RBACValidator(client=mock_primary_client, role="operator")
        all_valid, errors = validator.validate_decommission_permissions()

        assert all_valid is True
        assert not errors.get("namespaces", [])

    @patch("lib.rbac_validator.k8s_client")
    def test_denied_mco_get_fails_standalone_decommission_permission_validation(
        self, mock_k8s_client, mock_primary_client, caplog
    ):
        """A denied MultiClusterObservability ``get`` must stop the standalone teardown.

        Negative authorization for the one grant the standalone decommission surface adds:
        ``get`` on ``multiclusterobservabilities``. The denial is delivered through the real
        SelfSubjectAccessReview path rather than a stubbed ``check_permission``, so this test
        fails if the standalone permission table stops asking for that grant.

        What the validator asks is deliberately NOT a per-object question:
        ``RBACValidator.check_permission`` builds its ``V1ResourceAttributes`` from verb,
        resource, subresource, group and namespace only, so this is a CLUSTER-SCOPED,
        collection-wide ``get`` review. That is the right question to ask -- the shipped
        ClusterRole grants ``get`` on ``multiclusterobservabilities`` with no
        ``resourceNames``, so the collection-wide answer covers the strict named GET the
        teardown issues before its delete and again for its final absence proof.

        Two properties are pinned:

        1. the cluster-scoped (``namespace`` is ``None``) ``get`` review for the MCO
           resource is actually issued, and the denial raises ``ValidationError``;
        2. the operator-facing report names the denied verb and resource but leaks no raw API
           body -- only the SSAR ``reason`` is surfaced.

        What the raised ``ValidationError`` then costs the standalone entry point is NOT
        asserted here: this function has no delete path of its own, so "no delete reached the
        client" would be vacuous. The fail-closed behaviour is covered by
        ``tests/test_main.py::TestDecommissionAndSetupHelpers::test_run_decommission_returns_false_when_rbac_validation_fails``,
        which proves ``acm_switchover.run_decommission`` returns ``False`` and never even
        constructs ``Decommission`` when this validation raises.
        """
        reviews: list[tuple] = []

        mock_k8s_client.V1ResourceAttributes.side_effect = lambda **kwargs: SimpleNamespace(**kwargs)
        mock_k8s_client.V1SelfSubjectAccessReviewSpec.side_effect = lambda **kwargs: SimpleNamespace(**kwargs)
        mock_k8s_client.V1SelfSubjectAccessReview.side_effect = lambda **kwargs: SimpleNamespace(**kwargs)

        def create_self_subject_access_review(body):
            attrs = body.spec.resource_attributes
            reviews.append((attrs.group, attrs.resource, attrs.verb, attrs.namespace))
            allowed = not (attrs.resource == MULTICLUSTEROBSERVABILITIES_PLURAL and attrs.verb == "get")
            return SimpleNamespace(
                status=SimpleNamespace(
                    allowed=allowed,
                    reason=None if allowed else "Permission denied",
                    # Stand-in for the raw API payload the SSAR response carries. It must never
                    # reach the operator-facing report.
                    evaluation_error=_RAW_SSAR_BODY_SENTINEL,
                )
            )

        authorization_api = MagicMock()
        authorization_api.create_self_subject_access_review.side_effect = create_self_subject_access_review
        mock_k8s_client.AuthorizationV1Api.return_value = authorization_api

        with caplog.at_level(logging.ERROR, logger="lib.rbac_validator"):
            with pytest.raises(ValidationError, match="Decommission RBAC permission validation failed"):
                validate_decommission_permissions(mock_primary_client, skip_observability=False)

        # Cluster-scoped, collection-wide: namespace is None and no object name is asked
        # for, which is the authorization question the named GET actually depends on.
        assert (
            OBSERVABILITY_API_GROUP,
            MULTICLUSTEROBSERVABILITIES_PLURAL,
            "get",
            None,
        ) in reviews

        report = caplog.text
        assert (
            f"Missing decommission permission: get {OBSERVABILITY_API_GROUP}/{MULTICLUSTEROBSERVABILITIES_PLURAL}"
            in report
        )
        assert "Permission denied" in report
        assert _RAW_SSAR_BODY_SENTINEL not in report

    @pytest.mark.parametrize(
        ("api_group", "resource", "verb"),
        [
            (CSV_API_GROUP, CSV_PLURAL, "get"),
            (CSV_API_GROUP, CSV_PLURAL, "list"),
            ("apps", "deployments", "get"),
            ("apps", "replicasets", "get"),
        ],
    )
    def test_validate_decommission_permissions_fails_when_measured_acm_read_denied(
        self, mock_primary_client, caplog, api_group, resource, verb
    ):
        """Every ACM-namespace read the teardown measurably issues must gate decommission.

        The E4/E6 request measurement showed the teardown reading ClusterServiceVersions
        (list, then a named get), the operator Deployment and its ReplicaSet in
        ``open-cluster-management``. A denial of any one of them must stop standalone
        decommission before any delete, naming the permission it lacks.
        """
        validator = RBACValidator(mock_primary_client)

        def check_permission(checked_group, checked_resource, checked_verb, namespace=None, name=None):
            if (
                namespace == ACM_NAMESPACE
                and checked_group == api_group
                and checked_resource == resource
                and checked_verb == verb
            ):
                return (False, "Permission denied")
            return (True, "")

        validator.check_permission = MagicMock(side_effect=check_permission)

        with caplog.at_level(logging.ERROR, logger="lib.rbac_validator"):
            with patch("lib.rbac_validator.RBACValidator", return_value=validator):
                with pytest.raises(ValidationError, match="Decommission RBAC permission validation failed"):
                    validate_decommission_permissions(mock_primary_client, skip_observability=True)

        group_name = api_group if api_group else "core"
        assert f"Missing decommission permission in {ACM_NAMESPACE}: {verb} {group_name}/{resource}" in caplog.text

    def test_decommission_namespace_table_requires_the_measured_acm_reads(self):
        """The ACM-namespace decommission table is the single authority for those reads.

        Pinned as a literal so a dropped or renamed entry fails here rather than silently
        removing an authorization question both validator paths depend on.
        """
        assert RBACValidator.DECOMMISSION_NAMESPACE_PERMISSIONS[ACM_NAMESPACE] == [
            ("", "pods", ["get", "list"]),
            (CSV_API_GROUP, CSV_PLURAL, ["get", "list"]),
            ("apps", "deployments", ["get"]),
            ("apps", "replicasets", ["get"]),
        ]

    def test_decommission_cluster_table_requires_multiclusterhub_named_get(self):
        """The standalone teardown reads the MultiClusterHub by name before and after deleting it."""
        mch_entry = next(
            entry for entry in RBACValidator.DECOMMISSION_CLUSTER_PERMISSIONS if entry[1] == "multiclusterhubs"
        )

        assert mch_entry == (
            "operator.open-cluster-management.io",
            "multiclusterhubs",
            ["get", "list", "delete"],
        )

    def test_legacy_decommission_permissions_table_stays_delete_only(self):
        """The legacy integrated table must not grow reads that the namespace table now owns."""
        assert RBACValidator.DECOMMISSION_PERMISSIONS == [
            ("cluster.open-cluster-management.io", "managedclusters", ["delete"]),
            ("operator.open-cluster-management.io", "multiclusterhubs", ["delete"]),
            (
                "observability.open-cluster-management.io",
                "multiclusterobservabilities",
                ["delete"],
            ),
        ]

    def test_measured_reads_are_never_granted_write_or_watch_verbs(self):
        """The three new resources are read-only everywhere, in every decommission table."""
        measured_resources = {CSV_PLURAL, "deployments", "replicasets"}
        entries = [
            *RBACValidator.DECOMMISSION_CLUSTER_PERMISSIONS,
            *RBACValidator.DECOMMISSION_PERMISSIONS,
        ]
        for namespace_entries in RBACValidator.DECOMMISSION_NAMESPACE_PERMISSIONS.values():
            entries.extend(namespace_entries)

        offending = {
            (resource, verb)
            for _api_group, resource, verbs in entries
            for verb in verbs
            if resource in measured_resources and verb not in {"get", "list"}
        }

        assert not offending, f"Non-read verbs on measured decommission reads: {sorted(offending)}"

    def test_validator_role_never_reaches_the_decommission_surface(self):
        """No validator instance can sweep the decommission tables at all."""
        client = MagicMock()
        client.context = "primary-hub"
        validator = RBACValidator(client, role="validator")

        with pytest.raises(ValueError, match="only applicable to the operator role"):
            validator.validate_decommission_permissions()

    @patch("lib.rbac_validator.k8s_client")
    def test_denied_mch_get_fails_standalone_decommission_permission_validation(
        self, mock_k8s_client, mock_primary_client, caplog
    ):
        """A denied MultiClusterHub ``get`` must stop the standalone teardown.

        The teardown reads the MultiClusterHub by name before deleting it and again to prove
        its absence. The denial is delivered through the real SelfSubjectAccessReview path, so
        this fails if ``DECOMMISSION_CLUSTER_PERMISSIONS`` stops asking for that grant.
        """
        reviews = []

        mock_k8s_client.V1ResourceAttributes.side_effect = lambda **kwargs: SimpleNamespace(**kwargs)
        mock_k8s_client.V1SelfSubjectAccessReviewSpec.side_effect = lambda **kwargs: SimpleNamespace(**kwargs)
        mock_k8s_client.V1SelfSubjectAccessReview.side_effect = lambda **kwargs: SimpleNamespace(**kwargs)

        def create_self_subject_access_review(body):
            attrs = body.spec.resource_attributes
            reviews.append((attrs.group, attrs.resource, attrs.verb, attrs.namespace))
            allowed = not (attrs.resource == "multiclusterhubs" and attrs.verb == "get")
            return SimpleNamespace(
                status=SimpleNamespace(
                    allowed=allowed,
                    reason=None if allowed else "Permission denied",
                    evaluation_error=_RAW_SSAR_BODY_SENTINEL,
                )
            )

        authorization_api = MagicMock()
        authorization_api.create_self_subject_access_review.side_effect = create_self_subject_access_review
        mock_k8s_client.AuthorizationV1Api.return_value = authorization_api

        with caplog.at_level(logging.ERROR, logger="lib.rbac_validator"):
            with pytest.raises(ValidationError, match="Decommission RBAC permission validation failed"):
                validate_decommission_permissions(mock_primary_client, skip_observability=True)

        assert ("operator.open-cluster-management.io", "multiclusterhubs", "get", None) in reviews

        report = caplog.text
        assert "Missing decommission permission: get operator.open-cluster-management.io/multiclusterhubs" in report
        assert "Permission denied" in report
        assert _RAW_SSAR_BODY_SENTINEL not in report


class TestIntegratedDecommissionNamespacePermissions:
    """The integrated preflight path must validate the same decommission namespace reads."""

    @pytest.fixture
    def validator(self):
        client = MagicMock()
        client.context = "primary-hub"
        client.namespace_exists = MagicMock(return_value=True)
        return RBACValidator(client)

    @pytest.mark.parametrize(
        ("api_group", "resource", "verb"),
        [
            (CSV_API_GROUP, CSV_PLURAL, "get"),
            (CSV_API_GROUP, CSV_PLURAL, "list"),
            ("apps", "deployments", "get"),
            ("apps", "replicasets", "get"),
        ],
    )
    def test_validate_all_permissions_with_decommission_fails_when_measured_acm_read_denied(
        self, validator, api_group, resource, verb
    ):
        """``include_decommission=True`` must fail when a measured ACM-namespace read is denied.

        The integrated preflight promises the same decommission authorization verdict the
        standalone path gives. Without the namespace table wired into it, this denial passes
        preflight and only surfaces as a 403 mid-teardown.
        """

        def check_permission(checked_group, checked_resource, checked_verb, namespace=None, name=None):
            if (
                namespace == ACM_NAMESPACE
                and checked_group == api_group
                and checked_resource == resource
                and checked_verb == verb
            ):
                return (False, "Permission denied")
            return (True, "")

        validator.check_permission = MagicMock(side_effect=check_permission)

        all_valid, all_errors = validator.validate_all_permissions(include_decommission=True)

        group_name = api_group if api_group else "core"
        assert all_valid is False
        assert all_errors["namespaces"] == [
            f"Missing permission in {ACM_NAMESPACE}: {verb} {group_name}/{resource} - Permission denied"
        ]

    @pytest.mark.parametrize("namespace", [ACM_NAMESPACE, OBSERVABILITY_NAMESPACE])
    def test_a_denied_overlapping_pod_read_is_reported_once(self, validator, namespace):
        """The decommission table repeats the baseline Pod reads; the denial is one error.

        Both tables require ``pods`` ``get``/``list`` in the ACM and observability
        namespaces. Extending the required list blindly reported the same denial twice,
        which reads as two distinct missing grants in the operator-facing report.
        """

        def check_permission(checked_group, checked_resource, checked_verb, checked_namespace=None, name=None):
            if checked_namespace == namespace and checked_resource == "pods" and checked_verb == "get":
                return (False, "Permission denied")
            return (True, "")

        validator.check_permission = MagicMock(side_effect=check_permission)

        all_valid, all_errors = validator.validate_all_permissions(include_decommission=True)

        assert all_valid is False
        assert all_errors["namespaces"] == [f"Missing permission in {namespace}: get core/pods - Permission denied"]

    def test_validate_all_permissions_with_decommission_checks_exact_permission_set(self, validator):
        """The integrated decommission sweep is the baseline surface plus the decommission tables.

        Built from the live tables, so a table entry that stops being checked - or a namespace
        the decommission table owns but the baseline table does not - fails here.
        """
        validator.check_permission = MagicMock(return_value=(True, ""))

        all_valid, all_errors = validator.validate_all_permissions(include_decommission=True)

        assert all_valid is True
        assert all_errors == {}

        expected = {
            (api_group, resource, verb, None)
            for table in (
                RBACValidator.OPERATOR_CLUSTER_PERMISSIONS,
                RBACValidator.DECOMMISSION_PERMISSIONS,
            )
            for api_group, resource, verbs in table
            for verb in verbs
        } | {
            (api_group, resource, verb, namespace)
            for table in (
                RBACValidator.OPERATOR_HUB_NAMESPACE_PERMISSIONS,
                RBACValidator.DECOMMISSION_NAMESPACE_PERMISSIONS,
            )
            for namespace, entries in table.items()
            for api_group, resource, verbs in entries
            for verb in verbs
        }
        actual = {
            (c.args[0], c.args[1], c.args[2], c.args[3] if len(c.args) >= 4 else None)
            for c in validator.check_permission.call_args_list
        }

        assert actual == expected, (
            f"Integrated decommission permission set mismatch.\n"
            f"  Missing: {sorted(expected - actual)}\n"
            f"  Unexpected: {sorted(actual - expected)}"
        )

    def test_validate_all_permissions_without_decommission_omits_the_measured_acm_reads(self, validator):
        """Least privilege: ordinary preflight must not require the teardown-only reads."""
        validator.check_permission = MagicMock(return_value=(True, ""))

        validator.validate_all_permissions(include_decommission=False)

        acm_resources = {
            c.args[1]
            for c in validator.check_permission.call_args_list
            if len(c.args) >= 4 and c.args[3] == ACM_NAMESPACE
        }

        assert acm_resources == {"pods"}

    def test_validator_role_decommission_is_rejected_before_any_namespace_check(self):
        """The validator-role rejection fires before a single namespaced review is issued."""
        client = MagicMock()
        client.context = "primary-hub"
        client.namespace_exists = MagicMock(return_value=True)
        validator = RBACValidator(client, role="validator")
        validator.check_permission = MagicMock(return_value=(True, ""))

        with pytest.raises(ValueError, match="not valid for the validator role"):
            validator.validate_all_permissions(include_decommission=True)

        assert not [c for c in validator.check_permission.call_args_list if len(c.args) >= 4 and c.args[3] is not None]

    def test_validate_namespace_permissions_rejects_decommission_for_validator_role(self):
        """Direct callers get the same explicit rejection rather than a silent skip."""
        client = MagicMock()
        client.context = "primary-hub"
        client.namespace_exists = MagicMock(return_value=True)
        validator = RBACValidator(client, role="validator")

        with pytest.raises(ValueError, match="not valid for the validator role"):
            validator.validate_namespace_permissions(include_decommission=True)


class TestImportSecretReadExtension:
    """#628: the opt-in extension that grants the operator cluster-wide get on Secrets."""

    @pytest.fixture
    def validator(self):
        client = MagicMock()
        client.namespace_exists = MagicMock(return_value=True)
        return RBACValidator(client)

    @staticmethod
    def _deny_secret_get(validator, namespaces=(None,)):
        def check_permission(api_group, resource, verb, namespace=None, name=None):
            if (api_group, resource, verb) == ("", "secrets", "get") and namespace in namespaces:
                return (False, "Permission denied")
            return (True, "")

        validator.check_permission = MagicMock(side_effect=check_permission)

    def test_cluster_wide_read_is_checked_only_when_requested(self, validator):
        self._deny_secret_get(validator)

        assert validator.validate_cluster_permissions() == (True, [])
        valid, errors = validator.validate_cluster_permissions(include_import_secret_read=True)
        assert valid is False
        assert errors == ["Missing import Secret read permission: get core/secrets - Permission denied"]

    def test_validator_role_refuses_the_extension(self):
        validator = RBACValidator(MagicMock(), role="validator")
        with pytest.raises(ValueError, match="include_import_secret_read"):
            validator.validate_cluster_permissions(include_import_secret_read=True)

    def test_cached_summary_keeps_the_extension_apart(self, validator):
        self._deny_secret_get(validator)

        assert validator.validate_all_permissions()[0] is True
        assert validator.validate_all_permissions(include_import_secret_read=True)[0] is False

    def test_report_names_the_extension_and_how_to_apply_it(self, validator):
        self._deny_secret_get(validator)

        report = validator.generate_permission_report(include_import_secret_read=True)

        assert "deploy/rbac/extensions/import-secret-read/" in report
        assert "rbac.includeImportSecretReadClusterRole=true" in report

    def test_namespace_reviews_report_each_denied_namespace(self, validator):
        self._deny_secret_get(validator, namespaces=("spoke-b",))

        valid, errors = validator.validate_import_secret_read_permissions(["spoke-a", "spoke-b"])

        assert valid is False
        assert errors == ["Missing import Secret read permission in spoke-b: get core/secrets - Permission denied"]
        assert validator.check_permission.call_args_list == [
            call("", "secrets", "get", "spoke-a"),
            call("", "secrets", "get", "spoke-b"),
        ]
        validator.client.namespace_exists.assert_not_called()

    def test_namespace_reviews_without_namespaces_check_nothing(self, validator):
        validator.check_permission = MagicMock()

        assert validator.validate_import_secret_read_permissions([]) == (True, [])
        validator.check_permission.assert_not_called()

    def test_namespace_reviews_refuse_the_validator_role(self):
        validator = RBACValidator(MagicMock(), role="validator")
        with pytest.raises(ValueError, match="operator role"):
            validator.validate_import_secret_read_permissions(["spoke-a"])

    def test_the_checks_and_the_parity_name_share_one_table(self):
        # The checks read the table under a name CodeQL does not class as sensitive; the
        # collection parity test compares the other name. Both must stay the same list.
        assert RBACValidator.IMPORT_SECRET_READ_PERMISSIONS is RBACValidator.IMPORT_READ_EXTENSION_PERMISSIONS


@pytest.mark.parametrize(
    ("namespace_status", "review", "expected", "review_count"),
    [
        (200, "allowed", ("validated", []), 6),
        (200, "denied", ("permission_denied", [("patch", "apps", "deployments")]), 6),
        (404, None, ("agent_namespace_missing", []), 0),
        (403, None, ("agent_namespace_forbidden", []), 0),
        (401, None, ("http_401", []), 0),
        (500, None, ("http_500", []), 0),
        (0, None, ("unreachable", []), 0),
        ("connection", None, ("unreachable", []), 0),
        (200, "no-status", ("review_failed", []), 1),
        (200, "no-allowed", ("review_failed", []), 1),
        (200, "review-error", ("review_failed", []), 1),
        (200, "review-403", ("http_403", []), 1),
        (200, "review-404", ("http_404", []), 1),
        (200, "review-500", ("http_500", []), 1),
    ],
)
def test_spoke_rbac_probes_namespace_and_exact_operator_reviews(
    namespace_status, review, expected, review_count, caplog
):
    from kubernetes import client
    from urllib3.exceptions import MaxRetryError

    api_client = MagicMock()
    sentinel = "raw fake spoke response"
    permissions = RBACValidator.OPERATOR_MANAGED_CLUSTER_NAMESPACE_PERMISSIONS

    def read_namespace(*_args, **_kwargs):
        logging.getLogger("kubernetes.client.rest").debug(sentinel)
        if namespace_status == "connection":
            raise MaxRetryError(None, "/api")
        if namespace_status != 200:
            raise ApiException(status=namespace_status, reason=sentinel)
        return SimpleNamespace(metadata=SimpleNamespace(name=MANAGED_CLUSTER_AGENT_NAMESPACE))

    def submit_review(body, **_kwargs):
        logging.getLogger("kubernetes.client.rest").debug(sentinel)
        if review and review.startswith("review-") and review != "review-error":
            raise ApiException(status=int(review.removeprefix("review-")), reason=sentinel)
        if review == "review-error":
            raise ValueError(sentinel)
        if review == "no-status":
            return SimpleNamespace(status=None)
        if review == "no-allowed":
            return SimpleNamespace(status=SimpleNamespace(allowed=None))
        attrs = body.spec.resource_attributes
        denied = review == "denied" and (attrs.verb, attrs.resource) == ("patch", "deployments")
        return SimpleNamespace(status=SimpleNamespace(allowed=not denied, reason=sentinel))

    with (
        patch.object(client, "CoreV1Api") as core,
        patch.object(client, "AuthorizationV1Api") as auth,
        caplog.at_level(logging.DEBUG),
    ):
        core.return_value.read_namespace.side_effect = read_namespace
        ssar = auth.return_value.create_self_subject_access_review
        ssar.side_effect = submit_review
        assert rbac_validator.probe_managed_cluster_rbac(api_client, permissions, 17) == expected

    core.assert_called_once_with(api_client)
    core.return_value.read_namespace.assert_called_once_with(MANAGED_CLUSTER_AGENT_NAMESPACE, _request_timeout=17)
    assert ssar.call_count == review_count
    if review_count:
        auth.assert_called_once_with(api_client)
    if review_count == 6:
        assert [
            (attrs.group or "", attrs.resource, attrs.verb, attrs.namespace, attrs.name)
            for request in ssar.call_args_list
            for attrs in [request.args[0].spec.resource_attributes]
        ] == [
            (group, resource, verb, namespace, None)
            for namespace, rows in permissions.items()
            for group, resource, verbs in rows
            for verb in verbs
        ]
    assert all(request.kwargs == {"_request_timeout": 17} for request in ssar.call_args_list)
    assert sentinel not in caplog.text


class TestNamedObjectReviews:
    """#694: the observability Secret rule names `thanos-object-storage`; its review must name it too."""

    @staticmethod
    def _shipped_rbac(reviews):
        """SelfSubjectAccessReview stand-in with Kubernetes semantics for the shipped hub Roles.

        Nothing in the backup namespace grants Secrets or ConfigMaps, and the observability Secret
        rule carries resourceNames, so an unnamed review of it is denied.
        """

        def review(body):
            attrs = body.spec.resource_attributes
            reviews.append(attrs)
            if attrs.namespace == BACKUP_NAMESPACE and attrs.resource in {"secrets", "configmaps"}:
                allowed = False
            elif attrs.namespace == OBSERVABILITY_NAMESPACE and attrs.resource == "secrets":
                allowed = attrs.name == "thanos-object-storage"
            else:
                allowed = True
            return SimpleNamespace(status=SimpleNamespace(allowed=allowed, reason=None if allowed else "denied"))

        return review

    @pytest.mark.parametrize("role", ["operator", "validator"])
    def test_shipped_rbac_passes_with_the_named_review(self, role):
        client = MagicMock()
        client.namespace_exists.return_value = True
        reviews = []
        with patch("lib.rbac_validator.k8s_client.AuthorizationV1Api") as api:
            api.return_value.create_self_subject_access_review.side_effect = self._shipped_rbac(reviews)
            valid, errors = RBACValidator(client, role=role).validate_namespace_permissions()

        assert (valid, errors) == (True, [])
        secret_reviews = [(attrs.namespace, attrs.name) for attrs in reviews if attrs.resource == "secrets"]
        assert secret_reviews == [(OBSERVABILITY_NAMESPACE, "thanos-object-storage")]

    def test_denied_named_review_names_the_secret(self):
        client = MagicMock()
        client.namespace_exists.return_value = True
        denied = SimpleNamespace(status=SimpleNamespace(allowed=False, reason="denied"))
        allowed = SimpleNamespace(status=SimpleNamespace(allowed=True, reason=None))
        with patch("lib.rbac_validator.k8s_client.AuthorizationV1Api") as api:
            api.return_value.create_self_subject_access_review.side_effect = lambda body: (
                denied if body.spec.resource_attributes.resource == "secrets" else allowed
            )
            valid, errors = RBACValidator(client).validate_namespace_permissions()

        assert valid is False
        assert errors == [
            f"Missing permission in {OBSERVABILITY_NAMESPACE}: get core/secrets 'thanos-object-storage' - denied"
        ]
