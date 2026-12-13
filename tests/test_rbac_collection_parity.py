"""Parity tests for collection RBAC expansion against Python RBAC definitions."""

import importlib
import subprocess
import sys
import types
from collections import Counter
from pathlib import Path
from unittest.mock import Mock

import pytest

from lib.constants import OBSERVABILITY_API_GROUP
from lib.rbac_validator import RBACValidator


def _load_expand_rbac_requirements():
    """Import the collection RBAC helper without requiring ansible-core in root test jobs."""
    module_name = "ansible_collections.tomazb.acm_switchover.plugins.modules.acm_rbac_validate"
    try:
        return importlib.import_module(module_name).expand_rbac_requirements
    except ModuleNotFoundError as exc:
        if exc.name not in {"ansible", "ansible.module_utils", "ansible.module_utils.basic"}:
            raise

    # The stubs exist only for this one import and are removed again, together with the helper
    # module imported against them. A stub left in sys.modules would satisfy a module-scope
    # `import ansible` in any root test file collected later, hiding it from the no-Ansible lane.
    missing = object()
    parent_name, _, parent_attribute = module_name.rpartition(".")
    managed_names = ("ansible", "ansible.module_utils", "ansible.module_utils.basic", module_name)
    previous_modules = {name: sys.modules.get(name, missing) for name in managed_names}
    parent_module = sys.modules.get(parent_name)
    previous_parent_attribute = (
        getattr(parent_module, parent_attribute, missing) if parent_module is not None else missing
    )

    ansible_module = types.ModuleType("ansible")
    module_utils = types.ModuleType("ansible.module_utils")
    basic = types.ModuleType("ansible.module_utils.basic")

    class _AnsibleModule:  # pragma: no cover - the stub only exists in CI environments without ansible-core.
        pass

    basic.AnsibleModule = _AnsibleModule
    ansible_module.module_utils = module_utils
    module_utils.basic = basic
    try:
        sys.modules["ansible"] = ansible_module
        sys.modules["ansible.module_utils"] = module_utils
        sys.modules["ansible.module_utils.basic"] = basic
        sys.modules.pop(module_name, None)
        return importlib.import_module(module_name).expand_rbac_requirements
    finally:
        current_parent_module = sys.modules.get(parent_name)
        if current_parent_module is not None:
            if previous_parent_attribute is missing:
                if hasattr(current_parent_module, parent_attribute):
                    delattr(current_parent_module, parent_attribute)
            else:
                setattr(current_parent_module, parent_attribute, previous_parent_attribute)
        for name, previous_module in previous_modules.items():
            if previous_module is missing:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = previous_module


expand_rbac_requirements = _load_expand_rbac_requirements()


def test_absent_ansible_fallback_leaves_no_stub_behind():
    """Without Ansible, the stub must not outlive the import (#371).

    A leaked fake `ansible` in sys.modules would satisfy a module-scope `import ansible` in any
    root test file collected later in the same process, hiding a hard engine dependency from the
    no-Ansible root lane.
    """
    script = r"""
import importlib
import importlib.abc
import sys

module_name = "ansible_collections.tomazb.acm_switchover.plugins.modules.acm_rbac_validate"
stub_names = ("ansible", "ansible.module_utils", "ansible.module_utils.basic")
for name in [*stub_names, module_name, "tests.test_rbac_collection_parity"]:
    sys.modules.pop(name, None)

class BlockAnsible(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname == "ansible" or fullname.startswith("ansible."):
            raise ModuleNotFoundError(f"deliberately blocked {fullname}", name=fullname)
        return None

sys.meta_path.insert(0, BlockAnsible())
import tests.test_rbac_collection_parity as tested

assert tested.expand_rbac_requirements is not None
leaked = sorted(name for name in (*stub_names, module_name) if name in sys.modules)
assert not leaked, f"stub modules leaked into sys.modules: {leaked}"
parent = sys.modules.get(module_name.rpartition(".")[0])
assert parent is None or not hasattr(parent, "acm_rbac_validate"), "stubbed module left on its parent package"
try:
    import ansible  # noqa: F401
except ModuleNotFoundError as exc:
    assert exc.name == "ansible", exc
else:
    raise AssertionError("a later `import ansible` reused a leaked stub")
"""
    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=Path(__file__).resolve().parents[1],
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def _expand(entries, namespace=None):
    flattened = []
    for api_group, resource, verbs in entries:
        for verb in verbs:
            flattened.append((api_group, resource, verb, namespace))
    return flattened


@pytest.fixture
def hub_reviews(monkeypatch):
    """Record the real Python validator's SelfSubjectAccessReviews at the Kubernetes API boundary."""
    reviews = []

    def allow_review(_api, body):
        attrs = body.spec.resource_attributes
        resource = f"{attrs.resource}/{attrs.subresource}" if attrs.subresource else attrs.resource
        # A named review carries the object name as a fifth element, as the collection's expansion does (#694).
        named = (attrs.name,) if attrs.name else ()
        reviews.append((attrs.group or "", resource, attrs.verb, attrs.namespace, *named))
        return types.SimpleNamespace(status=types.SimpleNamespace(allowed=True))

    monkeypatch.setattr("kubernetes.client.AuthorizationV1Api.create_self_subject_access_review", allow_review)
    return reviews


def _validate_hub_permissions(role, **options):
    client = Mock()
    client.namespace_exists.return_value = True
    valid, errors = RBACValidator(client, role=role).validate_all_permissions(**options)
    assert valid, errors


def _python_decommission_permissions(*, skip_observability):
    permissions = []
    for api_group, resource, verbs in RBACValidator.DECOMMISSION_CLUSTER_PERMISSIONS:
        if skip_observability and api_group == "observability.open-cluster-management.io":
            continue
        permissions.extend(_expand([(api_group, resource, verbs)]))

    for namespace, entries in RBACValidator.DECOMMISSION_NAMESPACE_PERMISSIONS.items():
        if skip_observability and namespace == "open-cluster-management-observability":
            continue
        permissions.extend(_expand(entries, namespace=namespace))

    return sorted(permissions)


def _python_managed_cluster_permissions(role):
    managed_namespaces = (
        RBACValidator.OPERATOR_MANAGED_CLUSTER_NAMESPACE_PERMISSIONS
        if role == "operator"
        else RBACValidator.VALIDATOR_MANAGED_CLUSTER_NAMESPACE_PERMISSIONS
    )
    permissions = []
    for namespace, entries in managed_namespaces.items():
        permissions.extend(_expand(entries, namespace=namespace))
    return sorted(permissions)


@pytest.mark.parametrize(
    (
        "role",
        "include_decommission",
        "include_old_hub_finalization",
        "skip_observability",
        "argocd_mode",
        "argocd_install_type",
    ),
    [
        ("operator", False, False, False, "none", "unknown"),
        ("operator", False, False, False, "check", "operator"),
        ("operator", False, False, False, "check", "none"),
        ("operator", False, False, True, "manage", "vanilla"),
        ("operator", True, False, False, "none", "unknown"),
        ("operator", True, False, True, "none", "unknown"),
        ("operator", False, True, False, "none", "unknown"),
        ("operator", False, True, True, "none", "unknown"),
        ("validator", False, False, False, "check", "operator"),
        ("validator", False, False, True, "check", "none"),
    ],
)
def test_collection_hub_rbac_expansion_matches_python(
    hub_reviews,
    role,
    include_decommission,
    include_old_hub_finalization,
    skip_observability,
    argocd_mode,
    argocd_install_type,
):
    options = dict(
        include_decommission=include_decommission,
        include_old_hub_finalization=include_old_hub_finalization,
        skip_observability=skip_observability,
        argocd_mode=argocd_mode,
        argocd_install_type=argocd_install_type,
    )

    _validate_hub_permissions(role, **options)
    assert Counter(expand_rbac_requirements(role=role, **options)) == Counter(hub_reviews)


@pytest.mark.parametrize("forbidden_option", ["include_decommission", "include_old_hub_finalization"])
@pytest.mark.parametrize("skip_observability", [False, True])
def test_validator_refuses_operator_option_after_only_ordinary_cluster_reviews(
    hub_reviews, forbidden_option, skip_observability
):
    options = dict(
        include_decommission=False,
        skip_observability=skip_observability,
        argocd_mode="none",
        argocd_install_type="unknown",
    )
    options[forbidden_option] = True

    with pytest.raises(ValueError, match=forbidden_option):
        _validate_hub_permissions("validator", **options)
    expected = [
        review
        for review in _expand(RBACValidator.VALIDATOR_CLUSTER_PERMISSIONS)
        if not (skip_observability and review[0] == OBSERVABILITY_API_GROUP)
    ]
    assert Counter(hub_reviews) == Counter(expected)
    assert all(verb in {"get", "list"} for _, _, verb, _ in hub_reviews)

    with pytest.raises(ValueError, match=forbidden_option):
        expand_rbac_requirements(role="validator", **options)


@pytest.mark.parametrize("argocd_install_type", ["none", "vanilla", "operator", "unknown"])
def test_collection_rejects_validator_argocd_manage_like_python(argocd_install_type):
    validator = RBACValidator.__new__(RBACValidator)
    validator.role = "validator"

    with pytest.raises(ValueError, match="validator.*manage"):
        RBACValidator._get_argocd_cluster_permissions(  # type: ignore[misc]
            validator,
            argocd_mode="manage",
            argocd_install_type=argocd_install_type,
        )

    with pytest.raises(ValueError, match="validator.*manage"):
        expand_rbac_requirements(
            role="validator",
            include_decommission=False,
            skip_observability=False,
            argocd_mode="manage",
            argocd_install_type=argocd_install_type,
        )


# Operator-installed Argo CD ("operator") and undetermined installs ("unknown") both
# require the argocds discovery permission; "vanilla" (no argocds CRD) and "none"
# (no Argo CD) omit it. Expressed as normalized (api_group, resource, verb, namespace) tuples.
_ARGOCDS_DISCOVERY_PERMISSIONS = {
    ("argoproj.io", "argocds", "get", None),
    ("argoproj.io", "argocds", "list", None),
}


@pytest.mark.parametrize("role", ["operator", "validator"])
@pytest.mark.parametrize(
    ("argocd_install_type", "expect_argocds"),
    [
        ("none", False),
        ("vanilla", False),
        ("operator", True),
        ("unknown", True),
    ],
)
def test_collection_argocd_check_install_type_permissions_match_python(
    hub_reviews, role, argocd_install_type, expect_argocds
):
    """Argo CD check mode derives identical argocds discovery permissions on both sides.

    Across every install type in issue #176's invariant surface (none, vanilla, operator,
    unknown), the Python validator and the collection expansion must agree on the full
    permission set and on whether ``argoproj.io/argocds`` (get, list) is required:
    ``operator`` and ``unknown`` require it, while ``vanilla`` and ``none`` omit it.
    This closes the ``check/unknown`` parity gap: without it the collection condition
    ``!= "vanilla"`` could be mutated to ``== "operator"`` and silently drop the argocds
    discovery permission for ``unknown`` installs while ``operator`` stayed intact.
    """
    _validate_hub_permissions(role, argocd_mode="check", argocd_install_type=argocd_install_type)
    python_permissions = set(hub_reviews)
    collection_permissions = set(
        expand_rbac_requirements(
            role=role,
            include_decommission=False,
            include_old_hub_finalization=False,
            skip_observability=False,
            argocd_mode="check",
            argocd_install_type=argocd_install_type,
        )
    )

    assert collection_permissions == python_permissions, (
        f"Python/Collection permission drift for role={role}, argocd_mode=check, "
        f"install_type={argocd_install_type}: "
        f"only-in-Python={sorted(python_permissions - collection_permissions)}, "
        f"only-in-Collection={sorted(collection_permissions - python_permissions)}"
    )

    if expect_argocds:
        assert _ARGOCDS_DISCOVERY_PERMISSIONS <= python_permissions, (
            f"Python missing argocds discovery permissions for install_type={argocd_install_type}: "
            f"{sorted(_ARGOCDS_DISCOVERY_PERMISSIONS - python_permissions)}"
        )
        assert _ARGOCDS_DISCOVERY_PERMISSIONS <= collection_permissions, (
            f"Collection missing argocds discovery permissions for install_type={argocd_install_type}: "
            f"{sorted(_ARGOCDS_DISCOVERY_PERMISSIONS - collection_permissions)}"
        )
    else:
        assert not (_ARGOCDS_DISCOVERY_PERMISSIONS & python_permissions), (
            f"Python unexpectedly grants argocds permissions for install_type={argocd_install_type}: "
            f"{sorted(_ARGOCDS_DISCOVERY_PERMISSIONS & python_permissions)}"
        )
        assert not (_ARGOCDS_DISCOVERY_PERMISSIONS & collection_permissions), (
            f"Collection unexpectedly grants argocds permissions for install_type={argocd_install_type}: "
            f"{sorted(_ARGOCDS_DISCOVERY_PERMISSIONS & collection_permissions)}"
        )


def test_collection_decommission_only_expansion_matches_python():
    collection_permissions = sorted(
        expand_rbac_requirements(
            role="operator",
            include_decommission=True,
            skip_observability=True,
            argocd_mode="none",
            argocd_install_type="unknown",
            decommission_only=True,
        )
    )

    assert collection_permissions == _python_decommission_permissions(skip_observability=True)


@pytest.mark.parametrize("role", ["operator", "validator"])
def test_collection_managed_cluster_rbac_expansion_matches_python(role):
    collection_permissions = sorted(
        expand_rbac_requirements(
            role=role,
            include_decommission=False,
            skip_observability=False,
            argocd_mode="none",
            argocd_install_type="unknown",
            scope="managed_cluster",
        )
    )

    assert collection_permissions == _python_managed_cluster_permissions(role)


# #628: the opt-in import Secret read extension. One table per side, expanded cluster-wide
# when the extension itself is validated, and per managed-cluster namespace for preflight.
_IMPORT_SECRET_READ_REVIEW = ("", "secrets", "get", None)


def test_import_secret_read_tables_match():
    # Without ansible-core the loader removes the module from sys.modules again; its globals stay.
    collection_table = expand_rbac_requirements.__globals__["IMPORT_SECRET_READ_PERMISSIONS"]
    assert collection_table == RBACValidator.IMPORT_SECRET_READ_PERMISSIONS
    assert RBACValidator.IMPORT_SECRET_READ_PERMISSIONS == [("", "secrets", ["get"])]


@pytest.mark.parametrize("include_import_secret_read", [False, True])
@pytest.mark.parametrize("include_decommission", [False, True])
def test_collection_import_secret_read_hub_expansion_matches_python(
    hub_reviews, include_import_secret_read, include_decommission
):
    options = dict(
        include_decommission=include_decommission,
        include_import_secret_read=include_import_secret_read,
        skip_observability=False,
        argocd_mode="none",
        argocd_install_type="unknown",
    )

    _validate_hub_permissions("operator", **options)
    collection = expand_rbac_requirements(role="operator", **options)
    assert Counter(collection) == Counter(hub_reviews)
    assert (_IMPORT_SECRET_READ_REVIEW in collection) is include_import_secret_read


def test_validator_role_refuses_import_secret_read_on_both_sides(hub_reviews):
    options = dict(
        include_decommission=False,
        include_import_secret_read=True,
        skip_observability=False,
        argocd_mode="none",
        argocd_install_type="unknown",
    )

    with pytest.raises(ValueError, match="include_import_secret_read"):
        _validate_hub_permissions("validator", **options)
    assert _IMPORT_SECRET_READ_REVIEW not in hub_reviews
    with pytest.raises(ValueError, match="include_import_secret_read"):
        expand_rbac_requirements(role="validator", **options)


@pytest.mark.parametrize(
    "namespaces",
    [
        [],
        ["spoke-a"],
        ["spoke-a", "spoke-b"],
        # #694: a cluster named like a hub namespace with a named rule still gets the unnamed read.
        ["spoke-a", "open-cluster-management-observability"],
    ],
)
def test_collection_import_secret_read_namespace_expansion_matches_python(hub_reviews, namespaces):
    client = Mock()
    valid, errors = RBACValidator(client).validate_import_secret_read_permissions(namespaces)
    assert valid and errors == []
    # An access review needs no namespace to exist: the managed-cluster namespaces appear
    # on the new hub only with the restore, after preflight.
    client.namespace_exists.assert_not_called()

    collection = expand_rbac_requirements(
        role="operator",
        include_decommission=False,
        skip_observability=False,
        argocd_mode="none",
        argocd_install_type="unknown",
        scope="import_secret_read",
        managed_cluster_namespaces=namespaces,
    )
    expected = [("", "secrets", "get", namespace) for namespace in namespaces]
    assert collection == expected
    assert hub_reviews == expected


# #694: the backup namespace grants no Secret or ConfigMap, and the one hub Secret row is named.
_NAMED_THANOS_REVIEW = ("", "secrets", "get", "open-cluster-management-observability", "thanos-object-storage")


def test_named_object_tables_match():
    collection_table = expand_rbac_requirements.__globals__["NAMED_OBJECT_PERMISSIONS"]
    assert collection_table == RBACValidator.NAMED_OBJECT_PERMISSIONS
    assert RBACValidator.NAMED_OBJECT_PERMISSIONS == {
        ("open-cluster-management-observability", "", "secrets"): "thanos-object-storage",
    }


@pytest.mark.parametrize("role", ["operator", "validator"])
def test_hub_tables_drop_backup_secrets_and_configmaps_on_both_sides(role):
    prefix = role.upper()
    for tables in (expand_rbac_requirements.__globals__, vars(RBACValidator)):
        backup_rows = tables[f"{prefix}_HUB_NAMESPACE_PERMISSIONS"]["open-cluster-management-backup"]
        assert {resource for _, resource, _ in backup_rows} & {"secrets", "configmaps"} == set()


@pytest.mark.parametrize("role", ["operator", "validator"])
@pytest.mark.parametrize("skip_observability", [False, True])
def test_both_sides_review_the_thanos_secret_by_name_and_nothing_in_backup(hub_reviews, role, skip_observability):
    options = dict(
        include_decommission=False,
        skip_observability=skip_observability,
        argocd_mode="none",
        argocd_install_type="unknown",
    )
    _validate_hub_permissions(role, **options)
    collection = expand_rbac_requirements(role=role, **options)
    assert Counter(collection) == Counter(hub_reviews)
    for reviews in (collection, hub_reviews):
        secret_reviews = [review for review in reviews if review[1] == "secrets"]
        assert secret_reviews == ([] if skip_observability else [_NAMED_THANOS_REVIEW])
        assert not [
            review
            for review in reviews
            if review[3] == "open-cluster-management-backup" and review[1] in {"secrets", "configmaps"}
        ]
