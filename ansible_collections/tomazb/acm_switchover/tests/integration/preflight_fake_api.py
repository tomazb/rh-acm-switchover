"""Loopback API fixtures for the Collection's ordinary preflight inventories."""

from __future__ import annotations

import copy

BACKUP_NS = "open-cluster-management-backup"
ACM_V1 = "cluster.open-cluster-management.io/v1"
ACM_BETA = "cluster.open-cluster-management.io/v1beta1"
OBSERVABILITY_NS = "open-cluster-management-observability"
# #432: preflight GETs this Secret by name when the secondary hub has the observability
# namespace. A hub serves it unless its inventory sets ``object_storage_secret`` to [].
OBJECT_STORAGE_SECRET_PATH = f"/api/v1/namespaces/{OBSERVABILITY_NS}/secrets/thanos-object-storage"
SECRET_CANARY = "R432-OBJECT-STORAGE-SECRET-CANARY"
OBJECT_STORAGE_SECRET = {
    "apiVersion": "v1",
    "kind": "Secret",
    "metadata": {"name": "thanos-object-storage", "namespace": OBSERVABILITY_NS, "resourceVersion": "11"},
    "type": "Opaque",
    "data": {"thanos.yaml": SECRET_CANARY},
}

# Fixture suffix, API version, kind, resource name, and namespace.
PREFLIGHT_RESOURCES = (
    ("namespace", "v1", "Namespace", "namespaces", None),
    ("mch", "operator.open-cluster-management.io/v1", "MultiClusterHub", "multiclusterhubs", "open-cluster-management"),
    ("backups", "velero.io/v1", "Backup", "backups", BACKUP_NS),
    ("velero_pods", "v1", "Pod", "pods", BACKUP_NS),
    ("backup_schedules", ACM_BETA, "BackupSchedule", "backupschedules", BACKUP_NS),
    ("bsl", "velero.io/v1", "BackupStorageLocation", "backupstoragelocations", BACKUP_NS),
    ("dpa", "oadp.openshift.io/v1alpha1", "DataProtectionApplication", "dataprotectionapplications", BACKUP_NS),
    ("restore", ACM_BETA, "Restore", "restores", BACKUP_NS),
    ("cluster_deployments", "hive.openshift.io/v1", "ClusterDeployment", "clusterdeployments", None),
    ("managed_cluster_backups", ACM_BETA, "ManagedClusterBackup", "managedclusterbackups", BACKUP_NS),
    ("managed_clusters", ACM_V1, "ManagedCluster", "managedclusters", None),
)


def resource_path(api_version: str, plural: str, namespace: str | None) -> str:
    prefix = f"/api/{api_version}" if api_version == "v1" else f"/apis/{api_version}"
    return f"{prefix}/namespaces/{namespace}/{plural}" if namespace else f"{prefix}/{plural}"


def take_preflight_inventory(variables: dict, hub: str) -> dict[str, list[dict]]:
    """Move YAML fixture data to the fake server for a run that reads live."""
    inventory = {}
    for key, *_resource in PREFLIGHT_RESOURCES:
        fact = variables.pop(f"acm_{hub}_{key}_info", {})
        inventory[key] = fact.get("resources", [])
    return inventory


def add_preflight_responses(
    responses: dict, inventory: dict[str, list[dict]], keys: tuple[str, ...] | None = None
) -> None:
    """Advertise every fixture kind (or only ``keys``) and serve its normal resource LIST."""
    groups = responses["/apis"]["groups"]
    for key, api_version, kind, plural, namespace in PREFLIGHT_RESOURCES:
        if keys is not None and key not in keys:
            continue
        discovery_path = "/api/v1" if api_version == "v1" else f"/apis/{api_version}"
        discovery = responses.setdefault(
            discovery_path, {"kind": "APIResourceList", "groupVersion": api_version, "resources": []}
        )
        if "/" in api_version:
            group_name, version_name = api_version.split("/", 1)
            group = next((entry for entry in groups if entry["name"] == group_name), None)
            version = {"groupVersion": api_version, "version": version_name}
            if group is None:
                groups.append({"name": group_name, "versions": [version], "preferredVersion": version})
            elif version not in group["versions"]:
                group["versions"].append(version)
        if not any(resource["name"] == plural for resource in discovery["resources"]):
            discovery["resources"].append(
                {
                    "name": plural,
                    "singularName": "",
                    "namespaced": namespace is not None,
                    "kind": kind,
                    "verbs": ["get", "list"],
                }
            )
        path = resource_path(api_version, plural, namespace)
        items = []
        for fixture in inventory.get(key, []):
            item = copy.deepcopy(fixture)
            item.setdefault("apiVersion", api_version)
            item.setdefault("kind", kind)
            if namespace:
                item["metadata"].setdefault("namespace", namespace)
            items.append(item)
        responses[path] = {
            "apiVersion": api_version,
            "kind": kind + "List",
            "metadata": {"resourceVersion": "1"},
            "items": items,
        }
    if keys is None or "object_storage_secret" in keys:
        discovery = responses.setdefault("/api/v1", {"kind": "APIResourceList", "groupVersion": "v1", "resources": []})
        if not any(resource["name"] == "secrets" for resource in discovery["resources"]):
            discovery["resources"].append(
                {"name": "secrets", "singularName": "", "namespaced": True, "kind": "Secret", "verbs": ["get"]}
            )
        for secret in inventory.get("object_storage_secret", [OBJECT_STORAGE_SECRET]):
            responses[OBJECT_STORAGE_SECRET_PATH] = copy.deepcopy(secret)
    responses["/api/v1/namespaces/default"] = {
        "apiVersion": "v1",
        "kind": "Namespace",
        "metadata": {"name": "default"},
    }
