# SPDX-License-Identifier: MIT
"""#418: collection preflight refuses an ACM minor that has no pinned controller contract.

Activation resolves the destination hub's minor with the acm_migration_evidence
`acm_minor` operation and refuses an unmapped one, but only after primary_prep has
changed the primary hub. Preflight (roles/preflight/tasks/validate_versions.yml) now
runs the same table lookup on every hub it reads through the `preflight_acm_minor`
decision, records it as a critical result, and stops before any mutating role. The
Python half is tests/test_preflight_acm_minor_contract.py; the cross-form-factor
parity is tests/test_preflight_acm_minor_parity.py at the repository root.
"""

from __future__ import annotations

import json
import pathlib

import pytest
import yaml
from ansible.module_utils import basic
from ansible.module_utils.basic import AnsibleModule as RealAnsibleModule
from ansible.parsing.dataloader import DataLoader
from ansible.template import Templar

from ansible_collections.tomazb.acm_switchover.plugins.module_utils import migration_evidence
from ansible_collections.tomazb.acm_switchover.plugins.modules import acm_migration_evidence as module

try:  # ansible-core 2.19+ templates only strings marked as trusted.
    from ansible.template import trust_as_template
except ImportError:  # pragma: no cover - ansible-core < 2.19

    def trust_as_template(value):
        return value


ROLE_TASKS = pathlib.Path(__file__).resolve().parents[2] / "roles" / "preflight" / "tasks"
MODULE_TASK = "tomazb.acm_switchover.acm_migration_evidence"


class _Exit(SystemExit):
    def __init__(self, results):
        super().__init__(0)
        self.results = results


def _decide(monkeypatch, version, *, check_mode=False):
    class Capturing(RealAnsibleModule):
        def exit_json(self, **kwargs):
            raise _Exit(kwargs)

        def fail_json(self, **kwargs):
            raise _Exit({**kwargs, "failed": True})

    args: dict[str, object] = {"operation": "preflight_acm_minor", "inputs": {"version": version}}
    if check_mode:
        args["_ansible_check_mode"] = True
    monkeypatch.setattr(module, "AnsibleModule", Capturing)
    monkeypatch.setattr(basic, "_ANSIBLE_ARGS", json.dumps({"ANSIBLE_MODULE_ARGS": args}).encode("utf-8"))
    if hasattr(basic, "_ANSIBLE_PROFILE"):
        monkeypatch.setattr(basic, "_ANSIBLE_PROFILE", "legacy")
    with pytest.raises(_Exit) as exited:
        module.main()
    return exited.value.results


class TestDecision:
    """The refusal is a returned decision, so preflight reports it like every other finding."""

    @pytest.mark.parametrize("version", ["5.0.1", "2.11.3", "2.18.0"])
    @pytest.mark.parametrize("check_mode", [False, True])
    def test_an_unmapped_minor_is_refused_with_unknown_acm_minor(self, monkeypatch, version, check_mode):
        result = _decide(monkeypatch, version, check_mode=check_mode)

        assert result.get("failed") is not True and result["changed"] is False
        assert result["supported"] is False and result["code"] == "unknown_acm_minor"
        assert result["controller_contract"] is None
        assert result["acm_minor"] == ".".join(version.split(".")[:2])
        assert result["message"].startswith("unknown_acm_minor: ") and version in result["message"]

    @pytest.mark.parametrize("version", ["", "unknown", "v2.14.2", "2", "garbage"])
    def test_an_unparseable_version_fails_closed(self, monkeypatch, version):
        result = _decide(monkeypatch, version)

        assert result["supported"] is False and result["code"] == "unknown_acm_minor"
        assert result["acm_minor"] is None and result["controller_contract"] is None
        assert "not parseable" in result["message"]

    @pytest.mark.parametrize(
        ("version", "contract"),
        [("2.14.2", "legacy_2_12_2_16"), ("2.16.0-rc1", "legacy_2_12_2_16"), ("2.17.0", "active_2_17")],
    )
    def test_a_pinned_minor_passes_with_its_contract(self, monkeypatch, version, contract):
        result = _decide(monkeypatch, version)

        assert result["supported"] is True and result["code"] is None
        assert result["controller_contract"] == contract
        assert contract in result["message"]

    def test_the_refusal_lists_the_accepted_minors_from_the_table(self, monkeypatch):
        result = _decide(monkeypatch, "5.0.1")
        accepted = ", ".join(migration_evidence.ACM_MINOR_CONTRACTS)
        assert result["message"].endswith(f"accepted minors: {accepted}")

    def test_the_decision_is_driven_by_the_contract_table(self, monkeypatch):
        table = migration_evidence.ACM_MINOR_CONTRACTS
        saved = dict(table)
        try:
            table["5.0"] = "active_2_17"
            del table["2.14"]
            assert _decide(monkeypatch, "5.0.1")["supported"] is True
            assert _decide(monkeypatch, "2.14.2")["supported"] is False
        finally:  # restore in place and in order: the accepted list is printed in table order
            table.clear()
            table.update(saved)


class TestRoleWiring:
    """validate_versions.yml runs the decision per hub and records it as a critical result."""

    def setup_method(self):
        self.tasks = yaml.safe_load((ROLE_TASKS / "validate_versions.yml").read_text()) or []
        (self.decide,) = [t for t in self.tasks if (t.get(MODULE_TASK) or {}).get("operation") == "preflight_acm_minor"]
        (self.record,) = [
            t
            for t in self.tasks
            if "preflight-acm-controller-contract-"
            in str((t.get("ansible.builtin.set_fact") or {}).get("acm_switchover_validation_results", ""))
        ]

    def _render(self, template, variables):
        return Templar(loader=DataLoader(), variables=variables).template(trust_as_template(template))

    @pytest.mark.parametrize(
        ("restore_only", "hubs"),
        [(False, [("primary", "2.14.2"), ("secondary", "5.0.1")]), (True, [("secondary", "5.0.1")])],
    )
    def test_every_hub_preflight_reads_is_decided(self, restore_only, hubs):
        """Both hubs in a switchover; restore-only has no primary, so the secondary alone."""
        assert self.decide[MODULE_TASK]["inputs"] == {"version": "{{ item.version }}"}
        assert self.decide["register"] == "_acm_preflight_acm_minor"
        assert "when" not in self.decide
        loop = self._render(
            self.decide["loop"],
            {
                "acm_switchover_operation": {"restore_only": restore_only},
                "acm_primary_version": "2.14.2",
                "acm_secondary_version": "5.0.1",
            },
        )
        assert [(item["hub"], item["version"]) for item in loop] == hubs

    def test_the_decision_runs_after_both_versions_are_extracted(self):
        positions = {
            name: index
            for index, task in enumerate(self.tasks)
            for name in (task.get("ansible.builtin.set_fact") or {})
            if name in ("acm_primary_version", "acm_secondary_version")
        }
        assert set(positions) == {"acm_primary_version", "acm_secondary_version"}
        assert max(positions.values()) < self.tasks.index(self.decide) < self.tasks.index(self.record)

    @pytest.mark.parametrize(
        ("decision", "status"),
        [
            (
                {
                    "supported": False,
                    "code": "unknown_acm_minor",
                    "acm_minor": "5.0",
                    "controller_contract": None,
                    "message": "unknown_acm_minor: ACM 5.0.1 (minor 5.0) has no pinned controller contract",
                },
                "fail",
            ),
            (
                {
                    "supported": True,
                    "code": None,
                    "acm_minor": "2.14",
                    "controller_contract": "legacy_2_12_2_16",
                    "message": "ACM 2.14.2 (minor 2.14) maps to the pinned controller contract legacy_2_12_2_16",
                },
                "pass",
            ),
        ],
    )
    def test_each_decision_is_a_critical_result_carrying_its_code(self, decision, status):
        assert self.record["loop"] == "{{ _acm_preflight_acm_minor.results }}"
        item = {**decision, "item": {"hub": "secondary", "version": "5.0.1"}}
        rendered = self._render(
            self.record["ansible.builtin.set_fact"]["acm_switchover_validation_results"],
            {"acm_switchover_validation_results": [{"id": "earlier"}], "item": item},
        )

        assert rendered[0] == {"id": "earlier"}
        (result,) = rendered[1:]
        assert result["id"] == "preflight-acm-controller-contract-secondary"
        assert result["severity"] == "critical" and result["status"] == status
        assert result["message"] == decision["message"]
        assert result["details"]["code"] == decision["code"]
        assert result["details"]["version"] == "5.0.1"
        assert result["details"]["controller_contract"] == decision["controller_contract"]
        assert (result["recommended_action"] is None) is decision["supported"]


class TestRefusalStopsBeforeMutation:
    """The execute-mode stop is structural: these pins carry it, the validate-mode fixture cannot."""

    PLAYBOOKS = pathlib.Path(__file__).resolve().parents[2] / "playbooks"
    INCLUDE_ROLE = "ansible.builtin.include_role"

    def _post_barrier_block(self, playbook):
        plays = yaml.safe_load((self.PLAYBOOKS / playbook).read_text())
        (outer,) = plays[0]["tasks"]
        (phases,) = [t for t in outer["block"] if t.get("name", "").startswith("Run post-barrier")]
        return phases["block"]

    def _position(self, tasks, predicate):
        (index,) = [i for i, task in enumerate(tasks) if predicate(task.get(self.INCLUDE_ROLE) or {})]
        return index

    @pytest.mark.parametrize(
        ("playbook", "first_mutating_role"),
        [("switchover.yml", "tomazb.acm_switchover.primary_prep"), ("restore_only.yml", None)],
    )
    def test_post_identity_preflight_runs_before_any_phase_role(self, playbook, first_mutating_role):
        tasks = self._post_barrier_block(playbook)
        preflight = self._position(tasks, lambda role: role.get("tasks_from") == "post_identity")
        phase_roles = [
            i
            for i, task in enumerate(tasks)
            if (task.get(self.INCLUDE_ROLE) or {}).get("name", "").startswith("tomazb.acm_switchover.")
            and (task.get(self.INCLUDE_ROLE) or {}).get("name") != "tomazb.acm_switchover.preflight"
        ]
        assert phase_roles and preflight < min(phase_roles)
        if first_mutating_role:
            assert preflight < self._position(tasks, lambda role: role.get("name") == first_mutating_role)

    @pytest.mark.parametrize("mode", ["execute", "dry_run", "validate"])
    def test_a_critical_failure_stops_preflight_in_every_mode(self, mode):
        tasks = yaml.safe_load((ROLE_TASKS / "post_identity.yml").read_text())
        (stop,) = [t for t in tasks if t.get("name") == "Stop on critical preflight failures"]
        assert "ansible.builtin.fail" in stop
        variables = {
            "acm_switchover_execution": {"mode": mode},
            "acm_switchover_preflight_summary": {"passed": False},
            "_checkpoint_enter": {},
        }
        templar = Templar(loader=DataLoader(), variables=variables)
        assert all(templar.template(trust_as_template("{{ (%s) | bool }}" % c)) is True for c in stop["when"])
