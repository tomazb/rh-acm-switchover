"""Tests for the acm_rbac_bootstrap collection module."""

import pytest

from ansible_collections.tomazb.acm_switchover.plugins.modules.acm_rbac_bootstrap import (
    expand_rbac_role_targets,
    main,
    select_rbac_assets,
)


def test_select_rbac_assets_for_decommission():
    assets = select_rbac_assets(role="operator", include_decommission=True)
    assert "deploy/rbac/clusterrole.yaml" in assets
    assert any("decommission" in path for path in assets)


def test_base_assets_returned_without_decommission():
    """Base assets should be returned when decommission is False."""
    assets = select_rbac_assets(role="operator", include_decommission=False)
    assert len(assets) == 6
    assert "deploy/rbac/namespace.yaml" in assets
    assert "deploy/rbac/serviceaccount.yaml" in assets
    assert "deploy/rbac/role.yaml" in assets
    assert "deploy/rbac/rolebinding.yaml" in assets
    assert "deploy/rbac/clusterrole.yaml" in assets
    assert "deploy/rbac/clusterrolebinding.yaml" in assets
    # Decommission assets should not be present
    assert all("decommission" not in path for path in assets)


def test_validator_role_returns_base_assets():
    assets = select_rbac_assets(role="validator", include_decommission=False)
    assert len(assets) == 6
    assert "deploy/rbac/serviceaccount.yaml" in assets


def test_both_role_returns_base_assets_and_expands_targets():
    assets = select_rbac_assets(role="both", include_decommission=False)

    assert len(assets) == 6
    assert expand_rbac_role_targets("both") == ["operator", "validator"]


def test_both_role_allows_decommission_assets():
    assets = select_rbac_assets(role="both", include_decommission=True)

    assert any("decommission" in path for path in assets)


def test_validator_role_rejects_decommission_assets():
    with pytest.raises(ValueError, match="include_decommission"):
        select_rbac_assets(role="validator", include_decommission=True)


def test_invalid_role_is_rejected():
    with pytest.raises(ValueError, match="Invalid RBAC role"):
        select_rbac_assets(role="admin", include_decommission=False)


def test_main_maps_invalid_role_combination_to_fail_json(monkeypatch):
    captured = {}

    class FakeModule:
        def __init__(self, *args, **kwargs):
            self.params = {
                "role": "validator",
                "include_decommission": True,
                "generate_kubeconfigs": False,
            }

        def exit_json(self, **kwargs):
            raise AssertionError(f"unexpected exit_json: {kwargs}")

        def fail_json(self, **kwargs):
            captured["fail"] = kwargs

    monkeypatch.setattr(
        "ansible_collections.tomazb.acm_switchover.plugins.modules.acm_rbac_bootstrap.AnsibleModule",
        FakeModule,
    )

    main()

    assert captured["fail"] == {"msg": "include_decommission is only valid for the operator role or both."}


# #628: the opt-in import Secret read extension, on the decommission extension's pattern.
IMPORT_SECRET_READ_ASSETS = [
    "deploy/rbac/extensions/import-secret-read/clusterrole.yaml",
    "deploy/rbac/extensions/import-secret-read/clusterrolebinding.yaml",
]


@pytest.mark.parametrize("role", ["operator", "both"])
def test_import_secret_read_assets_follow_the_base_assets(role):
    assets = select_rbac_assets(role=role, include_decommission=False, include_import_secret_read=True)

    assert assets[:6] == select_rbac_assets(role=role, include_decommission=False)
    assert assets[6:] == IMPORT_SECRET_READ_ASSETS


def test_import_secret_read_assets_are_off_by_default():
    assets = select_rbac_assets(role="operator", include_decommission=True)

    assert all("import-secret-read" not in path for path in assets)


def test_validator_role_rejects_import_secret_read_assets():
    with pytest.raises(ValueError, match="include_import_secret_read"):
        select_rbac_assets(role="validator", include_decommission=False, include_import_secret_read=True)


def test_main_plans_import_secret_read_assets(monkeypatch):
    captured = {}

    class FakeModule:
        def __init__(self, *args, **kwargs):
            captured["argument_spec"] = kwargs["argument_spec"]
            self.params = {
                "role": "operator",
                "include_decommission": False,
                "include_import_secret_read": True,
                "generate_kubeconfigs": False,
            }

        def exit_json(self, **kwargs):
            captured["exit"] = kwargs

        def fail_json(self, **kwargs):
            raise AssertionError(f"unexpected fail_json: {kwargs}")

    monkeypatch.setattr(
        "ansible_collections.tomazb.acm_switchover.plugins.modules.acm_rbac_bootstrap.AnsibleModule",
        FakeModule,
    )

    main()

    assert captured["argument_spec"]["include_import_secret_read"] == {"type": "bool", "default": False}
    assert captured["exit"]["assets"][-2:] == IMPORT_SECRET_READ_ASSETS
