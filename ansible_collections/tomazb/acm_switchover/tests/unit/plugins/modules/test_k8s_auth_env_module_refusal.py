# SPDX-License-Identifier: MIT
"""#669: every collection module that builds a Kubernetes client refuses K8S_AUTH_* on its own.

The playbook and role entry checks cannot cover a direct module call, a ``--start-at-task``
past them, or a user-written play. So each module that builds a client refuses any
``K8S_AUTH_*`` name before its client exists, by name only. These tests drive the real
``AnsibleModule`` with valid arguments and replace whatever the module would run next with a
recorder: a refusal must fail the module before the recorder is reached.
"""

from __future__ import annotations

import ast
import importlib
import json
import re
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest
from ansible.module_utils import basic
from ansible.module_utils.basic import AnsibleModule as RealAnsibleModule

from ansible_collections.tomazb.acm_switchover.plugins.module_utils.constants import ACM_NAMESPACE

COLLECTION_ROOT = Path(__file__).resolve().parents[4]
MODULES_DIR = COLLECTION_ROOT / "plugins/modules"
MODULE_UTILS_DIR = COLLECTION_ROOT / "plugins/module_utils"
PACKAGE = "ansible_collections.tomazb.acm_switchover.plugins.modules"
SECRET = "sha256~module-refusal-token-must-not-print"
REFUSAL = "Refusing before any Kubernetes request"
HUB = {"kubeconfig": "/nonexistent/hub.kubeconfig", "context": "hub"}

# Valid arguments for each module, and the function it calls next that builds the client.
CASES: dict[str, tuple[dict[str, Any], str | None]] = {
    # These two take their connection options from kubernetes.core's AUTH_ARG_SPEC, which other
    # unit tests stub differently in the same process, so no connection option is passed here.
    "acm_backup_continuity": ({"inputs": {}}, "run_module"),
    "acm_k8s_read_outcome": (
        {"read_mode": "list", "api_version": "v1", "kind": "Namespace", "resource_name": "namespaces"},
        "run_module",
    ),
    "acm_pod_owner_classify": (
        {
            "operation": "capture_identity",
            "namespace": ACM_NAMESPACE,
            "mch_teardown_key": "multiclusterhub",
            "mch_expected_uid": "uid-mch",
            **HUB,
        },
        "run_module",
    ),
    "acm_managed_cluster_detachment": (dict(HUB), "run_module"),
    "acm_observability_workloads": (dict(HUB), "run_module"),
    "acm_restore_guarded_mutation": (
        {
            "action": "create",
            "api_version": "cluster.open-cluster-management.io/v1beta1",
            "kind": "Restore",
            "namespace": "open-cluster-management-backup",
            "name": "restore-acm",
            "body": {},
            **HUB,
        },
        "run_module",
    ),
    "acm_uid_guarded_delete": (
        {
            "api_version": "cluster.open-cluster-management.io/v1",
            "kind": "ManagedCluster",
            "resource_name": "managedclusters",
            "name": "spoke-a",
            "expected_uid": "uid-a",
            **HUB,
        },
        "run_module",
    ),
    "acm_klusterlet_probe": ({"secondary_hub": dict(HUB), "managed_clusters": {}}, "probe_klusterlet_connections"),
    "acm_klusterlet_remediate": ({"secondary_hub": dict(HUB), "managed_clusters": {}}, "remediate_klusterlets"),
    "acm_k8s_auth_env_check": ({}, None),
}


class _Exit(BaseException):
    """Not an Exception, so no module's sanitizing ``except Exception`` can swallow it."""

    def __init__(self, results):
        super().__init__(results)
        self.results = results


def _import(name: str):
    """Import a module without exposing Galaxy collections to the unit lane (as test_k8s_read_outcome does).

    Only the kubernetes.core names the three get_api_client modules import are stubbed; the
    stub client builder fails the test if anything reaches it.
    """

    def package(dotted: str) -> ModuleType:
        stub = ModuleType(dotted)
        stub.__path__ = []
        return stub

    prefix = "ansible_collections.kubernetes.core.plugins.module_utils"
    args_common = ModuleType(f"{prefix}.args_common")
    setattr(args_common, "AUTH_ARG_SPEC", {"kubeconfig": {"type": "raw"}, "context": {}})
    client = ModuleType(f"{prefix}.k8s.client")

    def unavailable_get_api_client(**_kwargs):
        raise AssertionError("a Kubernetes client was requested")

    setattr(client, "get_api_client", unavailable_get_api_client)
    stubs = {
        "ansible_collections.kubernetes": package("ansible_collections.kubernetes"),
        "ansible_collections.kubernetes.core": package("ansible_collections.kubernetes.core"),
        "ansible_collections.kubernetes.core.plugins": package("ansible_collections.kubernetes.core.plugins"),
        prefix: package(prefix),
        f"{prefix}.args_common": args_common,
        f"{prefix}.k8s": package(f"{prefix}.k8s"),
        f"{prefix}.k8s.client": client,
    }
    previous = {dotted: sys.modules.get(dotted) for dotted in stubs}
    sys.modules.update(stubs)
    try:
        return importlib.import_module(f"{PACKAGE}.{name}")
    finally:
        for dotted, module in previous.items():
            if module is None:
                sys.modules.pop(dotted, None)
            else:
                sys.modules[dotted] = module


def _run(monkeypatch, name, environ, *, check_mode=False):
    """Run ``main()`` of module ``name`` with ``environ`` added; return (result, reached)."""
    module = _import(name)
    args, next_call = CASES[name]
    reached: list[str] = []

    class Capturing(RealAnsibleModule):
        def exit_json(self, **kwargs):
            raise _Exit(kwargs)

        def fail_json(self, **kwargs):
            raise _Exit({**kwargs, "failed": True})

    def recorder(*_args, **_kwargs):
        reached.append(next_call)
        if next_call == "run_module":
            raise _Exit({"changed": False, "reached": next_call})
        return {"changed": False}

    for existing in [key for key in __import__("os").environ if key.startswith("K8S_AUTH_")]:
        monkeypatch.delenv(existing)
    for key, value in environ.items():
        monkeypatch.setenv(key, value)
    if next_call is not None:
        monkeypatch.setattr(module, next_call, recorder)
    monkeypatch.setattr(module, "AnsibleModule", Capturing)
    module_args = {**args, **({"_ansible_check_mode": True} if check_mode else {})}
    monkeypatch.setattr(basic, "_ANSIBLE_ARGS", json.dumps({"ANSIBLE_MODULE_ARGS": module_args}).encode("utf-8"))
    if hasattr(basic, "_ANSIBLE_PROFILE"):
        monkeypatch.setattr(basic, "_ANSIBLE_PROFILE", "legacy")
    with pytest.raises(_Exit) as exited:
        module.main()
    return exited.value.results, reached


ENVIRONMENTS = {
    "host-alone": {"K8S_AUTH_HOST": "https://other-hub.example:6443"},
    "host-and-api-key": {"K8S_AUTH_HOST": "https://other-hub.example:6443", "K8S_AUTH_API_KEY": SECRET},
    "verify-ssl-alone": {"K8S_AUTH_VERIFY_SSL": "false"},
    "proxy-header": {"K8S_AUTH_PROXY_HEADERS_BASIC_AUTH": SECRET},
    "empty-value": {"K8S_AUTH_KUBECONFIG": ""},
}


@pytest.mark.parametrize("check_mode", [False, True], ids=["run", "check"])
@pytest.mark.parametrize("environment", ENVIRONMENTS)
@pytest.mark.parametrize("name", CASES)
def test_each_client_module_refuses_before_its_client_exists(monkeypatch, name, environment, check_mode):
    environ = ENVIRONMENTS[environment]

    result, reached = _run(monkeypatch, name, environ, check_mode=check_mode)

    assert reached == [], f"{name} went on to {reached} with {sorted(environ)} set"
    assert result.get("failed") is True, result
    assert result["changed"] is False
    assert result["msg"].startswith(REFUSAL), result
    assert ", ".join(sorted(environ)) in result["msg"]
    assert SECRET not in json.dumps(result)
    assert "other-hub.example" not in json.dumps(result)


@pytest.mark.parametrize("name", CASES)
def test_each_client_module_runs_without_k8s_auth_names(monkeypatch, name):
    """Control: without K8S_AUTH_* the same call reaches the client builder, so the refusal is real."""
    result, reached = _run(monkeypatch, name, {"KUBECONFIG": "/dev/null"})

    assert result.get("failed") is not True, result
    if CASES[name][1] is not None:
        assert reached == [CASES[name][1]]


@pytest.mark.parametrize("check_mode", [False, True], ids=["run", "check"])
def test_the_check_module_reports_a_positive_clean_result(monkeypatch, check_mode):
    """The action plugins accept only ``k8s_auth_env_clean: true`` as clean (#669 round 4)."""
    result, _ = _run(monkeypatch, "acm_k8s_auth_env_check", {"KUBECONFIG": "/dev/null"}, check_mode=check_mode)

    assert result == {"changed": False, "k8s_auth_env_clean": True}, result


def test_a_check_module_refusal_never_claims_clean(monkeypatch):
    result, _ = _run(monkeypatch, "acm_k8s_auth_env_check", ENVIRONMENTS["host-and-api-key"])

    assert result.get("failed") is True and "k8s_auth_env_clean" not in result, result


# --- The covered set is derived from the code, not listed by hand. ---

# A call that constructs a Kubernetes client, or loads a kubeconfig into one.
_CLIENT_CONSTRUCTION = re.compile(
    r"\b(get_api_client|new_client_from_config(_dict)?|load_kube_config(_from_dict)?|load_incluster_config|"
    r"ApiClient|DynamicClient)\s*\("
)
_LOCAL_IMPORT = re.compile(r"ansible_collections\.tomazb\.acm_switchover\.plugins\.module_utils\.([a-z_0-9]+)")


def _builds_a_client(path: Path, seen: set[str] | None = None) -> bool:
    """True when ``path``, or a collection module_utils it imports (transitively), builds a client."""
    seen = set() if seen is None else seen
    text = path.read_text(encoding="utf-8")
    if _CLIENT_CONSTRUCTION.search(text):
        return True
    for name in sorted(set(_LOCAL_IMPORT.findall(text)) - seen):
        seen.add(name)
        dependency = MODULE_UTILS_DIR / f"{name}.py"
        if dependency.exists() and _builds_a_client(dependency, seen):
            return True
    return False


def _client_modules() -> set[str]:
    return {path.stem for path in sorted(MODULES_DIR.glob("*.py")) if _builds_a_client(path)}


# The klusterlet repair talks to a managed cluster; its clients are unchanged by decision (#611).
_MANAGED_CLUSTER_CLIENTS = {"klusterlet.py", "kubeconfig_snapshot.py"}


def test_every_client_for_a_hub_refuses_redirects():
    """#611: one refusal for each client a plugin file builds; a DynamicClient only wraps one."""
    building = re.compile(r"(?<!def )\b(get_api_client|new_client_from_config|ApiClient)\(")
    refusing = re.compile(r"(?<!def )\brefuse_redirects\(")
    built, unrefused = set(), {}
    for path in sorted([*MODULES_DIR.glob("*.py"), *MODULE_UTILS_DIR.glob("*.py")]):
        text = path.read_text(encoding="utf-8")
        clients = len(building.findall(text))
        if not clients or path.name in _MANAGED_CLUSTER_CLIENTS:
            continue
        built.add(path.name)
        if len(refusing.findall(text)) != clients:
            unrefused[path.name] = clients
    assert "acm_k8s_read_outcome.py" in built and "uid_guarded_delete.py" in built
    assert not unrefused


def _main_statements(path: Path) -> list[ast.stmt]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    (main,) = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "main"]
    return main.body


def _is_refusal_call(statement: ast.stmt) -> bool:
    return (
        isinstance(statement, ast.Expr)
        and isinstance(statement.value, ast.Call)
        and isinstance(statement.value.func, ast.Name)
        and statement.value.func.id == "refuse_k8s_auth_env"
        and [type(arg) for arg in statement.value.args] == [ast.Name]
    )


def test_the_derived_client_modules_are_the_ones_known_today():
    """A new client-building module fails here until it refuses and joins CASES; a shrinking set is a test bug."""
    assert _client_modules() == set(CASES) - {"acm_k8s_auth_env_check"}


@pytest.mark.parametrize("name", sorted(set(CASES)))
def test_each_client_module_refuses_first_thing_after_building_its_module(name):
    """``module = AnsibleModule(...)`` then ``refuse_k8s_auth_env(module)``, before any try or client."""
    body = _main_statements(MODULES_DIR / f"{name}.py")
    first_assignment = next(
        index
        for index, statement in enumerate(body)
        if isinstance(statement, ast.Assign)
        and isinstance(statement.value, ast.Call)
        and getattr(statement.value.func, "id", None) == "AnsibleModule"
    )
    assert _is_refusal_call(
        body[first_assignment + 1]
    ), f"{name}.main() must refuse K8S_AUTH_* right after AnsibleModule"
