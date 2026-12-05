from lib.constants import BACKUP_NAMESPACE, BACKUP_STORAGE_LOCATION_RESOURCE, OADP_NAMESPACE
from tests.release.baseline.discovery import HubDiscoveryClient, discover_hub_facts


class FakeHubDiscoveryClient(HubDiscoveryClient):
    def __init__(self) -> None:
        self.calls: list[tuple[str, str | None]] = []
        self.resources: dict[tuple[str, str | None], list[dict]] = {
            ("multiclusterhubs", "open-cluster-management"): [
                {
                    "metadata": {"name": "multiclusterhub"},
                    "status": {"currentVersion": "2.12.0"},
                }
            ],
            ("backupschedules", BACKUP_NAMESPACE): [
                {
                    "metadata": {"name": "acm-backup"},
                    "spec": {"paused": False},
                }
            ],
            (BACKUP_STORAGE_LOCATION_RESOURCE, BACKUP_NAMESPACE): [
                {
                    "metadata": {"name": "default"},
                    "status": {"phase": "Available"},
                }
            ],
            ("restores", BACKUP_NAMESPACE): [
                {
                    "metadata": {"name": "restore-primary"},
                    "status": {"phase": "Finished"},
                    "spec": {"syncRestoreWithNewBackups": True},
                }
            ],
            ("managedclusters", None): [
                {"metadata": {"name": "cluster-a"}},
                {"metadata": {"name": "cluster-b"}},
            ],
            ("applications.argoproj.io", "openshift-gitops"): [
                {
                    "metadata": {"name": "acm-app", "namespace": "openshift-gitops"},
                }
            ],
        }

    def list_resources(self, resource: str, namespace: str | None = None) -> list[dict]:
        self.calls.append((resource, namespace))
        return list(self.resources.get((resource, namespace), []))


def test_discover_hub_facts_normalizes_core_fields() -> None:
    client = FakeHubDiscoveryClient()
    facts = discover_hub_facts(
        client=client,
        context="primary",
        acm_namespace="open-cluster-management",
        argocd_namespaces=("openshift-gitops",),
    )

    assert facts.context == "primary"
    assert facts.acm_version == "2.12.0"
    assert facts.hub_role == "primary"
    assert facts.backup_schedule["present"] is True
    assert facts.backup_storage_location == {"present": True, "name": "default", "health": "Available"}
    assert facts.restore["sync_restore_enabled"] is True
    assert facts.managed_cluster_names == ("cluster-a", "cluster-b")
    assert facts.argocd["application_count"] == 1
    assert ("backupschedules", BACKUP_NAMESPACE) in client.calls
    assert (BACKUP_STORAGE_LOCATION_RESOURCE, BACKUP_NAMESPACE) in client.calls
    assert ("restores", BACKUP_NAMESPACE) in client.calls


def test_discover_hub_facts_ignores_malformed_managed_clusters() -> None:
    client = FakeHubDiscoveryClient()
    client.resources[("managedclusters", None)] = [
        {"metadata": {"name": "cluster-a"}},
        {"metadata": {}},
        {},
        {"metadata": {"name": "cluster-b"}},
    ]

    facts = discover_hub_facts(
        client=client,
        context="primary",
        acm_namespace="open-cluster-management",
        argocd_namespaces=("openshift-gitops",),
    )

    assert facts.managed_cluster_names == ("cluster-a", "cluster-b")


def test_discover_hub_facts_uses_paused_backup_to_avoid_primary_role_drift() -> None:
    client = FakeHubDiscoveryClient()
    client.resources[("backupschedules", BACKUP_NAMESPACE)][0]["spec"]["paused"] = True

    facts = discover_hub_facts(
        client=client,
        context="secondary",
        acm_namespace="open-cluster-management",
        argocd_namespaces=("openshift-gitops",),
    )

    assert facts.hub_role == "secondary"


def test_discover_hub_facts_does_not_read_backup_resources_from_acm_or_oadp_by_default() -> None:
    client = FakeHubDiscoveryClient()
    client.resources = {
        ("multiclusterhubs", "open-cluster-management"): [
            {"metadata": {"name": "multiclusterhub"}, "status": {"currentVersion": "2.12.0"}}
        ],
        ("backupschedules", "open-cluster-management"): [
            {"metadata": {"name": "wrong-ns-schedule"}, "spec": {"paused": False}}
        ],
        ("restores", "open-cluster-management"): [
            {"metadata": {"name": "wrong-ns-restore"}, "status": {"phase": "Finished"}}
        ],
        (BACKUP_STORAGE_LOCATION_RESOURCE, OADP_NAMESPACE): [
            {"metadata": {"name": "wrong-ns-bsl"}, "status": {"phase": "Available"}}
        ],
    }

    facts = discover_hub_facts(
        client=client,
        context="primary",
        acm_namespace="open-cluster-management",
        argocd_namespaces=(),
    )

    assert facts.hub_role == "standby"
    assert facts.backup_schedule["present"] is False
    assert facts.restore["present"] is False
    assert facts.backup_storage_location["present"] is False


def test_discover_hub_facts_honors_explicit_backup_namespace_override() -> None:
    client = FakeHubDiscoveryClient()
    client.resources = {
        ("multiclusterhubs", "open-cluster-management"): [
            {"metadata": {"name": "multiclusterhub"}, "status": {"currentVersion": "2.12.0"}}
        ],
        ("backupschedules", "custom-backup"): [{"metadata": {"name": "custom-schedule"}, "spec": {"paused": False}}],
        (BACKUP_STORAGE_LOCATION_RESOURCE, "custom-backup"): [
            {"metadata": {"name": "custom-bsl"}, "status": {"phase": "Available"}}
        ],
        ("restores", "custom-backup"): [{"metadata": {"name": "custom-restore"}, "status": {"phase": "Enabled"}}],
    }

    facts = discover_hub_facts(
        client=client,
        context="primary",
        acm_namespace="open-cluster-management",
        argocd_namespaces=(),
        backup_namespace="custom-backup",
    )

    assert facts.hub_role == "primary"
    assert facts.backup_schedule["name"] == "custom-schedule"
    assert facts.backup_storage_location["name"] == "custom-bsl"
    assert facts.restore["name"] == "custom-restore"
