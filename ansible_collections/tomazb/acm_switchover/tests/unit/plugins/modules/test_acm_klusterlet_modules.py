"""Tests for bounded klusterlet probe and remediation modules."""

from __future__ import annotations

import base64
import builtins
import threading
from types import SimpleNamespace
from typing import NoReturn

import pytest
import yaml
from kubernetes.client.exceptions import ApiException

import ansible_collections.tomazb.acm_switchover.plugins.module_utils.klusterlet as klusterlet_utils
import ansible_collections.tomazb.acm_switchover.plugins.modules.acm_klusterlet_probe as probe_module
import ansible_collections.tomazb.acm_switchover.plugins.modules.acm_klusterlet_remediate as remediate_module
from ansible_collections.tomazb.acm_switchover.plugins.module_utils.constants import (
    BOOTSTRAP_HUB_KUBECONFIG_SECRET_NAME,
    HUB_KUBECONFIG_SECRET_NAME,
    MANAGED_CLUSTER_AGENT_NAMESPACE,
)
from ansible_collections.tomazb.acm_switchover.plugins.module_utils.klusterlet import (
    build_core_v1_client,
    build_managed_cluster_reader,
    ordered_bounded_map,
    read_secret,
)
from ansible_collections.tomazb.acm_switchover.plugins.modules.acm_klusterlet_probe import (
    probe_klusterlet_connections,
)
from ansible_collections.tomazb.acm_switchover.plugins.modules.acm_klusterlet_remediate import (
    remediate_klusterlets,
)
from ansible_collections.tomazb.acm_switchover.tests.integration.argocd_fake_api import write_kubeconfig
from ansible_collections.tomazb.acm_switchover.tests.integration.transport_fake_api import CountingApi

# R4-06 PR 2: a mapped cluster is inspected only after its identity is proven - a fresh
# ManagedCluster read whose URL equals the mapped kubeconfig's server, and a spoke client
# bound to that endpoint. The fixture below gives every pre-PR 2 test that proof, so each
# keeps testing what it tested; the endpoint-identity tests below vary it on purpose.
SPOKE_URL = "https://api.spoke.example:6443"
MAPPED_KUBECONFIG_LABELS = ("cluster-a", "cluster-b", "cluster-c", "managed")


def _spoke_kubeconfig(server: str = SPOKE_URL) -> dict:
    return {
        "apiVersion": "v1",
        "clusters": [{"name": "spoke", "cluster": {"server": server}}],
        "contexts": [
            {"name": name, "context": {"cluster": "spoke", "user": "admin"}}
            for name in ("spoke-admin", "ctx-a", "ctx-b")
        ],
        "users": [{"name": "admin", "user": {"token": "t"}}],
        "current-context": "spoke-admin",
    }


def _managed_cluster(url: str | None = SPOKE_URL) -> dict:
    configs = [{"url": url}] if url else []
    return {"metadata": {"name": "x"}, "spec": {"managedClusterClientConfigs": configs}}


class ManagedClusterReads:
    """A fake hub: ManagedCluster objects by name, and every read made."""

    def __init__(self, objects: dict | None = None, default: dict | None = None):
        self.objects = objects or {}
        self.default = default
        self.reads: list[str] = []

    def factory(self, kubeconfig: str, context: str | None, request_timeout):
        return self.read

    def read(self, name: str):
        self.reads.append(name)
        if name in self.objects:
            value = self.objects[name]
            if isinstance(value, Exception):
                raise value
            return value
        return self.default


@pytest.fixture(autouse=True)
def mapped_cluster_identity(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    for label in MAPPED_KUBECONFIG_LABELS:
        (tmp_path / label).write_text(yaml.safe_dump(_spoke_kubeconfig()))
    reads = ManagedClusterReads(default=_managed_cluster())
    monkeypatch.setattr(klusterlet_utils, "build_managed_cluster_reader", reads.factory)
    return reads


def _spoke(factory):
    """Adapt a label-keyed fake client factory to the snapshot spoke-factory seam (R4-06 PR 3).

    The fake is keyed by the mapped kubeconfig path and context, which the snapshot carries
    as provenance; production builds the client from the snapshot content alone.
    """

    def build(snapshot, material_dir, api_url, request_timeout=None):
        return factory(snapshot.source, snapshot.context_name)

    return build


class FakeApiError(Exception):
    def __init__(self, status: int, reason: str = ""):
        super().__init__(reason or f"status={status}")
        self.status = status
        self.reason = reason


class FakeCoreClient:
    api_client = SimpleNamespace(configuration=SimpleNamespace(host=SPOKE_URL))

    def __init__(
        self,
        secrets: dict[tuple[str, str], dict] | None = None,
        fail_create: bool = False,
        fail_patch_secret: bool = False,
        create_conflict: bool = False,
    ):
        self.secrets = secrets or {}
        self.fail_create = fail_create
        self.fail_patch_secret = fail_patch_secret
        self.create_conflict = create_conflict
        self.deleted: list[tuple[str, str]] = []
        self.created: list[tuple[str, str, dict]] = []
        self.patched: list[tuple[str, str, dict]] = []
        self.request_timeouts: list[int | None] = []

    def read_namespaced_secret(self, name: str, namespace: str, **kwargs):
        self.request_timeouts.append(kwargs.get("_request_timeout"))
        secret = self.secrets.get((namespace, name))
        if secret is None:
            raise FakeApiError(404, "Not Found")
        return secret

    def delete_namespaced_secret(self, name: str, namespace: str, **kwargs):
        self.request_timeouts.append(kwargs.get("_request_timeout"))
        self.deleted.append((namespace, name))
        if (namespace, name) not in self.secrets:
            raise FakeApiError(404, "Not Found")
        self.secrets.pop((namespace, name), None)

    def create_namespaced_secret(self, namespace: str, body: dict, **kwargs):
        self.request_timeouts.append(kwargs.get("_request_timeout"))
        if self.fail_create:
            raise FakeApiError(500, "create failed")
        if self.create_conflict:
            raise FakeApiError(409, "Already Exists")
        self.created.append((namespace, body["metadata"]["name"], body))
        self.secrets[(namespace, body["metadata"]["name"])] = body

    def patch_namespaced_secret(self, name: str, namespace: str, body: dict, **kwargs):
        self.request_timeouts.append(kwargs.get("_request_timeout"))
        if self.fail_patch_secret:
            raise FakeApiError(500, "patch failed")
        if (namespace, name) not in self.secrets:
            raise FakeApiError(404, "Not Found")
        self.patched.append((namespace, name, body))
        self.secrets[(namespace, name)] = body


class FakeAppsClient:
    api_client = SimpleNamespace(configuration=SimpleNamespace(host=SPOKE_URL))

    def __init__(self, fail_patch: bool = False):
        self.fail_patch = fail_patch
        self.patched: list[tuple[str, str, dict]] = []
        self.request_timeouts: list[int | None] = []

    def patch_namespaced_deployment(self, name: str, namespace: str, body: dict, **kwargs):
        self.request_timeouts.append(kwargs.get("_request_timeout"))
        if self.fail_patch:
            raise FakeApiError(500, "restart failed")
        self.patched.append((namespace, name, body))


def _fail_client_factory(kubeconfig: str, context: str | None = None) -> NoReturn:
    pytest.fail("check mode must not build clients")


def _new_fake_apps_client(kubeconfig: str, context: str | None = None) -> FakeAppsClient:
    return FakeAppsClient()


def _b64_yaml(payload: dict) -> str:
    return base64.b64encode(yaml.safe_dump(payload).encode("utf-8")).decode("ascii")


def _import_secret(server: str) -> dict:
    bootstrap = {
        "apiVersion": "v1",
        "kind": "Secret",
        "metadata": {
            "name": BOOTSTRAP_HUB_KUBECONFIG_SECRET_NAME,
            "namespace": MANAGED_CLUSTER_AGENT_NAMESPACE,
        },
        "data": {
            "kubeconfig": _b64_yaml({"clusters": [{"cluster": {"server": server}}]}),
        },
    }
    return {
        "data": {
            "import.yaml": base64.b64encode(yaml.safe_dump_all([bootstrap]).encode("utf-8")).decode("ascii"),
        }
    }


def _hub_secret(server: str, name: str = HUB_KUBECONFIG_SECRET_NAME) -> dict:
    return {
        "data": {
            "kubeconfig": _b64_yaml({"clusters": [{"cluster": {"server": server}}]}),
        },
        "metadata": {"name": name},
    }


def _wrong_hub_spoke(**kwargs) -> FakeCoreClient:
    """A spoke whose klusterlet is connected to the old hub: a genuine, fresh `wrong_hub`."""
    spoke = FakeCoreClient(**kwargs)
    spoke.secrets[(MANAGED_CLUSTER_AGENT_NAMESPACE, HUB_KUBECONFIG_SECRET_NAME)] = _hub_secret(
        "https://old.example:6443"
    )
    return spoke


def test_probe_reports_verified_wrong_hub_and_skipped_clusters():
    secondary = FakeCoreClient(
        {
            ("cluster-a", "cluster-a-import"): _import_secret("https://new.example:6443"),
            ("cluster-b", "cluster-b-import"): _import_secret("https://new.example:6443"),
        }
    )
    managed = {
        "cluster-a": FakeCoreClient(
            {
                (
                    MANAGED_CLUSTER_AGENT_NAMESPACE,
                    HUB_KUBECONFIG_SECRET_NAME,
                ): _hub_secret("https://new.example:6443")
            }
        ),
        "cluster-b": FakeCoreClient(
            {
                (
                    MANAGED_CLUSTER_AGENT_NAMESPACE,
                    HUB_KUBECONFIG_SECRET_NAME,
                ): _hub_secret("https://old.example:6443")
            }
        ),
    }
    calls = {"hub": 0}

    def core_client_factory(kubeconfig: str, context: str | None = None):
        if kubeconfig == "hub":
            calls["hub"] += 1
            return secondary
        return managed[kubeconfig]

    result = probe_klusterlet_connections(
        secondary_hub={"kubeconfig": "hub", "context": "secondary"},
        managed_clusters={
            "cluster-a": {"kubeconfig": "cluster-a"},
            "cluster-b": {"kubeconfig": "cluster-b"},
            "cluster-c": {},
        },
        candidate_clusters=["cluster-a", "cluster-b", "cluster-c"],
        workers=1,
        core_client_factory=core_client_factory,
        spoke_core_factory=_spoke(core_client_factory),
    )

    assert result["workers"] == 1
    assert result["verified_clusters"] == ["cluster-a"]
    assert result["wrong_hub_clusters"] == ["cluster-b"]
    assert result["skipped_clusters"] == ["cluster-c"]
    assert {item["cluster"]: item["status"] for item in result["results"]} == {
        "cluster-a": "verified",
        "cluster-b": "wrong_hub",
        "cluster-c": "skipped",
    }
    assert calls["hub"] == 1


def test_probe_defaults_to_all_managed_clusters_when_candidates_are_omitted():
    secondary = FakeCoreClient({("cluster-a", "cluster-a-import"): _import_secret("https://new.example:6443")})
    managed = FakeCoreClient(
        {(MANAGED_CLUSTER_AGENT_NAMESPACE, HUB_KUBECONFIG_SECRET_NAME): _hub_secret("https://new.example:6443")}
    )

    def core_client_factory(kubeconfig: str, context: str | None = None):
        return secondary if kubeconfig == "hub" else managed

    result = probe_klusterlet_connections(
        secondary_hub={"kubeconfig": "hub"},
        managed_clusters={"cluster-a": {"kubeconfig": "cluster-a"}},
        workers=1,
        core_client_factory=core_client_factory,
        spoke_core_factory=_spoke(core_client_factory),
    )

    assert result["verified_clusters"] == ["cluster-a"]


def test_probe_check_mode_returns_plan_without_clients():
    result = probe_klusterlet_connections(
        secondary_hub={"kubeconfig": "hub"},
        managed_clusters={"cluster-a": {"kubeconfig": "cluster-a"}},
        candidate_clusters=["cluster-a"],
        workers=1,
        check_mode=True,
        core_client_factory=_fail_client_factory,
        spoke_core_factory=_spoke(_fail_client_factory),
    )

    assert result["changed"] is False
    assert result["failed"] is False
    assert result["planned_clusters"] == ["cluster-a"]
    assert result["results"] == [{"cluster": "cluster-a", "status": "planned", "reason": "check_mode"}]


def test_probe_reports_client_exception_as_failed_result():
    secondary = FakeCoreClient({("cluster-a", "cluster-a-import"): _import_secret("https://new.example:6443")})

    def core_client_factory(kubeconfig: str, context: str | None = None):
        if kubeconfig == "hub":
            return secondary
        raise RuntimeError("managed client failed")

    result = probe_klusterlet_connections(
        secondary_hub={"kubeconfig": "hub"},
        managed_clusters={"cluster-a": {"kubeconfig": "cluster-a"}},
        candidate_clusters=["cluster-a"],
        workers=1,
        core_client_factory=core_client_factory,
        spoke_core_factory=_spoke(core_client_factory),
    )

    assert result["failed"] is True
    assert result["failed_clusters"] == ["cluster-a"]
    assert result["skipped_clusters"] == []
    assert result["results"][0]["status"] == "failed"
    # Never the exception text: a loader error can quote a credential (PR 2 review).
    assert result["results"][0]["reason"] == "client_construction_failed (RuntimeError)"


def test_probe_waits_until_wrong_hub_secret_converges(monkeypatch):
    """Post-remediation probe polling must tolerate stale hub-kubeconfig-secret reads."""
    secondary = FakeCoreClient({("cluster-a", "cluster-a-import"): _import_secret("https://new.example:6443")})
    attempts = {"count": 0}

    class ConvergingManagedClient(FakeCoreClient):
        def read_namespaced_secret(self, name: str, namespace: str, **kwargs):
            self.request_timeouts.append(kwargs.get("_request_timeout"))
            if name != HUB_KUBECONFIG_SECRET_NAME:
                raise FakeApiError(404, "Not Found")
            attempts["count"] += 1
            if attempts["count"] < 2:
                return _hub_secret("https://old.example:6443")
            return _hub_secret("https://new.example:6443")

    def core_client_factory(kubeconfig: str, context: str | None = None):
        if kubeconfig == "secondary":
            return secondary
        return ConvergingManagedClient()

    if hasattr(klusterlet_utils, "time"):
        monkeypatch.setattr(klusterlet_utils.time, "sleep", lambda _seconds: None)

    result = probe_klusterlet_connections(
        secondary_hub={"kubeconfig": "secondary"},
        managed_clusters={"cluster-a": {"kubeconfig": "managed"}},
        candidate_clusters=["cluster-a"],
        workers=1,
        request_timeout=30,
        future_timeout=30,
        wait_timeout=3,
        wait_interval=1,
        core_client_factory=core_client_factory,
        spoke_core_factory=_spoke(core_client_factory),
    )

    assert result["verified_clusters"] == ["cluster-a"]
    assert result["wrong_hub_clusters"] == []
    assert attempts["count"] == 2


def test_client_builders_require_explicit_kubeconfig(monkeypatch):
    original_import = builtins.__import__

    def fail_kubernetes_import(name, *args, **kwargs):
        if name == "kubernetes" or name.startswith("kubernetes."):
            pytest.fail("kubeconfig validation must run before importing kubernetes")
        return original_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", fail_kubernetes_import)

    with pytest.raises(ValueError, match="kubeconfig is required"):
        build_core_v1_client("")
    with pytest.raises(ValueError, match="kubeconfig is required"):
        build_core_v1_client(None)


def test_remediation_skips_when_no_pending_clusters():
    result = remediate_klusterlets(
        secondary_hub={"kubeconfig": "hub"},
        managed_clusters={"cluster-a": {"kubeconfig": "cluster-a"}},
        pending_clusters=[],
    )

    assert result["changed"] is False
    assert result["results"] == []
    assert result["workers"] == 10


def test_remediation_check_mode_returns_plan_without_clients():
    result = remediate_klusterlets(
        secondary_hub={"kubeconfig": "hub"},
        managed_clusters={"cluster-a": {"kubeconfig": "cluster-a"}},
        pending_clusters=["cluster-a"],
        check_mode=True,
        core_client_factory=_fail_client_factory,
        spoke_core_factory=_spoke(_fail_client_factory),
        spoke_apps_factory=_spoke(_fail_client_factory),
    )

    assert result["changed"] is True
    assert result["planned_clusters"] == ["cluster-a"]
    assert result["results"][0]["status"] == "planned"


def test_remediation_skips_pending_cluster_without_kubeconfig():
    result = remediate_klusterlets(
        secondary_hub={"kubeconfig": "hub"},
        managed_clusters={},
        pending_clusters=["cluster-a"],
        workers=1,
    )

    assert result["changed"] is False
    assert result["skipped_clusters"] == ["cluster-a"]
    assert result["results"][0]["reason"] == "no_managed_cluster_kubeconfig"


def test_remediation_reports_missing_import_secret_as_best_effort_failure():
    secondary = FakeCoreClient()

    def core_client_factory(kubeconfig: str, context: str | None = None) -> FakeCoreClient:
        return secondary

    result = remediate_klusterlets(
        secondary_hub={"kubeconfig": "hub"},
        managed_clusters={"cluster-a": {"kubeconfig": "cluster-a"}},
        pending_clusters=["cluster-a"],
        workers=1,
        strict=False,
        core_client_factory=core_client_factory,
        spoke_core_factory=_spoke(core_client_factory),
        spoke_apps_factory=_spoke(_new_fake_apps_client),
    )

    # Without an import secret there is no expected endpoint (amendment §2.4): the cluster
    # is unverified and never inspected, and an unproven candidate fails the module even in
    # non-strict mode (amendment §2.8).
    assert result["failed"] is True
    assert result["failed_clusters"] == ["cluster-a"]
    assert result["unverified_clusters"] == ["cluster-a"]
    assert result["results"][0]["status"] == "unverified"
    assert result["results"][0]["reason"] == "expected_endpoint_unavailable"
    assert set(result["results"][0]["steps"].values()) == {"not_run"}


def test_remediation_patches_and_restarts_klusterlet_in_default_namespace():
    secondary = FakeCoreClient({("cluster-a", "cluster-a-import"): _import_secret("https://new.example:6443")})
    managed = FakeCoreClient(
        {
            (
                MANAGED_CLUSTER_AGENT_NAMESPACE,
                BOOTSTRAP_HUB_KUBECONFIG_SECRET_NAME,
            ): _hub_secret(
                "https://old.example:6443",
                name=BOOTSTRAP_HUB_KUBECONFIG_SECRET_NAME,
            )
        }
    )
    apps = FakeAppsClient()

    def core_client_factory(kubeconfig: str, context: str | None = None):
        return secondary if kubeconfig == "hub" else managed

    def apps_client_factory(kubeconfig: str, context: str | None = None) -> FakeAppsClient:
        return apps

    result = remediate_klusterlets(
        secondary_hub={"kubeconfig": "hub"},
        managed_clusters={"cluster-a": {"kubeconfig": "cluster-a", "context": "ctx-a"}},
        pending_clusters=["cluster-a"],
        workers=1,
        core_client_factory=core_client_factory,
        spoke_core_factory=_spoke(core_client_factory),
        spoke_apps_factory=_spoke(apps_client_factory),
    )

    assert result["changed"] is True
    assert result["failed_clusters"] == []
    assert result["results"][0]["status"] == "remediated"
    assert managed.deleted == []
    assert managed.created == []
    assert managed.patched[0][0:2] == (
        MANAGED_CLUSTER_AGENT_NAMESPACE,
        BOOTSTRAP_HUB_KUBECONFIG_SECRET_NAME,
    )
    assert apps.patched[0][0:2] == (MANAGED_CLUSTER_AGENT_NAMESPACE, "klusterlet")


def test_remediation_patches_existing_bootstrap_secret_without_delete():
    secondary = FakeCoreClient({("cluster-a", "cluster-a-import"): _import_secret("https://new.example:6443")})
    old_secret = _hub_secret("https://old.example:6443")
    managed = FakeCoreClient({(MANAGED_CLUSTER_AGENT_NAMESPACE, BOOTSTRAP_HUB_KUBECONFIG_SECRET_NAME): old_secret})
    apps = FakeAppsClient()

    def core_client_factory(kubeconfig: str, context: str | None = None):
        return secondary if kubeconfig == "hub" else managed

    def apps_client_factory(kubeconfig: str, context: str | None = None) -> FakeAppsClient:
        return apps

    result = remediate_klusterlets(
        secondary_hub={"kubeconfig": "hub"},
        managed_clusters={"cluster-a": {"kubeconfig": "cluster-a"}},
        pending_clusters=["cluster-a"],
        workers=1,
        core_client_factory=core_client_factory,
        spoke_core_factory=_spoke(core_client_factory),
        spoke_apps_factory=_spoke(apps_client_factory),
    )

    assert result["failed_clusters"] == []
    assert managed.deleted == []
    assert managed.created == []
    assert managed.patched[0][0:2] == (
        MANAGED_CLUSTER_AGENT_NAMESPACE,
        BOOTSTRAP_HUB_KUBECONFIG_SECRET_NAME,
    )
    assert result["results"][0]["steps"]["bootstrap_secret_deleted"] == "not_required"
    assert result["results"][0]["steps"]["bootstrap_secret_applied"] == "patched"


def test_remediation_failed_patch_keeps_existing_bootstrap_secret_and_skips_restart():
    secondary = FakeCoreClient({("cluster-a", "cluster-a-import"): _import_secret("https://new.example:6443")})
    old_secret = _hub_secret("https://old.example:6443")
    managed = FakeCoreClient(
        {(MANAGED_CLUSTER_AGENT_NAMESPACE, BOOTSTRAP_HUB_KUBECONFIG_SECRET_NAME): old_secret},
        fail_patch_secret=True,
    )
    apps = FakeAppsClient()

    def core_client_factory(kubeconfig: str, context: str | None = None):
        return secondary if kubeconfig == "hub" else managed

    def apps_client_factory(kubeconfig: str, context: str | None = None) -> FakeAppsClient:
        return apps

    result = remediate_klusterlets(
        secondary_hub={"kubeconfig": "hub"},
        managed_clusters={"cluster-a": {"kubeconfig": "cluster-a"}},
        pending_clusters=["cluster-a"],
        workers=1,
        core_client_factory=core_client_factory,
        spoke_core_factory=_spoke(core_client_factory),
        spoke_apps_factory=_spoke(apps_client_factory),
    )

    assert result["failed_clusters"] == ["cluster-a"]
    assert managed.deleted == []
    assert managed.created == []
    assert managed.secrets[(MANAGED_CLUSTER_AGENT_NAMESPACE, BOOTSTRAP_HUB_KUBECONFIG_SECRET_NAME)] is old_secret
    assert apps.patched == []
    assert result["results"][0]["steps"]["bootstrap_secret_applied"] == "failed"


def test_remediation_creates_absent_bootstrap_secret_without_delete_attempt():
    secondary = FakeCoreClient({("cluster-a", "cluster-a-import"): _import_secret("https://new.example:6443")})
    managed = _wrong_hub_spoke()
    apps = FakeAppsClient()

    def core_client_factory(kubeconfig: str, context: str | None = None):
        return secondary if kubeconfig == "hub" else managed

    def apps_client_factory(kubeconfig: str, context: str | None = None) -> FakeAppsClient:
        return apps

    result = remediate_klusterlets(
        secondary_hub={"kubeconfig": "hub"},
        managed_clusters={"cluster-a": {"kubeconfig": "cluster-a"}},
        pending_clusters=["cluster-a"],
        workers=1,
        core_client_factory=core_client_factory,
        spoke_core_factory=_spoke(core_client_factory),
        spoke_apps_factory=_spoke(apps_client_factory),
    )

    assert result["failed_clusters"] == []
    assert managed.deleted == []
    assert managed.patched == []
    assert managed.created[0][0:2] == (
        MANAGED_CLUSTER_AGENT_NAMESPACE,
        BOOTSTRAP_HUB_KUBECONFIG_SECRET_NAME,
    )
    assert result["results"][0]["steps"]["bootstrap_secret_applied"] == "created"


def test_remediation_retries_patch_after_create_conflict():
    secondary = FakeCoreClient({("cluster-a", "cluster-a-import"): _import_secret("https://new.example:6443")})
    managed = _wrong_hub_spoke(create_conflict=True)
    apps = FakeAppsClient()
    patch_attempts = 0

    def patch_after_conflict(name: str, namespace: str, body: dict, **kwargs):
        nonlocal patch_attempts
        managed.request_timeouts.append(kwargs.get("_request_timeout"))
        patch_attempts += 1
        if patch_attempts == 1:
            raise FakeApiError(404, "Not Found")
        if patch_attempts > 2:
            pytest.fail("patch should only be retried once after create conflict")
        managed.patched.append((namespace, name, body))
        managed.secrets[(namespace, name)] = body
        return body

    managed.patch_namespaced_secret = patch_after_conflict  # type: ignore[method-assign]

    def core_client_factory(kubeconfig: str, context: str | None = None):
        return secondary if kubeconfig == "hub" else managed

    def apps_client_factory(kubeconfig: str, context: str | None = None) -> FakeAppsClient:
        return apps

    result = remediate_klusterlets(
        secondary_hub={"kubeconfig": "hub"},
        managed_clusters={"cluster-a": {"kubeconfig": "cluster-a"}},
        pending_clusters=["cluster-a"],
        workers=1,
        core_client_factory=core_client_factory,
        spoke_core_factory=_spoke(core_client_factory),
        spoke_apps_factory=_spoke(apps_client_factory),
    )

    assert result["failed_clusters"] == []
    assert managed.deleted == []
    assert managed.created == []
    assert patch_attempts == 2
    assert managed.patched[0][0:2] == (
        MANAGED_CLUSTER_AGENT_NAMESPACE,
        BOOTSTRAP_HUB_KUBECONFIG_SECRET_NAME,
    )
    assert result["results"][0]["steps"]["bootstrap_secret_applied"] == "patched"


def test_remediation_patches_bootstrap_secret_from_manifest_namespace():
    custom_namespace = "custom-agent"
    import_secret = _import_secret("https://new.example:6443")
    import_yaml = base64.b64decode(import_secret["data"]["import.yaml"]).decode("utf-8")
    docs = list(yaml.safe_load_all(import_yaml))
    docs[0]["metadata"]["namespace"] = custom_namespace
    import_secret["data"]["import.yaml"] = base64.b64encode(yaml.safe_dump_all(docs).encode("utf-8")).decode("ascii")
    secondary = FakeCoreClient({("cluster-a", "cluster-a-import"): import_secret})
    managed = _wrong_hub_spoke()
    managed.secrets[(custom_namespace, BOOTSTRAP_HUB_KUBECONFIG_SECRET_NAME)] = _hub_secret("https://old.example:6443")
    apps = FakeAppsClient()

    def core_client_factory(kubeconfig: str, context: str | None = None):
        return secondary if kubeconfig == "hub" else managed

    def apps_client_factory(kubeconfig: str, context: str | None = None) -> FakeAppsClient:
        return apps

    result = remediate_klusterlets(
        secondary_hub={"kubeconfig": "hub"},
        managed_clusters={"cluster-a": {"kubeconfig": "cluster-a"}},
        pending_clusters=["cluster-a"],
        workers=1,
        core_client_factory=core_client_factory,
        spoke_core_factory=_spoke(core_client_factory),
        spoke_apps_factory=_spoke(apps_client_factory),
    )

    assert result["failed_clusters"] == []
    assert managed.deleted == []
    assert managed.created == []
    assert managed.patched[0][0:2] == (
        custom_namespace,
        BOOTSTRAP_HUB_KUBECONFIG_SECRET_NAME,
    )
    assert apps.patched[0][0:2] == (custom_namespace, "klusterlet")


def test_remediation_reports_restart_failure():
    secondary = FakeCoreClient({("cluster-a", "cluster-a-import"): _import_secret("https://new.example:6443")})
    managed = FakeCoreClient(
        {
            (
                MANAGED_CLUSTER_AGENT_NAMESPACE,
                BOOTSTRAP_HUB_KUBECONFIG_SECRET_NAME,
            ): _hub_secret(
                "https://old.example:6443",
                name=BOOTSTRAP_HUB_KUBECONFIG_SECRET_NAME,
            )
        }
    )
    apps = FakeAppsClient(fail_patch=True)

    def core_client_factory(kubeconfig: str, context: str | None = None):
        return secondary if kubeconfig == "hub" else managed

    def apps_client_factory(kubeconfig: str, context: str | None = None) -> FakeAppsClient:
        return apps

    result = remediate_klusterlets(
        secondary_hub={"kubeconfig": "hub"},
        managed_clusters={"cluster-a": {"kubeconfig": "cluster-a"}},
        pending_clusters=["cluster-a"],
        workers=1,
        strict=False,
        core_client_factory=core_client_factory,
        spoke_core_factory=_spoke(core_client_factory),
        spoke_apps_factory=_spoke(apps_client_factory),
    )

    assert result["failed"] is False
    assert result["failed_clusters"] == ["cluster-a"]
    assert result["results"][0]["status"] == "failed"
    assert result["results"][0]["steps"]["klusterlet_restarted"] == "failed"
    assert "restart failed" in result["results"][0]["reason"]


def test_remediation_unexpected_failure_after_secret_apply_still_reports_changed(monkeypatch):
    secondary = FakeCoreClient({("cluster-a", "cluster-a-import"): _import_secret("https://new.example:6443")})
    managed = FakeCoreClient(
        {
            (
                MANAGED_CLUSTER_AGENT_NAMESPACE,
                BOOTSTRAP_HUB_KUBECONFIG_SECRET_NAME,
            ): _hub_secret(
                "https://old.example:6443",
                name=BOOTSTRAP_HUB_KUBECONFIG_SECRET_NAME,
            )
        }
    )
    apps = FakeAppsClient()

    def core_client_factory(kubeconfig: str, context: str | None = None):
        return secondary if kubeconfig == "hub" else managed

    def apps_client_factory(kubeconfig: str, context: str | None = None) -> FakeAppsClient:
        return apps

    class ExplodingDatetime:
        @staticmethod
        def now(tz=None):
            raise RuntimeError("clock unavailable")

    monkeypatch.setattr(klusterlet_utils, "datetime", ExplodingDatetime)

    result = remediate_klusterlets(
        secondary_hub={"kubeconfig": "hub"},
        managed_clusters={"cluster-a": {"kubeconfig": "cluster-a"}},
        pending_clusters=["cluster-a"],
        workers=1,
        core_client_factory=core_client_factory,
        spoke_core_factory=_spoke(core_client_factory),
        spoke_apps_factory=_spoke(apps_client_factory),
    )

    # The bootstrap secret was already patched before the unexpected error,
    # so the cluster result must not claim the remediation left no changes.
    assert managed.patched, "precondition: secret apply must happen before the failure"
    assert result["results"][0]["status"] == "failed"
    assert result["results"][0]["reason"] == "RuntimeError"
    assert result["results"][0]["changed"] is True
    assert result["changed"] is True


def test_remediation_preserves_best_effort_partial_failure():
    secondary = FakeCoreClient(
        {
            ("cluster-a", "cluster-a-import"): _import_secret("https://new.example:6443"),
            ("cluster-b", "cluster-b-import"): _import_secret("https://new.example:6443"),
        }
    )
    managed_clients = {
        "cluster-a": _wrong_hub_spoke(),
        "cluster-b": _wrong_hub_spoke(fail_create=True),
    }
    apps = FakeAppsClient()
    calls = {"hub": 0}

    def core_client_factory(kubeconfig: str, context: str | None = None):
        if kubeconfig == "hub":
            calls["hub"] += 1
            return secondary
        return managed_clients[kubeconfig]

    def apps_client_factory(kubeconfig: str, context: str | None = None) -> FakeAppsClient:
        return apps

    result = remediate_klusterlets(
        secondary_hub={"kubeconfig": "hub"},
        managed_clusters={
            "cluster-a": {"kubeconfig": "cluster-a"},
            "cluster-b": {"kubeconfig": "cluster-b"},
        },
        pending_clusters=["cluster-a", "cluster-b"],
        workers=2,
        strict=False,
        core_client_factory=core_client_factory,
        spoke_core_factory=_spoke(core_client_factory),
        spoke_apps_factory=_spoke(apps_client_factory),
    )

    assert result["changed"] is True
    assert result["failed"] is False
    assert result["failed_clusters"] == ["cluster-b"]
    assert {item["cluster"]: item["status"] for item in result["results"]} == {
        "cluster-a": "remediated",
        "cluster-b": "failed",
    }
    assert calls["hub"] == 1


def test_remediation_strict_mode_fails_partial_failure():
    secondary = FakeCoreClient({("cluster-a", "cluster-a-import"): _import_secret("https://new.example:6443")})

    def core_client_factory(kubeconfig: str, context: str | None = None) -> FakeCoreClient:
        return secondary if kubeconfig == "hub" else _wrong_hub_spoke(fail_create=True)

    result = remediate_klusterlets(
        secondary_hub={"kubeconfig": "hub"},
        managed_clusters={"cluster-a": {"kubeconfig": "cluster-a"}},
        pending_clusters=["cluster-a"],
        strict=True,
        core_client_factory=core_client_factory,
        spoke_core_factory=_spoke(core_client_factory),
        spoke_apps_factory=_spoke(_new_fake_apps_client),
    )

    assert result["failed"] is True
    assert result["failed_clusters"] == ["cluster-a"]


def test_remediation_uses_bounded_worker_threads():
    secondary = FakeCoreClient(
        {
            ("cluster-a", "cluster-a-import"): _import_secret("https://new.example:6443"),
            ("cluster-b", "cluster-b-import"): _import_secret("https://new.example:6443"),
        }
    )
    managed_threads: set[int] = set()

    def core_client_factory(kubeconfig: str, context: str | None = None):
        if kubeconfig == "hub":
            return secondary
        managed_threads.add(threading.get_ident())
        return FakeCoreClient()

    result = remediate_klusterlets(
        secondary_hub={"kubeconfig": "hub"},
        managed_clusters={
            "cluster-a": {"kubeconfig": "cluster-a"},
            "cluster-b": {"kubeconfig": "cluster-b"},
        },
        pending_clusters=["cluster-a", "cluster-b"],
        workers=1,
        core_client_factory=core_client_factory,
        spoke_core_factory=_spoke(core_client_factory),
        spoke_apps_factory=_spoke(_new_fake_apps_client),
    )

    assert result["workers"] == 1
    assert result["failed_clusters"] == []
    assert len(managed_threads) == 1


def test_probe_passes_bounded_request_timeout_to_secret_reads():
    secondary = FakeCoreClient({("cluster-a", "cluster-a-import"): _import_secret("https://new.example:6443")})
    managed = FakeCoreClient(
        {
            (
                MANAGED_CLUSTER_AGENT_NAMESPACE,
                HUB_KUBECONFIG_SECRET_NAME,
            ): _hub_secret("https://new.example:6443")
        }
    )

    def core_client_factory(kubeconfig: str, context: str | None = None) -> FakeCoreClient:
        return secondary if kubeconfig == "hub" else managed

    result = probe_klusterlet_connections(
        secondary_hub={"kubeconfig": "hub"},
        managed_clusters={"cluster-a": {"kubeconfig": "cluster-a"}},
        candidate_clusters=["cluster-a"],
        workers=1,
        request_timeout=7,
        core_client_factory=core_client_factory,
        spoke_core_factory=_spoke(core_client_factory),
    )

    assert result["failed"] is False
    assert secondary.request_timeouts == [7]
    assert managed.request_timeouts == [7]


# R4-06 PR 3 (amendment §2.8): a worker that misses the batch deadline is still a failure, but
# ordered_bounded_map waits for it before returning - it may be using this invocation's private
# credential files, or mutating - and reports what it really did instead of a placeholder.
_LATE_WORKER_RELEASE_SECONDS = 0.2


def _worker_timeout_result(cluster: str) -> dict:
    return {"cluster": cluster, "status": "failed", "reason": "worker_timeout"}


def _release_later(event: threading.Event, seconds: float = _LATE_WORKER_RELEASE_SECONDS) -> threading.Timer:
    timer = threading.Timer(seconds, event.set)
    timer.start()
    return timer


def test_a_late_worker_is_a_timeout_failure_reporting_its_real_outcome():
    release = threading.Event()

    def late_worker(cluster_name: str) -> dict:
        release.wait(5)
        return {"cluster": cluster_name, "status": "remediated", "changed": True, "steps": {"x": "ok"}, "_prepared": 1}

    timer = _release_later(release)
    try:
        results = ordered_bounded_map(
            ["cluster-a"],
            workers=2,
            fn=late_worker,
            future_timeout=0.001,
            timeout_result=_worker_timeout_result,
        )
    finally:
        release.set()
        timer.cancel()

    assert results == [
        {
            "cluster": "cluster-a",
            "status": "failed",
            "reason": "worker_timeout",
            "changed": True,
            "steps": {"x": "ok"},
            "completed_status": "remediated",
            "completed_after_timeout": True,
        }
    ]


def test_a_late_refusal_keeps_its_reason_and_unrun_steps():
    release = threading.Event()

    def late_refusal(cluster_name: str) -> dict:
        release.wait(5)
        return {
            "cluster": cluster_name,
            "status": "unverified",
            "reason": "credential_symlink",
            "steps": {"a": "pending"},
        }

    timer = _release_later(release)
    try:
        results = ordered_bounded_map(
            ["c"], workers=1, fn=late_refusal, future_timeout=0.001, timeout_result=_worker_timeout_result
        )
    finally:
        release.set()
        timer.cancel()

    assert results[0]["status"] == "failed" and results[0]["reason"] == "worker_timeout"
    assert (results[0]["completed_status"], results[0]["completed_reason"]) == ("unverified", "credential_symlink")
    assert results[0]["steps"] == {"a": "not_run"}


def _record_wait_timeouts(monkeypatch) -> list:
    """Wrap the real ``concurrent.futures.wait`` and record the deadline of every call."""
    timeouts: list = []
    real_wait = klusterlet_utils.wait

    def recording_wait(*args, **kwargs):
        # Same call shapes as concurrent.futures.wait(fs, timeout=None, return_when=...).
        timeouts.append(args[1] if len(args) > 1 else kwargs.get("timeout"))
        return real_wait(*args, **kwargs)

    monkeypatch.setattr(klusterlet_utils, "wait", recording_wait)
    return timeouts


def test_the_call_returns_only_after_a_late_worker_finishes(monkeypatch):
    wait_timeouts = _record_wait_timeouts(monkeypatch)
    release = threading.Event()
    finished = threading.Event()

    def late_worker(cluster_name: str) -> dict:
        release.wait(5)
        finished.set()
        return {"cluster": cluster_name, "status": "verified"}

    timer = _release_later(release)
    try:
        results = ordered_bounded_map(
            ["cluster-a"],
            workers=1,
            fn=late_worker,
            future_timeout=0.001,
            timeout_result=_worker_timeout_result,
        )
        worker_finished_before_return = finished.is_set()
    finally:
        release.set()
        timer.cancel()

    assert worker_finished_before_return
    assert wait_timeouts == [0.001], "the deadline is one wait with exactly the requested timeout"
    assert [(item["status"], item["reason"]) for item in results] == [("failed", "worker_timeout")]


def test_worker_future_timeout_uses_one_batch_deadline(monkeypatch):
    wait_timeouts = _record_wait_timeouts(monkeypatch)
    release = threading.Event()
    clusters = ["cluster-a", "cluster-b", "cluster-c"]
    future_timeout = 0.2

    def late_worker(cluster_name: str) -> dict:
        release.wait(5)
        return {"cluster": cluster_name, "status": "verified"}

    timer = _release_later(release, 0.5)
    try:
        results = ordered_bounded_map(
            clusters,
            workers=len(clusters),
            fn=late_worker,
            future_timeout=future_timeout,
            timeout_result=_worker_timeout_result,
        )
    finally:
        release.set()
        timer.cancel()

    # Exactly one wait over the whole batch with the full deadline; per-future waits would
    # record zero or len(clusters) calls.
    assert wait_timeouts == [future_timeout]
    assert [(item["cluster"], item["status"], item["completed_after_timeout"]) for item in results] == [
        (cluster, "failed", True) for cluster in clusters
    ]


class _ExitJson(Exception):
    def __init__(self, payload: dict):
        self.payload = payload


class _FailJson(Exception):
    def __init__(self, payload: dict):
        self.payload = payload
        super().__init__(str(payload))


def test_probe_module_main_allows_omitted_candidate_clusters(monkeypatch):
    captured = {}

    class FakeModule:
        params = {
            "secondary_hub": {"kubeconfig": "hub"},
            "managed_clusters": {"cluster-a": {"kubeconfig": "cluster-a"}},
            "candidate_clusters": None,
            "workers": 10,
        }

        def __init__(self, **kwargs):
            captured["argument_spec"] = kwargs["argument_spec"]

        def exit_json(self, **kwargs):
            raise _ExitJson(kwargs)

        def fail_json(self, **kwargs):
            raise _FailJson(kwargs)

    def fake_probe(**kwargs):
        captured["candidate_clusters"] = kwargs["candidate_clusters"]
        return {"changed": False, "failed": False}

    monkeypatch.setattr(probe_module, "AnsibleModule", FakeModule)
    monkeypatch.setattr(probe_module, "probe_klusterlet_connections", fake_probe)

    with pytest.raises(_ExitJson):
        probe_module.main()

    assert captured["argument_spec"]["candidate_clusters"].get("default") is None
    assert captured["candidate_clusters"] is None


def test_probe_module_main_preserves_failed_probe_contract(monkeypatch):
    class FakeModule:
        params = {
            "secondary_hub": {"kubeconfig": "hub"},
            "managed_clusters": {"cluster-a": {"kubeconfig": "cluster-a"}},
            "candidate_clusters": ["cluster-a"],
            "workers": 10,
        }
        check_mode = False

        def __init__(self, **kwargs):
            pass

        def exit_json(self, **kwargs):
            raise _ExitJson(kwargs)

        def fail_json(self, **kwargs):
            raise AssertionError(f"unexpected fail_json: {kwargs}")

    def fake_probe(**kwargs):
        return {
            "changed": False,
            "failed": True,
            "failed_clusters": ["cluster-a"],
            "results": [{"cluster": "cluster-a", "status": "failed", "reason": "forbidden"}],
        }

    monkeypatch.setattr(probe_module, "AnsibleModule", FakeModule)
    monkeypatch.setattr(probe_module, "probe_klusterlet_connections", fake_probe)

    with pytest.raises(_ExitJson) as exc:
        probe_module.main()

    assert exc.value.payload["failed"] is True
    assert exc.value.payload["failed_clusters"] == ["cluster-a"]


def test_module_entrypoints_map_unexpected_errors_to_fail_json(monkeypatch):
    class FakeModule:
        params = {
            "secondary_hub": {"kubeconfig": "hub"},
            "managed_clusters": {},
            "candidate_clusters": None,
            "pending_clusters": [],
            "workers": 10,
            "strict": False,
        }
        check_mode = False

        def __init__(self, **kwargs):
            pass

        def exit_json(self, **kwargs):
            raise AssertionError(f"unexpected exit_json: {kwargs}")

        def fail_json(self, **kwargs):
            raise _FailJson(kwargs)

    monkeypatch.setattr(probe_module, "AnsibleModule", FakeModule)

    def fail_unexpectedly(**kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(probe_module, "probe_klusterlet_connections", fail_unexpectedly)
    with pytest.raises(_FailJson, match="boom"):
        probe_module.main()

    monkeypatch.setattr(remediate_module, "AnsibleModule", FakeModule)
    monkeypatch.setattr(remediate_module, "remediate_klusterlets", fail_unexpectedly)
    with pytest.raises(_FailJson, match="boom"):
        remediate_module.main()


@pytest.mark.parametrize(
    "read",
    [
        lambda kubeconfig: build_managed_cluster_reader(kubeconfig)("cluster-a"),
        lambda kubeconfig: read_secret(build_core_v1_client(kubeconfig), "cluster-a", "cluster-a-import"),
    ],
    ids=["ManagedCluster", "import-secret"],
)
def test_a_redirected_read_of_the_secondary_hub_fails(read, tmp_path):
    """#611: the reply, or the 404, of another object must not answer for the one that was asked for."""
    kubeconfig = tmp_path / "hub.kubeconfig"
    with CountingApi("redirect") as api:
        write_kubeconfig(kubeconfig, context="hub", server=api.url, token="fixture-token")
        with pytest.raises(ApiException) as failure:
            read(str(kubeconfig))

        assert failure.value.status == 307
        assert [method for method, _path in api.requests] == ["GET"]
