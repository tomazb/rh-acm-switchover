"""Parity contract: preflight result IDs in the Python and collection reports (#606).

A consumer that reads both reports matches results by ``id``. The IDs are extracted from
both sources here and compared with ``tests/fixtures/preflight_result_ids.json``, which
lists the shared IDs and declares every difference. A new or renamed check on either side
fails until it is mapped (Python: ``PREFLIGHT_RESULT_IDS``) and listed in the fixture. An
ID the extraction cannot resolve fails too, so new syntax cannot hide a check.
"""

import ast
import re
import shutil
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
from tests.preflight_result_ids import FIXTURE, collection_result_ids, expand_all, python_result_ids

ROOT = Path(__file__).resolve().parent.parent
COLLECTION = Path("ansible_collections/tomazb/acm_switchover")
SETTINGS_ID = "preflight-input-settings-{setting}"
INPUT_MODULE = "tomazb.acm_switchover.acm_input_validate"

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


def _expand_all(templates):
    """Expand templates over the namespaces Python really checks."""
    return expand_all(templates, NamespaceValidator.REQUIRED_NAMESPACES)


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


def _plugin_ids(tree, where):
    """ID templates of every ``preflight-`` string in a piece of plugin source."""
    ids = set()
    in_fstring = {id(part) for n in ast.walk(tree) if isinstance(n, ast.JoinedStr) for part in n.values}
    for node in ast.walk(tree):
        if isinstance(node, (ast.Constant, ast.JoinedStr)) and id(node) not in in_fstring:
            first = node.values[0] if isinstance(node, ast.JoinedStr) and node.values else node
            if str(getattr(first, "value", "")).startswith("preflight-"):
                ids |= _string_templates(node, (), where)
    return ids


def _settings_results_are_dropped(root):
    """Whether every task that runs the settings check leaves its results unregistered."""
    collection = root / COLLECTION
    tasks = []
    for path in [*collection.glob("roles/*/tasks/**/*.yml"), *collection.glob("playbooks/*.yml")]:
        pending = [yaml.safe_load(path.read_text(encoding="utf-8"))]
        while pending:
            node = pending.pop()
            if isinstance(node, dict):
                if (node.get(INPUT_MODULE) or {}).get("scope", "inputs") != "inputs":
                    tasks.append(node)
                pending.extend(node.values())
            elif isinstance(node, list):
                pending.extend(node)
    assert tasks, "no task runs the settings check"
    return not any("register" in task for task in tasks)


class _DropSettingsBranch(ast.NodeTransformer):
    """Empty the ``scope: settings`` branch of a module's main()."""

    def visit_If(self, node):
        self.generic_visit(node)
        if ast.unparse(node.test) == "module.params['scope'] == 'settings'":
            node.body = [ast.Pass()]
        return node


def _report_nodes(tree, settings_dropped):
    """The parts of a plugin whose results can reach the report.

    In a module that is its top level, main() without the settings branch, and every function
    those use. A file without main() counts as a whole.
    """
    functions = {node.name: node for node in tree.body if isinstance(node, ast.FunctionDef)}
    if "main" not in functions:
        return [tree]
    if settings_dropped:
        _DropSettingsBranch().visit(functions["main"])
    reached = [node for node in tree.body if node not in functions.values()]
    for node in reached:  # grows while it is read
        names = {n.id for n in ast.walk(node) if isinstance(n, ast.Name)}
        reached += [functions[name] for name in functions if name in names and functions[name] not in reached]
    return reached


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
    settings_dropped = _settings_results_are_dropped(root)
    for path in sorted((root / COLLECTION / "plugins").rglob("*.py")):
        where = path.relative_to(root).as_posix()
        source = path.read_text(encoding="utf-8")
        for node in _report_nodes(ast.parse(source), settings_dropped):
            ids |= _plugin_ids(node, where)
    # Any other mention of an ID means a form the rules above did not read.
    stems = {template.split("{")[0].rstrip("-") for template in ids}
    unread = {item for item in mentioned if item[0] not in stems | NOT_RESULT_IDS}
    assert not unread, f"result IDs written in a form this test cannot read: {sorted(unread)}"
    return ids


def collection_ids(root):
    return _expand_all(collection_id_templates(root))


# --- the contract ---------------------------------------------------------------------


def test_every_python_check_has_its_declared_id():
    actual = {name: result_id(name) for name in _expand_all(python_check_names(ROOT))}
    assert actual == python_result_ids()


def test_every_collection_id_is_declared():
    assert collection_ids(ROOT) == collection_result_ids()


def test_the_settings_check_is_declared_outside_the_report():
    plugins = sorted((ROOT / COLLECTION / "plugins").rglob("*.py"))
    every_id = set().union(*(_plugin_ids(ast.parse(p.read_text(encoding="utf-8")), p.name) for p in plugins))
    assert every_id - collection_id_templates(ROOT) == set(FIXTURE["not_in_report"]) == {SETTINGS_ID}


def test_only_the_shared_ids_are_equal():
    shared = expand_all(entry["id"] for entry in FIXTURE["shared"])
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
    for directory in ("lib", "modules", COLLECTION / "roles", COLLECTION / "plugins"):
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


def _report_settings_results(root):
    """Make the ordinary input helper return the settings results too."""
    target = root / COLLECTION / "plugins/modules/acm_input_validate.py"
    source = target.read_text(encoding="utf-8")
    end = "    return results\n\n\ndef summarize_input_validation("
    assert source.count(end) == 1
    added = "    results.extend(build_settings_validation_results(params))\n"
    target.write_text(source.replace(end, added + end), encoding="utf-8")


def _register_settings_results(root):
    """Keep the settings guard's results, the first step to merging them."""
    target = root / COLLECTION / "roles/common/tasks/require_complete_settings.yml"
    source = target.read_text(encoding="utf-8")
    assert "register:" not in source
    target.write_text(source.rstrip("\n") + "\n  register: _settings_results\n", encoding="utf-8")


@pytest.mark.parametrize("change", [_report_settings_results, _register_settings_results])
def test_settings_results_added_to_the_report_are_noticed(source_copy, change):
    change(source_copy)
    assert collection_ids(source_copy) - collection_result_ids() == {SETTINGS_ID}


def _plugin_module(root, name):
    """The globals of a collection module, loaded without Ansible (only main() needs it)."""
    source = (root / COLLECTION / "plugins/modules" / f"{name}.py").read_text(encoding="utf-8")
    ansible_import = "from ansible.module_utils.basic import AnsibleModule\n"
    assert source.count(ansible_import) == 1
    module = {"__name__": name}
    exec(compile(source.replace(ansible_import, "\n"), name, "exec"), module)
    return module


def _reported_input_ids(root):
    """IDs the real input helper puts into the real report, over inputs that reach every check."""
    build_results = _plugin_module(root, "acm_input_validate")["build_input_validation_results"]
    build_report = _plugin_module(root, "acm_preflight_report")["build_preflight_report"]
    hub = {"context": "hub-a", "kubeconfig": "./kubeconfigs/a"}
    execution = {"report_dir": "./artifacts", "checkpoint": {"enabled": True, "path": ".state/checkpoint.json"}}
    ids = set()
    for primary, restore_only in ((hub, False), ({**hub, "context": "hub-b"}, False), ({}, True)):
        params = {
            "hubs": {"primary": primary, "secondary": hub},
            "operation": {"restore_only": restore_only},
            "features": {},
            "execution": execution,
        }
        ids |= {result["id"] for result in build_report("preflight", build_results(params), {})["results"]}
    return ids


def test_reported_input_results_match_the_declared_ids(source_copy):
    declared = {value for value in collection_result_ids() if value.startswith("preflight-input-")}
    assert _reported_input_ids(source_copy) == declared

    _report_settings_results(source_copy)
    assert _reported_input_ids(source_copy) - declared == {
        SETTINGS_ID.replace("{setting}", name) for name in ("execution", "features", "operation")
    }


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
    names = python_result_ids()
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
