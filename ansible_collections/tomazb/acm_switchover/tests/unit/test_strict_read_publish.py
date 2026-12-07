"""What the strict-read seam publishes, rendered with Ansible's own templar (#432 review round 2).

A caller that sets `_acm_read.return_resources: false` (the preflight thanos-object-storage Secret
check) must get exactly `{read_status, resources: [], resource_version}` from a pre-seeded
dry_run/validate fixture, whatever shape the fixture has: `read_status` is the fixture's when it is
one of the module's outcomes and `error` otherwise. A caller that does not set the option gets the
fixture as before.
"""

from pathlib import Path

import pytest
import yaml
from ansible.parsing.dataloader import DataLoader
from ansible.template import Templar

try:  # ansible-core 2.19+ templates only strings marked as trusted.
    from ansible.template import trust_as_template
except ImportError:  # pragma: no cover - ansible-core < 2.19

    def trust_as_template(value):
        return value


SEAM = Path(__file__).resolve().parents[2] / "roles" / "activation" / "tasks" / "strict_read.yml"
CANARY = "R432-SEEDED-SECRET-CANARY"


def _publish(variables):
    """Render the one publish task whose condition holds, as Ansible would, and return the fact."""
    tasks = yaml.safe_load(SEAM.read_text(encoding="utf-8"))
    publishers = [t for t in tasks if "{{ _acm_read_fact }}" in (t.get("ansible.builtin.set_fact") or {})]

    def applies(task):
        when = task.get("when", [])
        conditions = when if isinstance(when, list) else [when]
        templar = Templar(loader=DataLoader(), variables=variables)
        return all(templar.template(trust_as_template("{{ (%s) | bool }}" % c)) is True for c in conditions)

    (task,) = [t for t in publishers if applies(t)]
    expression = task["ansible.builtin.set_fact"]["{{ _acm_read_fact }}"]
    return Templar(loader=DataLoader(), variables=variables).template(trust_as_template(expression))


def _seeded(fixture, **read):
    return {
        "_acm_read": {"key": "probe", **read},
        "_acm_read_overridden": True,
        "acm_switchover_test_overrides": {"migration_reads": {"probe": fixture}},
    }


SHAPES = [
    pytest.param(
        {"read_status": "ok", "resources": [{"data": {"thanos.yaml": CANARY}}], "resource_version": "11"},
        {"read_status": "ok", "resources": [], "resource_version": "11"},
        id="mapping-with-resources",
    ),
    pytest.param(
        {"read_status": "not_found", "resources": [], "resource_version": None, "data": CANARY},
        {"read_status": "not_found", "resources": [], "resource_version": None},
        id="mapping-with-extra-keys",
    ),
    pytest.param(
        [{"read_status": "ok", "data": CANARY}],
        {"read_status": "error", "resources": [], "resource_version": None},
        id="list",
    ),
    pytest.param(CANARY, {"read_status": "error", "resources": [], "resource_version": None}, id="string"),
    pytest.param(
        "{'read_status': 'ok', 'resources': [], 'resource_version': '1', 'data': '%s'}" % CANARY,
        {"read_status": "error", "resources": [], "resource_version": None},
        id="string-like-a-mapping",
    ),
    pytest.param(
        {"read_status": ["ok", CANARY], "resources": [], "resource_version": "1"},
        {"read_status": "error", "resources": [], "resource_version": "1"},
        id="list-valued-status",
    ),
    pytest.param(
        {"read_status": "OK", "resources": []},
        {"read_status": "error", "resources": [], "resource_version": None},
        id="unknown-status",
    ),
    pytest.param(
        {"read_status": "kind_not_served", "resources": [], "resource_version": None},
        {"read_status": "kind_not_served", "resources": [], "resource_version": None},
        id="kind-not-served",
    ),
]


@pytest.mark.parametrize(("fixture", "expected"), SHAPES)
def test_a_withheld_seeded_read_publishes_only_its_outcome(fixture, expected):
    published = _publish(_seeded(fixture, return_resources=False))
    assert dict(published) == expected
    assert CANARY not in repr(published)


@pytest.mark.parametrize(
    "fixture",
    [
        {"read_status": "ok", "resources": [{"metadata": {"name": "cm"}}], "resource_version": "3"},
        {"read_status": "not_found", "resources": [], "resource_version": None, "extra": "kept"},
    ],
    ids=["ok", "extra-keys"],
)
def test_a_caller_without_the_option_gets_the_fixture_unchanged(fixture):
    assert dict(_publish(_seeded(fixture))) == fixture


def test_a_withheld_live_read_publishes_the_module_outcome():
    variables = {
        "_acm_read": {"key": "probe", "return_resources": False},
        "_acm_read_overridden": False,
        "_acm_live_read": {"read_status": "ok", "resources": [], "resource_version": "5"},
    }
    assert dict(_publish(variables)) == {"read_status": "ok", "resources": [], "resource_version": "5"}
