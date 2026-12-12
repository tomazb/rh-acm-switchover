"""Tests for check_rbac.py CLI tool."""

import sys
from unittest.mock import MagicMock, call, patch

import pytest


class TestParseArgs:
    """Tests for CLI argument parsing."""

    def test_default_args(self):
        """Test default argument values."""
        with patch("sys.argv", ["check_rbac.py"]):
            from check_rbac import parse_args

            args = parse_args()
            assert args.context is None
            assert args.role == "operator"
            assert args.verbose is False
            assert args.include_decommission is False
            assert args.include_import_secret_read is False
            assert args.skip_observability is False
            assert args.managed_cluster is False


class TestMain:
    """Tests for main() entry point."""

    @patch("check_rbac.KubeClient")
    @patch("check_rbac.RBACValidator")
    @patch("check_rbac.setup_logging")
    def test_single_context_success(self, mock_logging, mock_rbac_cls, mock_kube_cls):
        """Test successful single-context RBAC validation."""
        mock_validator = MagicMock()
        mock_validator.validate_all_permissions.return_value = (True, [])
        mock_validator.generate_permission_report.return_value = "All OK"
        mock_rbac_cls.return_value = mock_validator

        with patch("sys.argv", ["check_rbac.py", "--context", "test-hub"]):
            from check_rbac import main

            with pytest.raises(SystemExit) as exc_info:
                main()
            assert exc_info.value.code == 0

    @patch("check_rbac.KubeClient")
    @patch("check_rbac.RBACValidator")
    @patch("check_rbac.setup_logging")
    def test_single_context_failure(self, mock_logging, mock_rbac_cls, mock_kube_cls):
        """Test failed single-context RBAC validation exits with code 1."""
        mock_validator = MagicMock()
        mock_validator.validate_all_permissions.return_value = (False, ["missing perm"])
        mock_validator.generate_permission_report.return_value = "FAILED"
        mock_rbac_cls.return_value = mock_validator

        with patch("sys.argv", ["check_rbac.py", "--context", "test-hub"]):
            from check_rbac import main

            with pytest.raises(SystemExit) as exc_info:
                main()
            assert exc_info.value.code == 1

    @patch("check_rbac.KubeClient")
    @patch("check_rbac.RBACValidator")
    @patch("check_rbac.setup_logging")
    def test_dual_hub_success(self, mock_logging, mock_rbac_cls, mock_kube_cls):
        """Test dual-hub mode validates both contexts with role-aware options."""
        primary_client = MagicMock()
        secondary_client = MagicMock()
        mock_kube_cls.side_effect = [primary_client, secondary_client]

        primary_validator = MagicMock()
        primary_validator.validate_all_permissions.return_value = (True, [])
        primary_validator.generate_permission_report.return_value = "PRIMARY OK"

        secondary_validator = MagicMock()
        secondary_validator.validate_all_permissions.return_value = (True, [])
        secondary_validator.generate_permission_report.return_value = "SECONDARY OK"

        mock_rbac_cls.side_effect = [primary_validator, secondary_validator]

        with patch(
            "sys.argv",
            [
                "check_rbac.py",
                "--primary-context",
                "hub1",
                "--secondary-context",
                "hub2",
                "--include-decommission",
            ],
        ):
            from check_rbac import main

            with pytest.raises(SystemExit) as exc_info:
                main()

        assert exc_info.value.code == 0
        assert mock_kube_cls.call_args_list == [call(context="hub1"), call(context="hub2")]
        assert mock_rbac_cls.call_args_list == [
            call(primary_client, role="operator"),
            call(secondary_client, role="operator"),
        ]
        primary_validator.validate_all_permissions.assert_called_once_with(
            include_decommission=True,
            include_import_secret_read=False,
            skip_observability=False,
        )
        secondary_validator.validate_all_permissions.assert_called_once_with(
            include_decommission=False,
            include_import_secret_read=False,
            skip_observability=False,
        )

    @patch("check_rbac.KubeClient")
    @patch("check_rbac.RBACValidator")
    @patch("check_rbac.setup_logging")
    def test_dual_hub_import_secret_read_is_checked_on_the_secondary_only(
        self, mock_logging, mock_rbac_cls, mock_kube_cls
    ):
        """#628: post-activation reads the import Secrets on the new hub, so only it needs the extension."""
        validators = [MagicMock(), MagicMock()]
        for validator in validators:
            validator.validate_all_permissions.return_value = (True, [])
            validator.generate_permission_report.return_value = "OK"
        mock_rbac_cls.side_effect = validators

        argv = ["check_rbac.py", "--primary-context", "hub1", "--secondary-context", "hub2"]
        with patch("sys.argv", argv + ["--include-import-secret-read"]):
            from check_rbac import main

            with pytest.raises(SystemExit) as exc_info:
                main()

        assert exc_info.value.code == 0
        primary, secondary = validators
        primary.validate_all_permissions.assert_called_once_with(
            include_decommission=False, include_import_secret_read=False, skip_observability=False
        )
        secondary.validate_all_permissions.assert_called_once_with(
            include_decommission=False, include_import_secret_read=True, skip_observability=False
        )
        secondary.generate_permission_report.assert_called_once_with(
            include_decommission=False, include_import_secret_read=True, skip_observability=False
        )

    @patch("check_rbac.KubeClient")
    @patch("check_rbac.RBACValidator")
    @patch("check_rbac.setup_logging")
    def test_single_context_passes_import_secret_read(self, mock_logging, mock_rbac_cls, mock_kube_cls):
        validator = MagicMock()
        validator.validate_all_permissions.return_value = (True, [])
        validator.generate_permission_report.return_value = "OK"
        mock_rbac_cls.return_value = validator

        with patch("sys.argv", ["check_rbac.py", "--include-import-secret-read"]):
            from check_rbac import main

            with pytest.raises(SystemExit) as exc_info:
                main()

        assert exc_info.value.code == 0
        validator.validate_all_permissions.assert_called_once_with(
            include_decommission=False, include_import_secret_read=True, skip_observability=False
        )

    @patch("check_rbac.KubeClient")
    @patch("check_rbac.RBACValidator")
    @patch("check_rbac.setup_logging")
    def test_validator_role_with_import_secret_read_rejected(self, mock_logging, mock_rbac_cls, mock_kube_cls, capsys):
        with patch("sys.argv", ["check_rbac.py", "--role", "validator", "--include-import-secret-read"]):
            from check_rbac import main

            with pytest.raises(SystemExit) as exc_info:
                main()

        assert exc_info.value.code == 1
        assert "--include-import-secret-read cannot be used with --role validator" in capsys.readouterr().err
        mock_kube_cls.assert_not_called()

    @patch("check_rbac.KubeClient")
    @patch("check_rbac.RBACValidator")
    @patch("check_rbac.setup_logging")
    def test_managed_cluster_with_import_secret_read_rejected(self, mock_logging, mock_rbac_cls, mock_kube_cls, capsys):
        """A spoke check would silently ignore the hub-only import Secret read."""
        argv = ["check_rbac.py", "--managed-cluster", "--context", "spoke", "--include-import-secret-read"]
        with patch("sys.argv", argv):
            from check_rbac import main

            with pytest.raises(SystemExit) as exc_info:
                main()

        assert exc_info.value.code == 1
        assert "--include-import-secret-read cannot be used with --managed-cluster" in capsys.readouterr().err
        mock_kube_cls.assert_not_called()

    @patch("check_rbac.KubeClient")
    @patch("check_rbac.RBACValidator")
    @patch("check_rbac.setup_logging")
    def test_validator_role_with_decommission_rejected(self, mock_logging, mock_rbac_cls, mock_kube_cls):
        """Test that --role validator --include-decommission exits with error."""
        with patch(
            "sys.argv",
            ["check_rbac.py", "--role", "validator", "--include-decommission"],
        ):
            from check_rbac import main

            with pytest.raises(SystemExit) as exc_info:
                main()
            assert exc_info.value.code == 1
            # KubeClient should never be instantiated for this case
            mock_kube_cls.assert_not_called()

    @pytest.mark.parametrize("extra_args", [[], ["--context", "spoke"]], ids=["no-context", "with-context"])
    @patch("check_rbac.KubeClient")
    @patch("check_rbac.RBACValidator")
    @patch("check_rbac.setup_logging")
    def test_managed_cluster_with_both_hub_contexts_rejected(
        self, mock_logging, mock_rbac_cls, mock_kube_cls, capsys, extra_args
    ):
        """--managed-cluster with both hub flags took the dual-hub branch and exited 0 unchecked (#433).

        --context does not change that: the dual-hub branch runs whenever both hub flags are set.
        """
        mock_validator = MagicMock()
        mock_validator.validate_all_permissions.return_value = (True, {})
        mock_validator.generate_permission_report.return_value = ""
        mock_rbac_cls.return_value = mock_validator

        with patch(
            "sys.argv",
            ["check_rbac.py", "--managed-cluster", "--primary-context", "hub1", "--secondary-context", "hub2"]
            + extra_args,
        ):
            from check_rbac import main

            with pytest.raises(SystemExit) as exc_info:
                main()

        assert exc_info.value.code == 1
        assert "--managed-cluster cannot be combined with both" in capsys.readouterr().err
        mock_kube_cls.assert_not_called()
        mock_validator.validate_managed_cluster_permissions.assert_not_called()

    @patch("check_rbac.KubeClient")
    @patch("check_rbac.RBACValidator")
    @patch("check_rbac.setup_logging")
    def test_managed_cluster_mode(self, mock_logging, mock_rbac_cls, mock_kube_cls, capsys):
        """Test managed cluster validation path."""
        mock_validator = MagicMock()
        mock_validator.validate_managed_cluster_permissions.return_value = (True, [])
        mock_rbac_cls.return_value = mock_validator

        with patch("sys.argv", ["check_rbac.py", "--managed-cluster"]):
            from check_rbac import main

            with pytest.raises(SystemExit) as exc_info:
                main()
            assert exc_info.value.code == 0
            captured = capsys.readouterr()
            assert "ALL PERMISSIONS VALIDATED" in captured.out

    @patch("check_rbac.KubeClient")
    @patch("check_rbac.RBACValidator")
    @patch("check_rbac.setup_logging")
    def test_managed_cluster_failure_shows_errors(self, mock_logging, mock_rbac_cls, mock_kube_cls, capsys):
        """Test managed cluster validation failure output."""
        mock_validator = MagicMock()
        mock_validator.validate_managed_cluster_permissions.return_value = (
            False,
            ["missing get on pods"],
        )
        mock_rbac_cls.return_value = mock_validator

        with patch("sys.argv", ["check_rbac.py", "--managed-cluster"]):
            from check_rbac import main

            with pytest.raises(SystemExit) as exc_info:
                main()
            assert exc_info.value.code == 1
            captured = capsys.readouterr()
            assert "PERMISSION VALIDATION FAILED" in captured.out
            assert "missing get on pods" in captured.out

    @patch("check_rbac.KubeClient")
    @patch("check_rbac.setup_logging")
    def test_managed_cluster_forbidden_namespace_read_reports_reapply(
        self, mock_logging, mock_kube_cls, capsys, caplog
    ):
        """An identity whose Role predates the Namespace read gets a report, not a runtime error (#433)."""
        from kubernetes.client.rest import ApiException

        mock_kube_cls.return_value.namespace_exists.side_effect = ApiException(status=403, reason="Forbidden")

        with patch("sys.argv", ["check_rbac.py", "--managed-cluster"]):
            from check_rbac import main

            with pytest.raises(SystemExit) as exc_info:
                main()

        assert exc_info.value.code == 1
        out = capsys.readouterr().out
        assert "PERMISSION VALIDATION FAILED" in out
        assert "get core/namespaces (agent_namespace_forbidden)" in out
        # The policy runs on the governing hub; re-applying the shipped file is safe only where
        # the policy there is that file, unchanged (#433 review rounds 1 and 2).
        assert "on the hub that governs this managed cluster" in out
        assert "kubectl --context <governing-hub> apply -f deploy/acm-policies/policy-managed-cluster-rbac.yaml" in out
        assert "re-apply it only where the policy there is this file, unchanged" in out
        assert out.index("only where the policy there is this file, unchanged") < out.index("kubectl --context")
        assert "without resourceNames" in out
        assert "re-apply after upgrading" not in out
        assert "already runs in enforce mode" not in out
        assert "docs/deployment/rbac-requirements.md#managed-cluster-spoke-rbac" in out
        assert "rbac-deployment.md#managed-cluster-rbac" not in out
        assert not [record for record in caplog.records if "Error during RBAC validation" in record.getMessage()]

    @patch("check_rbac.KubeClient", side_effect=Exception("connection refused"))
    @patch("check_rbac.setup_logging")
    def test_exception_during_validation(self, mock_logging, mock_kube_cls):
        """Test graceful handling of unexpected exceptions."""
        with patch("sys.argv", ["check_rbac.py", "--context", "bad-hub"]):
            from check_rbac import main

            with pytest.raises(SystemExit) as exc_info:
                main()
            assert exc_info.value.code == 1
