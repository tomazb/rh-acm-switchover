"""Tests for the acm_argocd_filter module."""

import pytest
import yaml

from ansible_collections.tomazb.acm_switchover.plugins.module_utils.argocd import (
    PAUSE_BLOCK_REASON_APPLICATIONSET_MANAGED,
    PAUSE_BLOCK_REASON_UNKNOWN_ACM_IMPACT,
    filter_acm_applications,
    find_argocd_pause_blockers,
    has_applicationset_owner,
    is_acm_touching_application,
)
from ansible_collections.tomazb.acm_switchover.plugins.modules import acm_argocd_filter


def _module_result(monkeypatch, applications: list[dict], *, whole_hub: bool = True) -> dict:
    captured = {}

    class FakeModule:
        def __init__(self, *args, **kwargs):
            self.params = {"applications": applications, "whole_hub": whole_hub}
            self.check_mode = False

        def exit_json(self, **kwargs):
            captured["exit"] = kwargs

        def fail_json(self, **kwargs):
            raise AssertionError(f"unexpected fail_json: {kwargs}")

    monkeypatch.setattr(
        "ansible_collections.tomazb.acm_switchover.plugins.modules.acm_argocd_filter.AnsibleModule",
        FakeModule,
    )

    acm_argocd_filter.main()
    return captured["exit"]


def _app(name: str, resources: list[dict]) -> dict:
    return {
        "metadata": {"namespace": "argocd", "name": name},
        "status": {"resources": resources},
    }


def test_filters_to_only_acm_touching_apps():
    apps = [
        _app(
            "acm-app",
            [{"kind": "BackupSchedule", "namespace": "open-cluster-management-backup"}],
        ),
        _app("unrelated-app", [{"kind": "Deployment", "namespace": "my-namespace"}]),
        _app("mce-app", [{"kind": "Deployment", "namespace": "multicluster-engine"}]),
    ]
    filtered = filter_acm_applications(apps)
    names = [a["metadata"]["name"] for a in filtered]
    assert names == ["acm-app", "mce-app"]
    assert filtered[0]["acm_resource_count"] == 1
    assert filtered[0]["namespace"] == "argocd"
    assert filtered[0]["name"] == "acm-app"


def test_empty_list_returns_empty():
    assert filter_acm_applications([]) == []


def test_module_returns_empty_lists_for_empty_applications_input(monkeypatch):
    result = _module_result(monkeypatch, [])

    assert result == {
        "changed": False,
        "applications": [],
        "blocked": [],
        "total": 0,
        "matched": 0,
        "blocked_count": 0,
    }


def test_app_with_no_status_resources_is_excluded():
    apps = [_app("no-status", [])]
    assert filter_acm_applications(apps) == []


def test_autosync_app_with_no_status_resources_is_blocked():
    app = _app("unknown-impact", [])
    app["spec"] = {"syncPolicy": {"automated": {"prune": True}}}

    blockers = find_argocd_pause_blockers([app], whole_hub=True)

    assert len(blockers) == 1
    assert blockers[0]["reason"] == PAUSE_BLOCK_REASON_UNKNOWN_ACM_IMPACT
    assert "cannot determine whether it touches ACM" in blockers[0]["message"]


@pytest.mark.parametrize("entry", [None, "BackupSchedule", {"namespace": "default"}, {"kind": ["BackupSchedule"]}])
def test_module_reports_a_malformed_status_resource_as_a_blocker(monkeypatch, entry):
    app = _app("malformed", [{"kind": "Deployment", "namespace": "default"}, entry])
    app["spec"] = {"syncPolicy": {"automated": {"prune": True}}}

    result = _module_result(monkeypatch, [app])

    assert result["applications"] == []
    assert [blocker["reason"] for blocker in result["blocked"]] == ["unknown-acm-impact"]


@pytest.mark.parametrize(
    ("automated", "expected"), [({"prune": True}, True), ({"enabled": False}, False), (None, False)]
)
def test_module_publishes_the_autosync_state_of_each_target(monkeypatch, automated, expected):
    app = _app("acm-app", [{"kind": "BackupSchedule", "namespace": "open-cluster-management-backup"}])
    app["spec"] = {"syncPolicy": {"automated": automated}}

    (target,) = _module_result(monkeypatch, [app])["applications"]

    assert target["autosync_enabled"] is expected


def test_module_reports_the_parent_of_a_child_it_would_pause(monkeypatch):
    child = _app("child", [{"kind": "BackupSchedule", "namespace": "open-cluster-management-backup"}])
    parent = _app("root", [{"group": "argoproj.io", "kind": "Application", "namespace": "argocd", "name": "child"}])
    for app in (child, parent):
        app["spec"] = {"syncPolicy": {"automated": {"selfHeal": True}}}

    (blocker,) = _module_result(monkeypatch, [child, parent])["blocked"]

    assert (blocker["name"], blocker["reason"]) == ("child", "parent-application-managed")
    assert "argocd/root" in blocker["message"]


@pytest.mark.parametrize("whole_hub", [True, False])
def test_module_refuses_a_plain_parent_name_without_the_whole_hub(monkeypatch, whole_hub):
    child = _app("child", [{"kind": "BackupSchedule", "namespace": "open-cluster-management-backup"}])
    child["metadata"]["labels"] = {"argocd.argoproj.io/instance": "root"}
    child["spec"] = {"syncPolicy": {"automated": {"selfHeal": True}}}
    parent = _app("root", [{"kind": "Deployment", "namespace": "web"}])

    blocked = _module_result(monkeypatch, [child, parent], whole_hub=whole_hub)["blocked"]

    assert [blocker["name"] for blocker in blocked] == ([] if whole_hub else ["child"])


def test_whole_hub_is_false_when_the_caller_does_not_set_it():
    options = yaml.safe_load(acm_argocd_filter.DOCUMENTATION)["options"]
    assert options["whole_hub"]["default"] is False


def test_applicationset_owned_acm_app_is_blocked():
    app = _app(
        "child-app",
        [{"kind": "BackupSchedule", "namespace": "open-cluster-management-backup"}],
    )
    app["metadata"]["ownerReferences"] = [{"kind": "ApplicationSet", "name": "parent-set"}]
    app["spec"] = {"syncPolicy": {"automated": {"selfHeal": True}}}

    blockers = find_argocd_pause_blockers([app], whole_hub=True)

    assert len(blockers) == 1
    assert blockers[0]["reason"] == PAUSE_BLOCK_REASON_APPLICATIONSET_MANAGED
    assert "parent-set" in blockers[0]["message"]
    assert "pause/update the ApplicationSet" in blockers[0]["message"]


def test_blocks_applicationset_owned_acm_app_even_when_autosync_is_already_disabled():
    """ApplicationSet-managed ACM apps must remain blockers even when auto-sync is already off."""
    app = _app(
        "child-app",
        [{"kind": "BackupSchedule", "namespace": "open-cluster-management-backup"}],
    )
    app["metadata"]["ownerReferences"] = [{"kind": "ApplicationSet", "name": "parent-set"}]
    app["spec"] = {"syncPolicy": {"automated": None}}

    blockers = find_argocd_pause_blockers([app], whole_hub=True)

    assert len(blockers) == 1
    assert blockers[0]["reason"] == PAUSE_BLOCK_REASON_APPLICATIONSET_MANAGED
    assert "parent-set" in blockers[0]["message"]


def test_applicationset_owned_empty_status_resources_prefers_unknown_impact_blocker():
    app = _app("child-app", [])
    app["metadata"]["ownerReferences"] = [{"kind": "ApplicationSet", "name": "parent-set"}]
    app["spec"] = {"syncPolicy": {"automated": {"selfHeal": True}}}

    blockers = find_argocd_pause_blockers([app], whole_hub=True)

    assert len(blockers) == 1
    assert blockers[0]["reason"] == PAUSE_BLOCK_REASON_UNKNOWN_ACM_IMPACT
    assert blockers[0]["reason"] != PAUSE_BLOCK_REASON_APPLICATIONSET_MANAGED


def test_applicationset_owned_non_acm_app_is_excluded_from_blockers():
    app = _app("child-app", [{"kind": "Deployment", "namespace": "default"}])
    app["metadata"]["ownerReferences"] = [{"kind": "ApplicationSet", "name": "parent-set"}]
    app["spec"] = {"syncPolicy": {"automated": {"selfHeal": True}}}

    blockers = find_argocd_pause_blockers([app], whole_hub=True)

    assert has_applicationset_owner(app) is True
    assert filter_acm_applications([app]) == []
    assert blockers == []
    assert all(blocker["reason"] != PAUSE_BLOCK_REASON_APPLICATIONSET_MANAGED for blocker in blockers)


def test_all_non_acm_applicationset_children_return_no_blockers():
    apps = [
        {
            **_app("child-app-1", [{"kind": "Deployment", "namespace": "default"}]),
            "metadata": {
                "namespace": "argocd",
                "name": "child-app-1",
                "ownerReferences": [{"kind": "ApplicationSet", "name": "parent-set"}],
            },
            "spec": {"syncPolicy": {"automated": {"selfHeal": True}}},
        },
        {
            **_app("child-app-2", [{"kind": "Service", "namespace": "web"}]),
            "metadata": {
                "namespace": "argocd",
                "name": "child-app-2",
                "ownerReferences": [{"kind": "ApplicationSet", "name": "parent-set"}],
            },
            "spec": {"syncPolicy": {"automated": {"prune": True}}},
        },
    ]

    assert find_argocd_pause_blockers(apps, whole_hub=True) == []


def test_module_returns_empty_lists_when_all_apps_are_non_acm_applicationset_children(
    monkeypatch,
):
    result = _module_result(
        monkeypatch,
        [
            {
                **_app("child-app-1", [{"kind": "Deployment", "namespace": "default"}]),
                "metadata": {
                    "namespace": "argocd",
                    "name": "child-app-1",
                    "ownerReferences": [{"kind": "ApplicationSet", "name": "parent-set"}],
                },
                "spec": {"syncPolicy": {"automated": {"selfHeal": True}}},
            },
            {
                **_app("child-app-2", [{"kind": "Service", "namespace": "web"}]),
                "metadata": {
                    "namespace": "argocd",
                    "name": "child-app-2",
                    "ownerReferences": [{"kind": "ApplicationSet", "name": "parent-set"}],
                },
                "spec": {"syncPolicy": {"automated": {"prune": True}}},
            },
        ],
    )

    assert result == {
        "changed": False,
        "applications": [],
        "blocked": [],
        "total": 2,
        "matched": 0,
        "blocked_count": 0,
    }


def test_non_acm_app_is_excluded():
    assert (
        is_acm_touching_application(
            {
                "metadata": {"name": "frontend"},
                "status": {"resources": [{"kind": "Deployment", "namespace": "web"}]},
            }
        )
        is False
    )


def test_policy_kind_is_acm_touching():
    """Policy kind (newly added) should be recognized as ACM-touching."""
    assert (
        is_acm_touching_application(
            {
                "metadata": {"name": "policy-app"},
                "status": {"resources": [{"kind": "Policy", "namespace": "default"}]},
            }
        )
        is True
    )


def test_placement_binding_kind_is_acm_touching():
    """PlacementBinding kind (newly added) should be recognized as ACM-touching."""
    assert (
        is_acm_touching_application(
            {
                "metadata": {"name": "placement-app"},
                "status": {"resources": [{"kind": "PlacementBinding", "namespace": "default"}]},
            }
        )
        is True
    )


def test_has_applicationset_owner_true():
    """App owned by an ApplicationSet should be detected."""
    app = {
        "metadata": {
            "name": "my-app",
            "ownerReferences": [{"kind": "ApplicationSet", "name": "my-appset"}],
        },
    }
    assert has_applicationset_owner(app) is True


def test_has_applicationset_owner_false_no_refs():
    """App without ownerReferences returns False."""
    assert has_applicationset_owner({"metadata": {"name": "solo-app"}}) is False


def test_has_applicationset_owner_false_other_owner():
    """App owned by something other than ApplicationSet returns False."""
    app = {
        "metadata": {
            "name": "my-app",
            "ownerReferences": [{"kind": "Deployment", "name": "my-deploy"}],
        },
    }
    assert has_applicationset_owner(app) is False
