# SPDX-License-Identifier: MIT
"""#635: skip_observability_checks on a resume past preflight (owner decision 2026-12-08).

The rendered task files are evaluated with Ansible's own templar:

* adding the flag on a resume skips primary_prep's Thanos scale-down, post_activation's
  Observability verification and finalization's old-hub MultiClusterObservability deletion, and
  each of those phases says so once; an unchanged flag says nothing;
* the integrated decommission does not read the flag;
* dropping the flag on a resume of a run that started with it while Observability was detected
  is refused before the first phase, outside the playbooks' phase rescue;
* preflight records the raw detection next to the effective value, and a checkpoint written
  without it still resumes, refusing nothing and saying so.
"""

from __future__ import annotations

import pathlib

import pytest
import yaml
from ansible.parsing.dataloader import DataLoader
from ansible.template import Templar
from yaml_contract_helpers import _flatten_tasks, _when_text

from ansible_collections.tomazb.acm_switchover.plugins.module_utils.checkpoint import checkpoint_facts

try:  # ansible-core 2.19+ templates only strings marked as trusted.
    from ansible.template import trust_as_template
except ImportError:  # pragma: no cover - ansible-core < 2.19

    def trust_as_template(value):
        return value


# The persisted key names, spelled out: they are checkpoint content, and
# tests/test_checkpoint_state_parity.py pins the module constants to Python's.
KEY_PRIMARY_OBSERVABILITY_DETECTED = "primary_observability_detected"
KEY_SECONDARY_OBSERVABILITY_DETECTED = "secondary_observability_detected"

COLLECTION = pathlib.Path(__file__).resolve().parents[2]
ROLES = COLLECTION / "roles"
GATE = ROLES / "common" / "tasks" / "observability_skip_on_resume.yml"
ADDED = "skip_observability_checks was added on this resume"
REFUSED = "Resume refused: this run started with acm_switchover_features.skip_observability_checks: true"
LEGACY = "This checkpoint predates the raw Observability detection record"
INCLUDE_ROLE = "ansible.builtin.include_role"
INCLUDE_TASKS = "ansible.builtin.include_tasks"


def _load(path: pathlib.Path) -> list:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _template(variables: dict, expression):
    if not isinstance(expression, str):
        return expression
    return Templar(loader=DataLoader(), variables=variables).template(trust_as_template(expression))


def _holds(task: dict, variables: dict) -> bool:
    when = task.get("when", [])
    conditions = when if isinstance(when, list) else [when]
    return all(_template(variables, "{{ (%s) | bool }}" % condition) is True for condition in conditions)


def _with_task_vars(task: dict, variables: dict) -> dict:
    scoped = dict(variables)
    for name, expression in (task.get("vars") or {}).items():
        scoped[name] = _template(scoped, expression)
    return scoped


def _facts(primary=(True, True), secondary=(True, True)) -> dict:
    """Checkpoint facts as checkpoint_phase publishes them: (raw detection, effective value) per hub."""
    return {
        "primary_observability_detected": primary[0],
        "primary_has_observability": primary[1],
        "secondary_observability_detected": secondary[0],
        "secondary_has_observability": secondary[1],
    }


def _render_gate(facts: dict, *, flag: bool, mode: str = "execute", defined: dict | None = None) -> dict:
    """Run the gate's tasks in order; return the refusal message (or None) and the notes."""
    variables = {
        "_checkpoint_enter": {"skipped_phase": True, "facts": facts},
        "acm_switchover_features": {"skip_observability_checks": flag},
        "acm_switchover_execution": {"mode": mode},
        **(defined or {}),
    }
    refused: str | None = None
    notes: list[str] = []
    for task in _load(GATE):
        scoped = _with_task_vars(task, variables)
        if not _holds(task, scoped):
            continue
        if "ansible.builtin.fail" in task:
            refused = " ".join(_template(scoped, task["ansible.builtin.fail"]["msg"]).split())
            break
        notes.append(" ".join(_template(scoped, task["ansible.builtin.debug"]["msg"]).split()))
    return {"refused": refused, "notes": notes}


# --- dropping the flag on a resume ----------------------------------------------------------


@pytest.mark.parametrize("mode", ["execute", "dry_run"])
@pytest.mark.parametrize(
    ("primary", "secondary", "hubs"),
    [
        ((True, False), (True, False), "primary and secondary hubs"),
        ((True, False), (False, False), "primary hub"),
        ((False, False), (True, False), "secondary hub"),
    ],
    ids=["both", "primary", "secondary"],
)
def test_dropping_the_flag_on_a_resume_is_refused(primary, secondary, hubs, mode):
    outcome = _render_gate(_facts(primary, secondary), flag=False, mode=mode)

    message = outcome["refused"]
    assert message is not None and message.startswith(REFUSED)
    assert f"Observability was detected on the {hubs}," in message
    assert "preflight did not validate the Observability permissions" in message
    assert "Set acm_switchover_features.skip_observability_checks: true to keep the recorded decision" in message
    # Past activation a reset would discard the migration transaction: the reset is offered as
    # the pre-activation alternative only, with what it discards.
    assert (
        "A new run (acm_switchover_execution.checkpoint.reset: true) makes preflight validate Observability, "
        "but it discards this run's checkpoint, including a recorded migration journal, so use it only before "
        "activation." in message
    )


@pytest.mark.parametrize(
    ("facts", "flag", "mode"),
    [
        (_facts((True, False), (True, False)), True, "execute"),  # the kept flag
        (_facts((True, True), (True, True)), False, "execute"),  # started without the flag
        (_facts((True, True), (True, True)), True, "execute"),  # added on this resume
        (_facts((False, False), (False, False)), False, "execute"),  # nothing detected
        (_facts((True, False), (True, False)), False, "validate"),  # validate decides nothing
        (_facts((True, None), (True, None)), False, "execute"),  # effective value never recorded
    ],
    ids=["kept", "started-without", "added", "undetected", "validate", "effective-unrecorded"],
)
def test_a_resume_that_does_not_drop_the_flag_is_not_refused(facts, flag, mode):
    assert _render_gate(facts, flag=flag, mode=mode)["refused"] is None


@pytest.mark.parametrize("mode", ["execute", "dry_run"])
def test_a_run_whose_preflight_ran_in_this_play_is_not_refused(mode):
    """A rerun of preflight (checkpoint.reset_from: preflight) decides afresh, as Python does.

    A dry run does not write that preflight to the checkpoint, so the later role entries still
    read the old run's facts there; the decision this play's preflight made is the one that
    counts. Preflight publishes the raw detection only when it ran.
    """
    preflight_ran = {"_acm_primary_observability_detected": True, "_acm_secondary_observability_detected": True}

    outcome = _render_gate(_facts((True, False), (True, False)), flag=False, mode=mode, defined=preflight_ran)

    assert outcome == {"refused": None, "notes": []}


# --- a checkpoint written before the raw detection was recorded -----------------------------

LEGACY_FACTS = {
    "primary_observability_detected": None,
    "primary_has_observability": False,
    "secondary_observability_detected": None,
    "secondary_has_observability": True,
}


def test_a_checkpoint_without_raw_detection_resumes_unrefused_and_says_so():
    outcome = _render_gate(LEGACY_FACTS, flag=False)

    assert outcome["refused"] is None
    (note,) = outcome["notes"]
    assert note.startswith(LEGACY)
    assert "Observability work on the primary hub is skipped, on the secondary hub runs." in note


@pytest.mark.parametrize(
    ("flag", "defined"),
    [
        (True, None),  # the flag is set: there is nothing to refuse, so nothing to explain
        (
            False,
            {"acm_switchover_primary_has_observability": False, "acm_switchover_secondary_has_observability": True},
        ),  # an earlier entry of this play already restored the values and said so
    ],
    ids=["flag-set", "already-restored"],
)
def test_the_legacy_note_is_given_once_and_only_when_it_matters(flag, defined):
    assert _render_gate(LEGACY_FACTS, flag=flag, defined=defined)["notes"] == []


def test_a_checkpoint_with_raw_detection_has_no_legacy_note():
    assert _render_gate(_facts((True, True), (False, False)), flag=False)["notes"] == []


def test_checkpoint_facts_expose_raw_detection_and_never_invent_it():
    data = {
        KEY_PRIMARY_OBSERVABILITY_DETECTED: True,
        KEY_SECONDARY_OBSERVABILITY_DETECTED: "False",  # stringified on the ansible-core floor
    }
    facts = checkpoint_facts({"operational_data": data})
    assert facts[KEY_PRIMARY_OBSERVABILITY_DETECTED] is True
    assert facts[KEY_SECONDARY_OBSERVABILITY_DETECTED] is False

    legacy = checkpoint_facts({"operational_data": {"primary_has_observability": False}})
    assert legacy[KEY_PRIMARY_OBSERVABILITY_DETECTED] is None
    assert legacy[KEY_SECONDARY_OBSERVABILITY_DETECTED] is None

    malformed = checkpoint_facts({"operational_data": {KEY_PRIMARY_OBSERVABILITY_DETECTED: "maybe"}})
    assert malformed[KEY_PRIMARY_OBSERVABILITY_DETECTED] is None


# --- where the gate runs --------------------------------------------------------------------


@pytest.mark.parametrize("playbook", ["switchover.yml", "restore_only.yml"])
def test_the_playbooks_apply_the_gate_after_the_repause_and_outside_the_phase_rescue(playbook):
    outer = _load(COLLECTION / "playbooks" / playbook)[0]["tasks"][0]
    tasks = outer["block"]

    def index(predicate):
        (position,) = [i for i, task in enumerate(tasks) if predicate(task)]
        return position

    recovery = index(lambda t: (t.get(INCLUDE_ROLE) or {}).get("tasks_from") == "repause_recovery")
    gate = index(lambda t: (t.get(INCLUDE_ROLE) or {}).get("tasks_from") == "observability_skip_on_resume")
    phases = index(lambda t: "block" in t and "rescue" in t)
    assert recovery < gate < phases
    assert tasks[gate][INCLUDE_ROLE]["name"] == "tomazb.acm_switchover.common"
    assert "rescue" not in tasks[gate] and "rescue" not in outer
    # Only a resume past a completed preflight: preflight otherwise runs and decides afresh.
    assert "(_checkpoint_enter | default({})).skipped_phase" in _when_text(tasks[gate])
    assert "acm_switchover_backup_completed_assessed" in _when_text(tasks[gate])


@pytest.mark.parametrize(
    ("path", "restore"),
    [
        (ROLES / "common" / "tasks" / "guard_role_entry.yml", "Restore the recorded primary Observability fact"),
        (ROLES / "primary_prep" / "tasks" / "main.yml", "Rehydrate primary Observability fact"),
    ],
    ids=["guard-role-entry", "primary-prep"],
)
def test_each_direct_role_entry_applies_the_gate_before_restoring_the_observability_facts(path, restore):
    tasks = _flatten_tasks(_load(path))
    names = [task.get("name", "") for task in tasks]
    (gate,) = [
        i for i, t in enumerate(tasks) if str(t.get(INCLUDE_TASKS, "")).endswith("observability_skip_on_resume.yml")
    ]
    (restored,) = [i for i, name in enumerate(names) if name.startswith(restore)]
    assert gate < restored
    assert "when" not in tasks[gate]


# --- adding the flag on a resume ------------------------------------------------------------


def _message_task(tasks: list) -> dict:
    (task,) = [t for t in _flatten_tasks(tasks) if ADDED in str((t.get("ansible.builtin.debug") or {}).get("msg", ""))]
    return task


def _gated_task(tasks: list, target: str) -> dict:
    (task,) = [t for t in _flatten_tasks(tasks) if t.get(INCLUDE_TASKS) == target]
    return task


PHASES = [
    pytest.param(
        "primary_prep",
        "scale_observability.yml",
        "acm_switchover_primary_has_observability",
        "primary_prep skips the Thanos compactor scale-down.",
        id="primary-prep",
    ),
    pytest.param(
        "post_activation",
        "verify_observability.yml",
        "acm_switchover_secondary_has_observability",
        "post_activation skips the Observability verification.",
        id="post-activation",
    ),
    pytest.param(
        "finalization",
        "disable_old_hub_observability.yml",
        "acm_switchover_primary_has_observability",
        "finalization skips the old hub's MultiClusterObservability deletion.",
        id="finalization",
    ),
]


def _phase_variables(fact: str, recorded: bool, flag: bool, old_hub_action: str = "secondary") -> dict:
    return {
        fact: recorded,
        "acm_switchover_features": {"skip_observability_checks": flag},
        "acm_switchover_execution": {"mode": "execute"},
        "acm_switchover_operation": {"restore_only": False, "old_hub_action": old_hub_action},
    }


@pytest.mark.parametrize(("role", "target", "fact", "says"), PHASES)
@pytest.mark.parametrize(
    ("recorded", "flag", "runs", "said"),
    [
        (True, True, False, True),  # added on this resume
        (True, False, True, False),  # unchanged, without the flag
        (False, True, False, False),  # unchanged, with the flag (or nothing detected)
        (False, False, False, False),
    ],
    ids=["added", "unchanged-without", "unchanged-with", "undetected"],
)
def test_each_phase_honours_a_flag_added_on_a_resume_and_says_so(role, target, fact, says, recorded, flag, runs, said):
    tasks = _load(ROLES / role / "tasks" / "main.yml")
    variables = _phase_variables(fact, recorded, flag)

    assert _holds(_gated_task(tasks, target), variables) is runs
    message = _message_task(tasks)
    scoped = _with_task_vars(message, variables)
    assert _holds(message, scoped) is said
    if said:
        text = " ".join(_template(scoped, message["ansible.builtin.debug"]["msg"]).split())
        assert text.startswith(ADDED)
        assert text.endswith(says)


@pytest.mark.parametrize(("role", "target", "fact", "says"), PHASES)
def test_each_phase_says_it_before_the_work_it_skips(role, target, fact, says):
    tasks = _load(ROLES / role / "tasks" / "main.yml")
    order = _flatten_tasks(tasks)
    assert order.index(_message_task(tasks)) < order.index(_gated_task(tasks, target))


# --- the integrated decommission ------------------------------------------------------------


def test_the_integrated_decommission_does_not_read_the_flag_and_says_so():
    tasks = _load(ROLES / "finalization" / "tasks" / "main.yml")
    variables = _phase_variables("acm_switchover_primary_has_observability", True, True, "decommission")
    message = _message_task(tasks)
    scoped = _with_task_vars(message, variables)

    assert _holds(message, scoped) is True
    text = " ".join(_template(scoped, message["ansible.builtin.debug"]["msg"]).split())
    assert text.startswith(ADDED)
    assert "the integrated decommission does not read this flag" in text
    assert text.endswith("still follows acm_switchover_decommission.has_observability.")
    # The old-hub MCO deletion for a secondary disposition stays off for a decommission.
    assert _holds(_gated_task(tasks, "disable_old_hub_observability.yml"), variables) is False


@pytest.mark.parametrize("flag", [False, True])
@pytest.mark.parametrize("configured", ["auto", True, False])
def test_the_integrated_decommission_requests_the_same_mco_teardown_whatever_the_flag(flag, configured):
    handle = _load(ROLES / "finalization" / "tasks" / "handle_old_hub.yml")
    (include,) = [t for t in handle if (t.get(INCLUDE_ROLE) or {}).get("name") == "tomazb.acm_switchover.decommission"]
    assert "skip_observability" not in _when_text(include)
    (requested,) = [
        t
        for t in _load(ROLES / "decommission" / "tasks" / "delete_observability.yml")
        if "_acm_mco_requested" in (t.get("ansible.builtin.set_fact") or {})
    ]
    variables = {
        "acm_switchover_decommission": {"has_observability": configured},
        "acm_switchover_features": {"skip_observability_checks": flag},
        "acm_switchover_mco_record": None,
    }
    expected = configured is not False
    assert _template(variables, requested["ansible.builtin.set_fact"]["_acm_mco_requested"]) in (
        expected,
        str(expected),
    )


# --- preflight records the raw detection ----------------------------------------------------


def _preflight_detection(namespaces: list, *, restore_only: bool, flag: bool) -> dict:
    tasks = _flatten_tasks(_load(ROLES / "preflight" / "tasks" / "post_identity.yml"))
    variables = {
        "acm_switchover_preflight_summary": {"passed": True},
        "acm_switchover_operation": {"restore_only": restore_only},
        "acm_switchover_features": {"skip_observability_checks": flag},
        "acm_primary_namespace_names": namespaces,
        "acm_secondary_namespace_names": namespaces,
    }
    for name in ("Record raw Observability detection", "Record effective Observability detection"):
        (task,) = [t for t in tasks if t.get("name") == name]
        assert _holds(task, variables)
        for fact, expression in task["ansible.builtin.set_fact"].items():
            variables[fact] = _template(variables, expression)
    return variables


@pytest.mark.parametrize("flag", [False, True])
@pytest.mark.parametrize("restore_only", [False, True])
@pytest.mark.parametrize("present", [False, True])
def test_preflight_records_raw_detection_next_to_the_effective_value(present, restore_only, flag):
    namespaces = ["open-cluster-management"] + (["open-cluster-management-observability"] if present else [])
    facts = _preflight_detection(namespaces, restore_only=restore_only, flag=flag)

    def as_bool(value):
        return value is True or str(value).strip().lower() == "true"

    # Restore-only has no primary hub: detected false, as Python records it.
    assert as_bool(facts["_acm_primary_observability_detected"]) is (present and not restore_only)
    assert as_bool(facts["_acm_secondary_observability_detected"]) is present
    assert as_bool(facts["acm_switchover_primary_has_observability"]) is (present and not restore_only and not flag)
    assert as_bool(facts["acm_switchover_secondary_has_observability"]) is (present and not flag)


def test_preflight_persists_the_raw_detection_in_the_checkpoint():
    tasks = _flatten_tasks(_load(ROLES / "preflight" / "tasks" / "post_identity.yml"))
    (mark,) = [t for t in tasks if t.get("name") == "Mark checkpoint phase completion"]
    data = mark["tomazb.acm_switchover.checkpoint_phase"]["operational_data"]
    assert (
        data[KEY_PRIMARY_OBSERVABILITY_DETECTED] == "{{ _acm_primary_observability_detected | default(false) | bool }}"
    )
    assert (
        data[KEY_SECONDARY_OBSERVABILITY_DETECTED]
        == "{{ _acm_secondary_observability_detected | default(false) | bool }}"
    )
