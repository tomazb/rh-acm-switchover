"""#628: preflight proves the opt-in import Secret read on the new hub for mapped clusters."""

from unittest.mock import Mock, patch

import pytest

from lib.exceptions import ValidationError
from lib.rbac_validator import RBACValidator
from lib.strict_read import StrictReadOutcome
from modules.preflight.import_secret_read import ImportSecretReadValidator
from modules.preflight.reporter import ValidationReporter

CHECK = "RBAC Permissions (import Secret read)"


def _cluster(name, url):
    return {"metadata": {"name": name}, "spec": {"managedClusterClientConfigs": [{"url": url}]}}


def _url(name):
    return f"https://{name}.example:6443"


def _merged(*names):
    return {
        "clusters": [{"name": name, "cluster": {"server": _url(name)}} for name in names],
        "contexts": [{"name": name, "context": {"cluster": name, "user": name}} for name in names],
        "users": [{"name": name, "user": {"token": "synthetic-fixture-token"}} for name in names],
    }


@pytest.fixture
def reviews(monkeypatch):
    """Record each access review the validator makes; `denied` holds refused namespaces."""
    calls = []
    denied = set()

    def check_permission(self, api_group, resource, verb, namespace=None):
        calls.append((self.client, self.role, api_group, resource, verb, namespace))
        if namespace in denied:
            return False, "synthetic review reason"
        return True, ""

    monkeypatch.setattr(RBACValidator, "check_permission", check_permission)
    return calls, denied


def _run(secondary, merged, clusters):
    reporter = ValidationReporter()
    ImportSecretReadValidator(reporter).run(secondary, merged, clusters)
    return reporter.results


def test_reviews_each_mapped_cluster_namespace_on_the_secondary_hub(reviews):
    calls, _ = reviews
    secondary = Mock(name="secondary")
    clusters = [_cluster(name, _url(name)) for name in ("c2", "c1", "c3", "local-cluster")]

    results = _run(secondary, _merged("c1", "c2", "local-cluster"), clusters)

    assert calls == [
        (secondary, "operator", "", "secrets", "get", "c1"),
        (secondary, "operator", "", "secrets", "get", "c2"),
    ]
    assert results == [
        {
            "check": CHECK,
            "message": "the secondary hub grants get on the import Secrets of 2 mapped managed cluster(s)",
            "passed": True,
            "critical": False,
        }
    ]


def test_a_denied_read_is_critical_and_names_the_extension(reviews):
    _, denied = reviews
    denied.add("c2")
    clusters = [_cluster(name, _url(name)) for name in ("c1", "c2")]

    (result,) = _run(Mock(), _merged("c1", "c2"), clusters)

    assert result["passed"] is False and result["critical"] is True
    message = result["message"]
    assert message.startswith("the secondary hub does not grant get on Secrets in c2: ")
    assert "Secret <cluster>-import" in message
    assert "ClusterRole acm-switchover-import-secret-read" in message
    assert "setup-rbac.sh --include-import-secret-read" in message
    assert "rbac.includeImportSecretReadClusterRole=true" in message
    assert "include_import_secret_read: true" in message


@pytest.mark.parametrize(
    ("merged", "clusters"),
    [
        (_merged("c1"), []),
        (_merged(), [_cluster("c1", _url("c1"))]),
        (_merged("c1"), [{"metadata": {"name": "c1"}, "spec": {}}]),
        (_merged("local-cluster"), [_cluster("local-cluster", _url("local-cluster"))]),
    ],
    ids=["no-inventory", "no-context", "no-api-url", "local-cluster-only"],
)
def test_no_mapped_cluster_means_no_review_and_no_result(reviews, merged, clusters):
    calls, _ = reviews

    assert _run(Mock(), merged, clusters) == []
    assert calls == []


def test_a_review_that_cannot_complete_is_critical(monkeypatch):
    def check_permission(self, api_group, resource, verb, namespace=None):
        raise ValidationError("Unable to check permission get core/secrets on namespace c1: 500 Internal Server Error")

    monkeypatch.setattr(RBACValidator, "check_permission", check_permission)

    (result,) = _run(Mock(), _merged("c1"), [_cluster("c1", _url("c1"))])

    assert result["passed"] is False and result["critical"] is True
    assert "500 Internal Server Error" in result["message"]


def _coordinator(tmp_path, monkeypatch, *, restore_only=False, skip_rbac=False):
    from modules.preflight_coordinator import PreflightValidator

    kubeconfig = tmp_path / "spokes.kubeconfig"
    kubeconfig.write_text(
        "clusters: [{name: c1, cluster: {server: 'https://c1.example:6443'}}]\n"
        "contexts: [{name: c1, context: {cluster: c1, user: c1}}]\n"
        "users: [{name: c1, user: {token: synthetic-fixture-token}}]\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("KUBECONFIG", str(kubeconfig))
    primary = Mock(name="primary")
    primary.list_managed_clusters_strict.return_value = StrictReadOutcome.from_items([_cluster("c1", _url("c1"))])
    validator = PreflightValidator(
        None if restore_only else primary,
        Mock(name="secondary"),
        skip_rbac_validation=skip_rbac,
        restore_only=restore_only,
    )
    validator.managed_cluster_rbac_validator = Mock()
    validator.managed_cluster_backup_validator = Mock()
    return validator


@pytest.mark.parametrize(("restore_only", "skip_rbac"), [(False, False), (True, False), (False, True)])
def test_the_coordinator_reviews_on_the_secondary_hub_only_when_spoke_rbac_runs(
    tmp_path, monkeypatch, reviews, restore_only, skip_rbac
):
    calls, denied = reviews
    denied.add("c1")
    validator = _coordinator(tmp_path, monkeypatch, restore_only=restore_only, skip_rbac=skip_rbac)

    validator._validate_primary_managed_cluster_inventory()
    validator._validate_managed_cluster_rbac()

    by_check = {result["check"]: result for result in validator.reporter.results}
    if restore_only or skip_rbac:
        assert CHECK not in by_check and calls == []
        return
    assert [call[0] for call in calls] == [validator.secondary]
    assert by_check[CHECK]["passed"] is False and by_check[CHECK]["critical"] is True
    assert validator.reporter.critical_failures()


def test_the_coordinator_skips_the_review_when_the_kubeconfig_does_not_load(tmp_path, monkeypatch, reviews):
    calls, _ = reviews
    validator = _coordinator(tmp_path, monkeypatch)
    (tmp_path / "spokes.kubeconfig").write_text("users: [unterminated\n", encoding="utf-8")

    validator._validate_primary_managed_cluster_inventory()
    with patch.object(validator.import_secret_read_validator, "run") as run:
        validator._validate_managed_cluster_rbac()

    run.assert_not_called()
    assert calls == []
