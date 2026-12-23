# SPDX-License-Identifier: MIT
"""#418: collection preflight refuses an ACM minor that has no pinned controller contract.

Activation resolves the destination hub's minor with the acm_migration_evidence
`acm_minor` operation and refuses an unmapped one, but only after primary_prep has
changed the primary hub. Preflight (roles/preflight/tasks/validate_versions.yml) now
runs the same table lookup on every hub it reads through the `acm_minor_contract`
decision and records it as a critical result; primary_prep and the restore-only Argo CD
pause decide again at their own entry (roles/common/tasks/require_controller_contract.yml),
so a resumed run or a direct role entry is refused before any further change. The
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


def _read(*versions, status="ok"):
    resources = [{"metadata": {"name": f"hub-{i}"}, "status": {"currentVersion": v}} for i, v in enumerate(versions)]
    return {"read_status": status, "resources": resources}


def _decide(monkeypatch, version, *, check_mode=False, mch_read=None):
    class Capturing(RealAnsibleModule):
        def exit_json(self, **kwargs):
            raise _Exit(kwargs)

        def fail_json(self, **kwargs):
            raise _Exit({**kwargs, "failed": True})

    read = mch_read if mch_read is not None else _read(version)
    args: dict[str, object] = {"operation": "acm_minor_contract", "inputs": {"mch_read": read}}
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

    @pytest.mark.parametrize("version", ["5.1.0", "2.13.7", "2.12.9", "2.11.3", "2.18.0"])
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
        [
            ("2.14.2", "legacy_2_12_2_16"),
            ("2.16.0-rc1", "legacy_2_12_2_16"),
            ("2.17.0", "active_2_17"),
            ("5.0.1", "active_2_17"),
            ("5.0", "active_2_17"),
        ],
    )
    def test_a_pinned_minor_passes_with_its_contract(self, monkeypatch, version, contract):
        result = _decide(monkeypatch, version)

        assert result["supported"] is True and result["code"] is None
        assert result["controller_contract"] == contract
        assert contract in result["message"]

    def test_the_refusal_lists_the_accepted_minors_from_the_table(self, monkeypatch):
        result = _decide(monkeypatch, "5.1.0")
        accepted = ", ".join(migration_evidence.ACM_MINOR_CONTRACTS)
        assert result["message"].endswith(f"accepted minors: {accepted}")

    @pytest.mark.parametrize(
        ("mch_read", "code"),
        [
            pytest.param(_read(), "multiclusterhub_not_unique", id="none"),
            pytest.param(_read("2.14.2", "5.1.0"), "multiclusterhub_not_unique", id="two"),
            pytest.param(_read("2.14.2", status="error"), "multiclusterhub_unreadable", id="read-error"),
            pytest.param(_read("2.14.2", status="kind_not_served"), "multiclusterhub_unreadable", id="not-served"),
            pytest.param(
                {"resources": [{"status": {"currentVersion": "2.14.2"}}]},
                "multiclusterhub_unreadable",
                id="no-read-status",
            ),
        ],
    )
    def test_an_unproven_inventory_is_refused(self, monkeypatch, mch_read, code):
        result = _decide(monkeypatch, None, mch_read=mch_read)

        assert result.get("failed") is not True
        assert result["supported"] is False and result["code"] == code
        assert result["message"].startswith(f"{code}: ")

    def test_the_decision_is_driven_by_the_contract_table(self, monkeypatch):
        table = migration_evidence.ACM_MINOR_CONTRACTS
        saved = dict(table)
        try:
            table["5.1"] = "active_2_17"
            del table["2.14"]
            assert _decide(monkeypatch, "5.1.0")["supported"] is True
            assert _decide(monkeypatch, "2.14.2")["supported"] is False
        finally:  # restore in place and in order: the accepted list is printed in table order
            table.clear()
            table.update(saved)


class TestRoleWiring:
    """validate_versions.yml runs the decision per hub and records it as a critical result."""

    def setup_method(self):
        self.tasks = yaml.safe_load((ROLE_TASKS / "validate_versions.yml").read_text()) or []
        (self.decide,) = [t for t in self.tasks if (t.get(MODULE_TASK) or {}).get("operation") == "acm_minor_contract"]
        (self.record,) = [
            t
            for t in self.tasks
            if "preflight-acm-controller-contract-"
            in str((t.get("ansible.builtin.set_fact") or {}).get("acm_switchover_validation_results", ""))
        ]

    def _render(self, template, variables):
        return Templar(loader=DataLoader(), variables=variables).template(trust_as_template(template))

    @pytest.mark.parametrize(("restore_only", "hubs"), [(False, ["primary", "secondary"]), (True, ["secondary"])])
    def test_every_hub_preflight_reads_is_decided(self, restore_only, hubs):
        """Both hubs in a switchover; restore-only has no primary, so the secondary alone."""
        assert self.decide["register"] == "_acm_preflight_acm_minor"
        assert "when" not in self.decide
        loop = self._render(self.decide["loop"], {"acm_switchover_operation": {"restore_only": restore_only}})
        assert [item["hub"] for item in loop] == hubs

    @pytest.mark.parametrize(
        ("discovered", "read"),
        [
            ({"resources": [{"status": {"currentVersion": "2.14.2"}}]}, "ok"),
            ({"resources": []}, "ok"),
            ({}, "error"),
        ],
    )
    def test_the_whole_discovered_inventory_is_decided(self, discovered, read):
        """The decision sees every MultiClusterHub the k8s_info LIST returned, never the first one."""
        inputs = self.decide[MODULE_TASK]["inputs"]["mch_read"]
        variables = {"_acm_hub_mch": discovered}
        assert self._render(inputs["read_status"], variables) == read
        assert self._render(inputs["resources"], variables) == discovered.get("resources", [])
        assert self.decide["vars"]["_acm_hub_mch"] == "{{ _acm_preflight_discovery[item.hub ~ '_mch'] | default({}) }}"

    @pytest.mark.parametrize(
        ("resources", "version"),
        [
            ([{"status": {"currentVersion": "2.14.2"}}], "2.14.2"),
            ([{"status": {"currentVersion": "2.14.2"}}, {"status": {"currentVersion": "5.1.0"}}], ""),
            ([], ""),
        ],
    )
    def test_a_version_is_extracted_only_from_exactly_one_multiclusterhub(self, resources, version):
        (extract,) = [t for t in self.tasks if "acm_primary_version" in (t.get("ansible.builtin.set_fact") or {})]
        variables = {"_acm_preflight_discovery": {"primary_mch": {"resources": resources}}}
        rendered = self._render(extract["ansible.builtin.set_fact"]["acm_primary_version"], variables)
        assert str(rendered).strip() == version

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
                    "message": "unknown_acm_minor: ACM 5.1.0 (minor 5.1) has no pinned controller contract",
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
        item = {**decision, "version": "5.1.0", "item": {"hub": "secondary"}}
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
        assert result["details"]["version"] == "5.1.0"
        assert result["details"]["controller_contract"] == decision["controller_contract"]
        assert (result["recommended_action"] is None) is decision["supported"]


class TestEntryGateWiring:
    """Review round 1: the writers before activation decide again at their own entry."""

    COMMON = pathlib.Path(__file__).resolve().parents[2] / "roles" / "common" / "tasks"

    # The only tasks allowed ahead of an entry gate: read-only checkpoint rehydration, which the
    # play rescue needs (the recorded Argo CD run_id and per-hub scope) after a refusal.
    REHYDRATION = (
        "Rehydrate Argo CD run_id from checkpoint before pause",
        "Validate rehydrated Argo CD discovery namespaces from checkpoint",
        "Rehydrate Argo CD discovery namespaces from checkpoint before pause",
    )

    def _assert_gate_follows_only_rehydration(self, block, gate):
        before = block[:gate]
        assert [t.get("name") for t in before][-len(self.REHYDRATION) :] == list(self.REHYDRATION)
        for task in before[-len(self.REHYDRATION) :]:
            assert set(task) & {"ansible.builtin.set_fact", "ansible.builtin.assert"}, task["name"]

    def test_primary_prep_decides_both_hubs_before_any_other_phase_task(self):
        tasks = yaml.safe_load(
            (pathlib.Path(__file__).resolve().parents[2] / "roles" / "primary_prep" / "tasks" / "main.yml").read_text()
        )
        (phase,) = [t for t in tasks if t.get("name") == "Run primary_prep phase"]
        block = phase["block"]
        names = [t.get("name") for t in block]
        gate_index = names.index("Require a pinned controller contract on both hubs")
        assert gate_index == len(self.REHYDRATION)
        self._assert_gate_follows_only_rehydration(block, gate_index)
        assert gate_index < names.index("Discover primary hub resources")
        assert gate_index < names.index("Pause Argo CD auto-sync on primary hub when enabled")
        assert gate_index < names.index("Pause BackupSchedule on primary hub")
        gate = block[gate_index]
        assert gate["ansible.builtin.include_tasks"].endswith("/common/tasks/require_controller_contract.yml")
        assert gate["vars"] == {"_acm_contract_phase": "primary_prep", "_acm_contract_hubs": ["primary", "secondary"]}
        assert "when" not in gate

    def test_restore_only_decides_the_secondary_before_its_argocd_pause(self):
        plays = yaml.safe_load((TestRefusalStopsBeforeMutation.PLAYBOOKS / "restore_only.yml").read_text())
        (outer,) = plays[0]["tasks"]
        (phases,) = [t for t in outer["block"] if t.get("name", "").startswith("Run post-barrier")]
        names = [t.get("name") for t in phases["block"]]
        gate = names.index("Require a pinned controller contract on the secondary hub")
        assert gate == names.index("Pause Argo CD auto-sync on secondary hub before restore") - 1
        self._assert_gate_follows_only_rehydration(phases["block"], gate)
        task = phases["block"][gate]
        assert task["ansible.builtin.include_role"] == {
            "name": "tomazb.acm_switchover.common",
            "tasks_from": "require_controller_contract",
        }
        assert task["vars"]["_acm_contract_hubs"] == ["secondary"]
        # #517: the gate admits first; the remaining conditions decide whether it runs.
        admission, *conditions = task["when"]
        assert admission == "lookup('tomazb.acm_switchover.admit_internal_inputs')"
        templar = Templar(loader=DataLoader())
        for completed, runs in ((None, True), (["preflight"], True), (["preflight", "activation"], False)):
            enter = {} if completed is None else {"checkpoint": {"completed_phases": completed}}
            templar.available_variables = {"_checkpoint_enter": enter}
            decided = " and ".join("(%s)" % condition for condition in conditions)
            assert templar.template(trust_as_template("{{ (%s) | bool }}" % decided)) is runs

    def test_each_hub_is_one_fresh_strict_read_and_a_refusing_decision(self):
        tasks = yaml.safe_load((self.COMMON / "require_controller_contract_hub.yml").read_text())
        read, decide, refuse = tasks
        assert read["ansible.builtin.include_tasks"].endswith("/activation/tasks/strict_read.yml")
        assert read["vars"]["_acm_read"]["kind"] == "MultiClusterHub"
        assert read["vars"]["_acm_read"]["read_mode"] == "list"
        assert decide[MODULE_TASK] == {
            "operation": "acm_minor_contract",
            "inputs": {"mch_read": "{{ _acm_contract_mch_read }}"},
        }
        assert "ansible.builtin.fail" in refuse
        assert "before any further change" in refuse["ansible.builtin.fail"]["msg"]
        templar = Templar(loader=DataLoader(), variables={"_acm_contract_decision": {"supported": False}})
        assert templar.template(trust_as_template("{{ (%s) | bool }}" % refuse["when"])) is True

    def test_activation_resolves_the_live_minor_before_its_first_write(self):
        """Review round 2: the collection activation refuses an unpinned destination in
        discover_resources.yml (acm_minor fails the task) before the auto-import and Restore writes,
        on every entry the block runs for: a fresh run, a resume and a direct role entry."""
        tasks_dir = pathlib.Path(__file__).resolve().parents[2] / "roles" / "activation" / "tasks"
        main = yaml.safe_load((tasks_dir / "main.yml").read_text())
        (phase,) = [t for t in main if t.get("name") == "Run activation phase"]
        includes = [t.get("ansible.builtin.include_tasks", "") for t in phase["block"]]
        discover = includes.index("discover_resources.yml")
        assert "when" not in phase["block"][discover]
        assert discover < includes.index("manage_auto_import.yml") < includes.index("activate_restore.yml")
        discovery = yaml.safe_load((tasks_dir / "discover_resources.yml").read_text())
        (minor,) = [t for t in discovery if (t.get(MODULE_TASK) or {}).get("operation") == "acm_minor"]
        assert not {"when", "failed_when", "ignore_errors", "rescue"} & set(minor)
        assert discovery.index(minor) < 3, "the live minor is resolved right after the strict MultiClusterHub read"

    @pytest.mark.parametrize(
        ("hub", "key"), [("secondary", "multiclusterhubs"), ("primary", "primary_multiclusterhubs")]
    )
    def test_the_secondary_shares_activations_read_key_and_the_primary_has_its_own(self, hub, key):
        read, *_rest = yaml.safe_load((self.COMMON / "require_controller_contract_hub.yml").read_text())
        templar = Templar(loader=DataLoader(), variables={"_acm_contract_hub": hub})
        assert templar.template(trust_as_template(read["vars"]["_acm_read"]["key"])) == key


class TestRefusalStopsBeforeMutation:
    """Ordering pins for a fresh run: preflight precedes every phase role and stops on a critical
    result in every mode. They do not cover a resumed run (preflight skipped by its checkpoint) or a
    direct role entry; the entry gates above and tests/integration/test_acm_minor_contract_gate_runtime.py
    carry those."""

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
        # #517: the stop admits first; the remaining conditions decide whether it runs.
        admission, *conditions = stop["when"]
        assert admission == "lookup('tomazb.acm_switchover.admit_internal_inputs')"
        assert conditions
        assert all(templar.template(trust_as_template("{{ (%s) | bool }}" % c)) is True for c in conditions)
