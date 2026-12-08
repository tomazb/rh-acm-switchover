"""Parity contract: ``skip_observability_checks`` on a resume past preflight (#635).

The Python CLI applies the flag in its phase adapters (acm_switchover.py) and refuses a dropped
flag in lib/workflow.py; the collection applies it in each phase role and refuses a dropped flag
in roles/common/tasks/observability_skip_on_resume.yml. They share no code. This test drives the
Python adapters and refusal over a recorded state, renders the collection task files with
Ansible's own templar over the same recorded facts, and requires the same decisions.

Both sides are compared at a resume past a completed preflight. Where the resume point itself
differs (Python re-runs preflight while its stored phase is still PREFLIGHT, the collection skips
a completed preflight; #587), neither side is asked to decide anything here.
"""

import logging
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest
import yaml
from ansible.parsing.dataloader import DataLoader
from ansible.template import Templar

from acm_switchover import _run_phase_finalization, _run_phase_post_activation, _run_phase_primary_prep
from lib.constants import MANAGED_CLUSTER_EXPECTATION_DERIVED_FROM_PREFLIGHT
from lib.run_record import HubFacts, RunRecord
from lib.utils import Phase, StateManager
from lib.workflow import _observability_skip_drop_refusal

try:  # ansible-core 2.19+ templates only strings marked as trusted.
    from ansible.template import trust_as_template
except ImportError:  # pragma: no cover - ansible-core < 2.19

    def trust_as_template(value):
        return value


ROLES = Path(__file__).resolve().parents[2] / "ansible_collections/tomazb/acm_switchover/roles"
GATE = ROLES / "common/tasks/observability_skip_on_resume.yml"
PY_ADDED = "--skip-observability-checks was added on this resume"
COL_ADDED = "skip_observability_checks was added on this resume"
LOGGER = "test.observability_skip_resume_parity"


def _template(variables, expression):
    if not isinstance(expression, str):
        return expression
    return Templar(loader=DataLoader(), variables=variables).template(trust_as_template(expression))


def _holds(task, variables):
    when = task.get("when", [])
    conditions = when if isinstance(when, list) else [when]
    return all(_template(variables, "{{ (%s) | bool }}" % condition) is True for condition in conditions)


def _scoped(task, variables):
    scoped = dict(variables)
    for name, expression in (task.get("vars") or {}).items():
        scoped[name] = _template(scoped, expression)
    return scoped


def _flatten(tasks):
    for task in tasks or []:
        yield task
        for key in ("block", "rescue", "always"):
            yield from _flatten(task.get(key))


def _state(tmp_path, primary, secondary):
    state = StateManager(str(tmp_path / "state.json"))
    record = RunRecord(state)
    record.record_hub_facts(
        HubFacts(
            primary_version="2.14.0",
            primary_observability_detected=primary[0],
            primary_has_observability=primary[1],
            secondary_version="2.14.0",
            secondary_observability_detected=secondary[0],
            secondary_has_observability=secondary[1],
            has_observability=primary[1] or secondary[1],
        )
    )
    record.record_managed_cluster_expectation(
        names=["cluster-a"], count=1, mode=MANAGED_CLUSTER_EXPECTATION_DERIVED_FROM_PREFLIGHT
    )
    return state


def _collection_facts(primary, secondary):
    return {
        "primary_observability_detected": primary[0],
        "primary_has_observability": primary[1],
        "secondary_observability_detected": secondary[0],
        "secondary_has_observability": secondary[1],
    }


# --- dropping the flag on a resume ----------------------------------------------------------

HUB_STATES = {"undetected": (False, False), "started-without": (True, True), "started-with": (True, False)}


def _collection_refusal(facts, flag):
    variables = {
        "_checkpoint_enter": {"skipped_phase": True, "facts": facts},
        "acm_switchover_features": {"skip_observability_checks": flag},
        "acm_switchover_execution": {"mode": "execute"},
    }
    (refusal,) = [task for task in yaml.safe_load(GATE.read_text(encoding="utf-8")) if "ansible.builtin.fail" in task]
    scoped = _scoped(refusal, variables)
    if not _holds(refusal, scoped):
        return None
    return " ".join(_template(scoped, refusal["ansible.builtin.fail"]["msg"]).split())


@pytest.mark.parametrize("flag", [False, True], ids=["flag-absent", "flag-set"])
@pytest.mark.parametrize("secondary", sorted(HUB_STATES))
@pytest.mark.parametrize("primary", sorted(HUB_STATES))
@pytest.mark.parametrize("phase", [Phase.PRIMARY_PREP, Phase.POST_ACTIVATION, Phase.FINALIZATION], ids=str)
def test_both_form_factors_refuse_the_same_dropped_flag(tmp_path, phase, primary, secondary, flag):
    state = _state(tmp_path, HUB_STATES[primary], HUB_STATES[secondary])
    python = _observability_skip_drop_refusal(SimpleNamespace(skip_observability_checks=flag), state, phase)
    collection = _collection_refusal(_collection_facts(HUB_STATES[primary], HUB_STATES[secondary]), flag)

    assert (python is None) is (collection is None)
    if python is not None:
        refused_hubs = [hub for hub, name in (("primary", primary), ("secondary", secondary)) if name == "started-with"]
        where = " and ".join(refused_hubs) + (" hubs" if len(refused_hubs) > 1 else " hub")
        assert f"Observability was detected on the {where}," in python
        assert f"Observability was detected on the {where}," in collection
        assert not flag and refused_hubs


def test_neither_form_factor_refuses_a_record_without_raw_detection(tmp_path):
    """A record written without raw detection proves nothing about the flag at the start."""
    state = StateManager(str(tmp_path / "state.json"))
    state._set_config("primary_has_observability", False)
    state._set_config("secondary_has_observability", False)
    args = SimpleNamespace(skip_observability_checks=False)

    assert _observability_skip_drop_refusal(args, state, Phase.POST_ACTIVATION) is None
    legacy = {
        "primary_observability_detected": None,
        "primary_has_observability": False,
        "secondary_observability_detected": None,
        "secondary_has_observability": False,
    }
    assert _collection_refusal(legacy, False) is None


# --- adding the flag on a resume ------------------------------------------------------------


def _python_args(flag, old_hub_action):
    return SimpleNamespace(
        skip_observability_checks=flag,
        old_hub_action=old_hub_action,
        restore_only=False,
        dry_run=False,
        argocd_manage=False,
        manage_auto_import_strategy=False,
        min_managed_clusters=None,
    )


def _python_phase(tmp_path, caplog, phase, recorded, flag, old_hub_action="secondary"):
    """Return what the Python module received and whether the run said the flag was added."""
    state = _state(tmp_path, (recorded, recorded), (recorded, recorded))
    args = _python_args(flag, old_hub_action)
    logger = logging.getLogger(LOGGER)
    caplog.clear()
    if phase == "primary_prep":
        with patch("acm_switchover.PrimaryPreparation") as cls:
            cls.return_value.prepare.return_value = True
            assert _run_phase_primary_prep(args, state, Mock(), Mock(), logger)
        received = cls.call_args.args[3]
    elif phase == "post_activation":
        with patch("acm_switchover.PostActivationVerification") as cls:
            cls.return_value.verify.return_value = True
            assert _run_phase_post_activation(args, state, None, Mock(), logger)
        received = cls.call_args.args[2]
    else:
        with patch("acm_switchover.Finalization") as cls:
            cls.return_value.finalize.return_value = True
            assert _run_phase_finalization(args, state, Mock(), Mock(), logger)
        received = cls.call_args.kwargs["primary_has_observability"]
    said = [r for r in caplog.records if PY_ADDED in r.getMessage()]
    assert len(said) <= 1
    return received, bool(said)


COLLECTION_PHASES = {
    "primary_prep": ("scale_observability.yml", "acm_switchover_primary_has_observability"),
    "post_activation": ("verify_observability.yml", "acm_switchover_secondary_has_observability"),
    "finalization": ("disable_old_hub_observability.yml", "acm_switchover_primary_has_observability"),
}


def _collection_phase(phase, recorded, flag, old_hub_action="secondary"):
    """Return whether the role runs its Observability work and whether it says the flag was added."""
    target, fact = COLLECTION_PHASES[phase]
    tasks = list(_flatten(yaml.safe_load((ROLES / phase / "tasks/main.yml").read_text(encoding="utf-8"))))
    variables = {
        fact: recorded,
        "acm_switchover_features": {"skip_observability_checks": flag},
        "acm_switchover_execution": {"mode": "execute"},
        "acm_switchover_operation": {"restore_only": False, "old_hub_action": old_hub_action},
    }
    (work,) = [t for t in tasks if t.get("ansible.builtin.include_tasks") == target]
    (message,) = [t for t in tasks if COL_ADDED in str((t.get("ansible.builtin.debug") or {}).get("msg", ""))]
    return _holds(work, variables), _holds(message, _scoped(message, variables))


@pytest.mark.parametrize("flag", [False, True], ids=["flag-absent", "flag-set"])
@pytest.mark.parametrize("recorded", [False, True], ids=["recorded-off", "recorded-on"])
@pytest.mark.parametrize("phase", sorted(COLLECTION_PHASES))
def test_both_form_factors_honour_an_added_flag_and_say_so_in_the_same_phases(tmp_path, caplog, phase, recorded, flag):
    caplog.set_level(logging.INFO, logger=LOGGER)
    python_runs, python_said = _python_phase(tmp_path, caplog, phase, recorded, flag)
    collection_runs, collection_said = _collection_phase(phase, recorded, flag)

    assert python_runs is collection_runs is (recorded and not flag)
    assert python_said is collection_said is (recorded and flag)


@pytest.mark.parametrize("flag", [False, True], ids=["flag-absent", "flag-set"])
def test_neither_integrated_decommission_changes_with_an_added_flag(tmp_path, caplog, flag):
    """Python keeps the recorded decision; the collection's decommission never reads the flag.

    Both say so when the flag was added. The collection's MCO request itself follows
    acm_switchover_decommission.has_observability, not the preflight record, which is a
    separate, pre-existing difference outside this contract.
    """
    caplog.set_level(logging.INFO, logger=LOGGER)
    python_received, python_said = _python_phase(tmp_path, caplog, "finalization", True, flag, "decommission")
    collection_runs, collection_said = _collection_phase("finalization", True, flag, "decommission")

    assert python_received is True
    assert collection_runs is False  # the secondary-disposition MCO deletion is not the decommission path
    assert python_said is collection_said is flag
