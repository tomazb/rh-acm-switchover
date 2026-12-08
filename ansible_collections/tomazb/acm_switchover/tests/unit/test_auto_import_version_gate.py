"""Render the shipped ``version('2.14.0', '>=')`` auto-import gates for 5.x versions (#423).

The Python CLI makes the same decision with ``is_acm_version_ge(version, "2.14.0")``; its 5.x
cases live in the repository's tests/test_utils.py.
"""

from pathlib import Path

import pytest
import yaml
from ansible.parsing.dataloader import DataLoader
from ansible.template import Templar

try:
    from ansible.template import trust_as_template
except ImportError:

    def trust_as_template(value):
        return value


ROLES = Path(__file__).resolve().parents[2] / "roles"
PREFLIGHT_TASK = ROLES / "preflight/tasks/validate_auto_import.yml"
ACTIVATION_TASK = ROLES / "activation/tasks/resolve_auto_import_support.yml"

VERSIONS = [("2.13.9", False), ("2.14.0", True), ("2.17.4", True), ("5.0.1", True), ("5.1.0", True)]


def _set_fact_expression(task_file, fact):
    tasks = yaml.safe_load(task_file.read_text(encoding="utf-8"))
    return next(
        task["ansible.builtin.set_fact"][fact] for task in tasks if fact in task.get("ansible.builtin.set_fact", {})
    )


def _render(task_file, fact, variables):
    rendered = Templar(loader=DataLoader(), variables=variables).template(
        trust_as_template(_set_fact_expression(task_file, fact))
    )
    # ansible-core before data tagging renders the expression to "True"/"False".
    return str(rendered).strip() == "True"


@pytest.mark.parametrize(("version", "supported"), VERSIONS)
def test_preflight_auto_import_gate_follows_the_version(version, supported):
    for hub in ("primary", "secondary"):
        fact = f"acm_{hub}_auto_import_supported"
        assert _render(PREFLIGHT_TASK, fact, {f"acm_{hub}_version": version}) is supported


@pytest.mark.parametrize(("version", "supported"), VERSIONS)
def test_activation_auto_import_gate_follows_the_version(version, supported):
    rendered = _render(ACTIVATION_TASK, "_acm_secondary_supports_auto_import", {"_acm_secondary_version": version})
    assert rendered is supported
