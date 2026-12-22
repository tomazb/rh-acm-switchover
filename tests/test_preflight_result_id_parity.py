"""Parity contract: preflight result IDs in the Python and collection reports (#606).

A consumer that reads both reports matches results by ``id``. The IDs are extracted from
both sources here and compared with ``tests/fixtures/preflight_result_ids.json``, which
lists the shared IDs and declares every difference. A new or renamed check on either side
fails until it is mapped (Python: ``PREFLIGHT_RESULT_IDS``) and listed in the fixture. An
ID the extraction cannot resolve fails too, so new syntax cannot hide a check.
"""

import ast
import json
import re
import shutil
from itertools import product
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest
import yaml

from lib.constants import PREFLIGHT_RESULT_IDS
from lib.report_artifacts import build_operation_report
from lib.strict_read import StrictReadOutcome
from modules.preflight import NamespaceValidator
from modules.preflight_coordinator import PreflightValidator

ROOT = Path(__file__).resolve().parent.parent
COLLECTION = Path("ansible_collections/tomazb/acm_switchover")
FIXTURE = json.loads((ROOT / "tests/fixtures/preflight_result_ids.json").read_text(encoding="utf-8"))

HUBS = ("primary", "secondary")
# Source expression inside an f-string or a Jinja concatenation -> fixture placeholder.
PLACEHOLDERS = {
    "hub": "{hub}",
    "hub_label": "{hub}",
    "hub_name": "{hub}",
    "item.item.hub": "{hub}",
    "namespace": "{namespace}",
    "param.replace('_', '-')": "{setting}",
}
# The reporter and the base-class forwarder pass a caller's name on; every caller is scanned.
FORWARDERS = {"modules/preflight/base_validator.py", "modules/preflight/reporter.py"}
# `preflight-` strings in the collection that are not result IDs.
NOT_RESULT_IDS = {"preflight-report", "preflight-derived"}


def _expand(template):
    """Every concrete value of a name or ID template."""
    return {
        template.replace("{hub}", hub).replace("{namespace}", namespace)
        for hub, namespace in product(HUBS, NamespaceValidator.REQUIRED_NAMESPACES)
    }


def _expand_all(templates):
    return set().union(*map(_expand, templates))


# --- extraction: Python ---------------------------------------------------------------


def _string_templates(node, scope, where):
    """The string values ``node`` can have, looking names up in ``scope`` (AST nodes)."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return {node.value}
    if isinstance(node, ast.JoinedStr):
        parts = []
        for part in node.values:
            if isinstance(part, ast.Constant):
                parts.append(part.value)
                continue
            expression = ast.unparse(part.value)
            assert expression in PLACEHOLDERS, f"{where}: unresolved placeholder {{{expression}}}"
            parts.append(PLACEHOLDERS[expression])
        return {"".join(parts)}
    values = []
    if isinstance(node, ast.Name):
        for owner in scope:
            for item in ast.walk(owner):
                if isinstance(item, ast.Assign) and any(ast.unparse(t) == node.id for t in item.targets):
                    values.append(item.value)
                elif isinstance(item, ast.For) and ast.unparse(item.target) == node.id:
                    assert isinstance(item.iter, (ast.Tuple, ast.List)), f"{where}: unresolved loop over {node.id}"
                    values.extend(item.iter.elts)
            if values:
                break
    assert values, f"{where}: cannot resolve the check name {ast.unparse(node)}"
    return set().union(*(_string_templates(value, (), where) for value in values))


def python_check_names(root):
    """Display-name templates of every ``add_result`` call in the Python CLI."""
    names = set()
    sources = [root / "acm_switchover.py", *(root / "lib").rglob("*.py"), *(root / "modules").rglob("*.py")]
    for path in sources:
        relative = path.relative_to(root).as_posix()
        if relative in FORWARDERS:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        functions = [n for n in ast.walk(tree) if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))]
        for call in ast.walk(tree):
            if not (isinstance(call, ast.Call) and isinstance(call.func, ast.Attribute)):
                continue
            where = f"{relative}:{call.lineno}"
            # A result added past add_result would bypass the display-name route.
            bypass = re.search(r"\breporter\.results\.(append|extend|insert)$", ast.unparse(call.func))
            assert not bypass, f"{where}: add preflight results with add_result"
            if call.func.attr != "add_result":
                continue
            name = call.args[0] if call.args else next(k.value for k in call.keywords if k.arg in ("check", "name"))
            enclosing = [f for f in functions if f.lineno <= call.lineno <= f.end_lineno]
            names |= _string_templates(name, (*reversed(enclosing), tree), where)
    return names


def result_id(name):
    """The ID the CLI writes for a display name, through the real report code."""
    (result,) = _report([{"check": name, "passed": True, "critical": True, "message": ""}])["results"]
    assert result["details"] == {"check": name}
    return result["id"]


def python_ids(root):
    return {result_id(name) for name in _expand_all(python_check_names(root))}


# --- extraction: collection -----------------------------------------------------------


def _yaml_scalars(node, loop=()):
    """(scalar, loop items of its task) for every value in a parsed task file, without comments."""
    if isinstance(node, dict):
        loop = node.get("loop", loop)
        for value in node.values():
            yield from _yaml_scalars(value, loop)
    elif isinstance(node, list):
        for value in node:
            yield from _yaml_scalars(value, loop)
    elif isinstance(node, str):
        yield node, loop


def _id_expression(expression, loop, where):
    """Resolve the Jinja expression a result's ``"id"`` is set to."""
    literal = re.fullmatch(r"""(["'])([^"']+)\1(?:\s*~\s*([\w.]+))?""", expression)
    if literal:
        suffix = literal[3]
        assert suffix is None or suffix in PLACEHOLDERS, f"{where}: unresolved placeholder {suffix}"
        return {literal[2] + (PLACEHOLDERS[suffix] if suffix else "")}
    assert expression == "item" and isinstance(loop, list), f"{where}: cannot resolve the result ID {expression}"
    return set(loop)


def collection_id_templates(root):
    ids, mentioned = set(), set()
    for path in sorted((root / COLLECTION / "roles/preflight").rglob("*.yml")):
        where = path.relative_to(root).as_posix()
        for scalar, loop in _yaml_scalars(yaml.safe_load(path.read_text(encoding="utf-8"))):
            for expression in re.findall(r"""["']id["']\s*:\s*([^,\n}]+)""", scalar):
                ids |= _id_expression(expression.strip(), loop, where)
            if re.fullmatch(r"preflight-[a-z0-9-]+", scalar):  # result_id: arguments and loop items
                ids.add(scalar)
            mentioned |= {(token, where) for token in re.findall(r"\bpreflight-[a-z0-9-]*[a-z0-9]", scalar)}
    for path in sorted((root / COLLECTION / "plugins").rglob("*.py")):
        where = path.relative_to(root).as_posix()
        tree = ast.parse(path.read_text(encoding="utf-8"))
        in_fstring = {id(part) for n in ast.walk(tree) if isinstance(n, ast.JoinedStr) for part in n.values}
        for node in ast.walk(tree):
            if isinstance(node, (ast.Constant, ast.JoinedStr)) and id(node) not in in_fstring:
                first = node.values[0] if isinstance(node, ast.JoinedStr) and node.values else node
                if str(getattr(first, "value", "")).startswith("preflight-"):
                    ids |= _string_templates(node, (), where)
    # Any other mention of an ID means a form the rules above did not read.
    stems = {template.split("{")[0].rstrip("-") for template in ids}
    unread = {item for item in mentioned if item[0] not in stems | NOT_RESULT_IDS}
    assert not unread, f"result IDs written in a form this test cannot read: {sorted(unread)}"
    return ids


def collection_ids(root):
    return _expand_all(collection_id_templates(root))


# --- the contract ---------------------------------------------------------------------


def _fixture_python_names():
    """Display name -> ID for every Python check in the fixture, expanded."""
    pairs = [(entry["check"], entry["id"]) for entry in FIXTURE["shared"] + FIXTURE["python_only"]]
    pairs += [(entry["check"], entry["python"]) for entry in FIXTURE["different"]]
    return {
        name.replace("{hub}", hub)
        .replace("{namespace}", namespace): template.replace("{hub}", hub)
        .replace("{namespace}", namespace)
        for (name, template), hub, namespace in product(pairs, HUBS, NamespaceValidator.REQUIRED_NAMESPACES)
    }


def _fixture_collection_ids():
    templates = [entry["id"] for entry in FIXTURE["shared"]] + FIXTURE["collection_only"]
    templates += [template for entry in FIXTURE["different"] for template in entry["collection"]]
    return _expand_all(templates)


def test_every_python_check_has_its_declared_id():
    actual = {name: result_id(name) for name in _expand_all(python_check_names(ROOT))}
    assert actual == _fixture_python_names()


def test_every_collection_id_is_declared():
    assert collection_ids(ROOT) == _fixture_collection_ids()


def test_only_the_shared_ids_are_equal():
    shared = _expand_all(entry["id"] for entry in FIXTURE["shared"])
    assert python_ids(ROOT) & collection_ids(ROOT) == shared


def test_python_ids_are_unique_and_clean():
    ids = [result_id(name) for name in _expand_all(python_check_names(ROOT))]
    assert len(ids) == len(set(ids))
    assert all(re.fullmatch(r"preflight(-[a-z0-9]+)+", value) for value in ids)


def test_the_table_has_no_row_without_a_check():
    assert set(PREFLIGHT_RESULT_IDS) == _expand_all(python_check_names(ROOT))


# --- the contract notices a new check -------------------------------------------------


@pytest.fixture
def source_copy(tmp_path):
    ignore = shutil.ignore_patterns("__pycache__")
    for directory in ("lib", "modules", COLLECTION / "roles/preflight", COLLECTION / "plugins"):
        shutil.copytree(ROOT / directory, tmp_path / directory, ignore=ignore)
    shutil.copy(ROOT / "acm_switchover.py", tmp_path)
    return tmp_path


def test_a_new_python_check_is_noticed(source_copy):
    path = source_copy / "modules/preflight/namespace_validators.py"
    source = path.read_text(encoding="utf-8")
    assert source.count('"jq availability"') == 2
    path.write_text(source.replace('"jq availability"', '"yq availability"', 1), encoding="utf-8")

    assert python_check_names(source_copy) - python_check_names(ROOT) == {"yq availability"}
    assert python_ids(source_copy) - python_ids(ROOT) == {"preflight-unmapped-yq-availability"}


@pytest.mark.parametrize(
    ("path", "old", "new"),
    [
        ("roles/preflight/tasks/validate_tooling.yml", '"id": "preflight-tooling-jq"', '"id": "preflight-new"'),
        ("roles/preflight/tasks/validate_rbac.yml", "result_id: preflight-rbac-managed-clusters", None),
        ("roles/preflight/tasks/validate_backups/managed_cluster_backups.yml", None, None),
        ("plugins/modules/acm_input_validate.py", '"preflight-input-operation"', '"preflight-new"'),
    ],
    ids=["task-result", "module-argument", "loop-item", "module"],
)
def test_a_new_collection_check_is_noticed(source_copy, path, old, new):
    old = old or "- preflight-managed-clusters-after-latest-backup"
    new = new or old.rsplit("preflight-", 1)[0] + "preflight-new"
    target = source_copy / COLLECTION / path
    source = target.read_text(encoding="utf-8")
    assert old in source
    target.write_text(source.replace(old, new, 1), encoding="utf-8")

    assert collection_ids(source_copy) - collection_ids(ROOT) == {"preflight-new"}


def test_an_unreadable_id_fails_instead_of_passing_unseen(source_copy):
    target = source_copy / COLLECTION / "roles/preflight/tasks/validate_tooling.yml"
    source = target.read_text(encoding="utf-8")
    target.write_text(source.replace('"id": "preflight-tooling-jq"', '"id": some_variable'), encoding="utf-8")
    with pytest.raises(AssertionError, match="cannot resolve the result ID some_variable"):
        collection_ids(source_copy)


# --- one real report ------------------------------------------------------------------


def _report(results):
    return build_operation_report(
        "preflight", "fail", "python-cli", SimpleNamespace(), {"config": {"preflight_results": results}}
    )


def _hub(name):
    """A hub with one ManagedCluster and one MultiClusterHub; every other read is empty or malformed."""
    client = Mock(context=name)
    client.namespace_exists.return_value = True
    client.list_custom_resources.return_value = []
    client.list_custom_resources_strict.return_value = StrictReadOutcome.from_items(
        [{"metadata": {"name": "multiclusterhub"}, "status": {"currentVersion": "2.14.2"}}]
    )
    client.list_managed_clusters_strict.return_value = StrictReadOutcome.from_items(
        [{"metadata": {"name": "spoke"}, "status": {"conditions": []}}]
    )
    return client


@pytest.mark.parametrize("method", ["passive", "full"])
@pytest.mark.parametrize("restore_only", [False, True])
@pytest.mark.parametrize("inventory", ["readable", "unreadable"])
def test_no_two_results_of_one_run_share_an_id(method, restore_only, inventory, monkeypatch, tmp_path):
    kubeconfig = tmp_path / "kubeconfig"
    kubeconfig.write_text("{}\n", encoding="utf-8")
    monkeypatch.setenv("KUBECONFIG", str(kubeconfig))
    primary = None if restore_only else _hub("primary")
    if primary is not None and inventory == "unreadable":
        primary.list_managed_clusters_strict.return_value = StrictReadOutcome.error("read_failed")
    validator = PreflightValidator(
        primary, _hub("secondary"), method=method, restore_only=restore_only, skip_gitops_check=True
    )
    with patch("modules.preflight_coordinator.validate_rbac_permissions"):
        validator.validate_all()

    results = _report(validator.reporter.results)["results"]

    ids = [result["id"] for result in results]
    assert len(ids) == len(validator.reporter.results) > 10
    assert sorted(ids) == sorted(set(ids))
    names = _fixture_python_names()
    assert ids == [names[result["check"]] for result in validator.reporter.results]


# --- runtime fallback -----------------------------------------------------------------


def test_an_unmapped_check_keeps_the_report_and_cannot_take_a_mapped_id():
    results = _report(
        [
            {"check": "tooling jq", "passed": True, "critical": False, "message": "kept"},
            {"check": "jq availability", "passed": True, "critical": False, "message": ""},
            {"passed": False, "message": "no check name"},
        ]
    )["results"]

    assert [result["id"] for result in results] == [
        "preflight-unmapped-tooling-jq",
        "preflight-tooling-jq",
        "preflight-unmapped-validation",
    ]
    assert results[0]["message"] == "kept" and results[0]["details"] == {"check": "tooling jq"}
