"""#718: a shipped playbook whose execution mode is a template runs like the mode it renders.

Extra vars hold ``mode: "{{ run_mode }}"`` as text. The roles render it. The checkpoint action read
the text, so a templated preview saved its transitions, and was refused once an executing
transition needed a recorded hub identity (#681).
"""

from __future__ import annotations

import json
import re
import shutil
from pathlib import Path
from typing import Any

import pytest

from ansible_collections.tomazb.acm_switchover.tests.integration.test_distinct_hub_identity_barrier import (
    _schema_2_checkpoint,
    _visible_output,
    _write_requests,
)


def _bound_checkpoint(restore_only: bool) -> dict:
    record = _schema_2_checkpoint(primary_uid="LIVE-PRIMARY", secondary_uid="LIVE-SECONDARY")
    if restore_only:
        record["operation_identity"].update(
            primary_context="", primary_cluster_uid="", restore_only=True, method="full", old_hub_action="none"
        )
    return record


def _outcome(run) -> dict:
    """What the run did, without the times and the generated run id."""
    record = run.checkpoint
    results = re.findall(
        r"^TASK \[(.*?)\]|^(ok|changed|skipping|fatal|failed|included): ", run.completed.stdout, flags=re.M
    )
    return {
        "returncode": run.completed.returncode,
        "tasks": results,
        "writes": [(request["method"], request["path"]) for request in _write_requests(run)],
        "recorded": (record.get("completed_phases"), record.get("phase_status"), record.get("operation_identity")),
        "errors": [error["phase"] for error in record.get("errors", [])],
    }


def _forget(run) -> None:
    """Remove what a run left, so that the next one in the same directory starts alike."""
    Path(run.checkpoint_path).unlink(missing_ok=True)
    shutil.rmtree(Path(run.checkpoint_path).parent / "identity-barrier-artifacts")


@pytest.mark.parametrize("mode", ["execute", "dry_run", "validate"])
@pytest.mark.parametrize("recorded", [False, True], ids=["no-checkpoint", "bound-checkpoint"])
@pytest.mark.parametrize("restore_only", [False, True], ids=["switchover", "restore-only"])
def test_a_shipped_playbook_runs_like_the_mode_its_template_renders(
    run_distinct_hub_playbook, restore_only, recorded, mode
):
    uids = {"primary": {"cluster_uid": "LIVE-PRIMARY"}, "secondary": {"cluster_uid": "LIVE-SECONDARY"}}

    def run(**kwargs):
        return run_distinct_hub_playbook(
            mode=mode,
            restore_only=restore_only,
            checkpoint_record=_bound_checkpoint(restore_only) if recorded else None,
            variables={"acm_switchover_test_overrides": {"non_live_hub_identities": uids}},
            **kwargs,
        )

    literal = run()
    _forget(literal)
    templated = run(mode_text="{{ run_mode }}")

    assert _outcome(templated) == _outcome(literal)
    if mode == "execute":
        assert templated.checkpoint["operation_identity"]["secondary_cluster_uid"] == "LIVE-SECONDARY"
        assert "preflight" in templated.checkpoint["completed_phases"]
    else:
        assert templated.completed.returncode == 0, _visible_output(templated)
        assert templated.checkpoint_after == templated.checkpoint_before
        assert templated.checkpoint_stat_after == templated.checkpoint_stat_before
        assert _write_requests(templated) == []


@pytest.mark.parametrize("recorded", [False, True], ids=["no-checkpoint", "bound-checkpoint"])
@pytest.mark.parametrize("restore_only", [False, True], ids=["switchover", "restore-only"])
def test_a_shipped_playbook_refuses_an_omitted_mode_before_any_checkpoint_write(
    run_distinct_hub_playbook, restore_only, recorded
):
    """Ansible drops the mode from the arguments, so the settings check (#630) sees a dictionary
    without one and refuses it, where the barrier would have taken its default, execute."""
    run = run_distinct_hub_playbook(
        restore_only=restore_only,
        checkpoint_record=_bound_checkpoint(restore_only) if recorded else None,
        mode_text="{{ nowhere_defined | default(omit) }}",
    )

    output = _visible_output(run)
    assert run.completed.returncode != 0, output
    assert "acm_switchover_execution is missing mode." in output and "place_holder" not in output
    assert run.checkpoint_after == run.checkpoint_before
    assert run.checkpoint_stat_after == run.checkpoint_stat_before
    assert run.primary_requests == [] and run.secondary_requests == []


@pytest.mark.parametrize("restore_only", [False, True], ids=["switchover", "restore-only"])
def test_a_shipped_playbook_still_reports_a_mistyped_mode(run_distinct_hub_playbook, restore_only):
    """The preflight input check names the value in its report, before any checkpoint task runs."""
    run = run_distinct_hub_playbook(mode="exec", restore_only=restore_only, checkpoint_record=None)

    assert run.completed.returncode != 0
    assert "Preflight failed with 1 critical finding(s)" in _visible_output(run)
    reports = Path(run.checkpoint_path).parent / "identity-barrier-artifacts"
    assert "Invalid execution.mode 'exec'" in json.dumps(
        json.loads((reports / "preflight-report.json").read_text())["results"]
    )
    assert run.checkpoint_after is None and _write_requests(run) == []


OMITTED = "nowhere_defined | default(omit)"
# The whole mapping as one template. ansible-core 2.19 and later drop the omitted key while rendering it.
WHOLE_MAPPING: dict[str, dict[str, Any]] = {
    "alias": {"mode_text": "{{ %s }}" % OMITTED, "execution_text": "{{ supplied_execution }}"},
    "combine": {
        "omit_execution_mode": True,
        "execution_text": "{{ supplied_execution | combine({'mode': %s}) }}" % OMITTED,
    },
}
PLAYBOOKS = pytest.mark.parametrize("playbook", ["preflight.yml", "switchover.yml", "restore_only.yml"])


@pytest.mark.parametrize("reset", [False, True], ids=["plain", "reset"])
@pytest.mark.parametrize("shape", WHOLE_MAPPING)
@PLAYBOOKS
def test_an_omitted_mode_in_a_whole_mapping_template_is_refused_before_any_read(
    run_distinct_hub_playbook, playbook, shape, reset
):
    """The barrier would run as execute: it read both hubs, and with a reset it discarded the journal."""
    restore_only = playbook == "restore_only.yml"
    record = _bound_checkpoint(restore_only)
    record["operational_data"]["migration_backups"] = {"schema_version": 2}

    run = run_distinct_hub_playbook(
        playbook=playbook,
        restore_only=restore_only,
        checkpoint_record=record if reset else None,
        variables={"acm_switchover_execution": {"checkpoint": {"reset": reset}}},
        **WHOLE_MAPPING[shape],
    )

    output = _visible_output(run)
    assert run.completed.returncode != 0, output
    assert "acm_switchover_execution is missing mode." in output and "place_holder" not in output
    assert run.checkpoint_after == run.checkpoint_before
    assert run.checkpoint_stat_after == run.checkpoint_stat_before
    assert run.primary_requests == [] and run.secondary_requests == []


@PLAYBOOKS
def test_a_whole_mapping_template_runs_like_its_literal(run_distinct_hub_playbook, playbook):
    def run(**kwargs):
        return run_distinct_hub_playbook(playbook=playbook, restore_only=playbook == "restore_only.yml", **kwargs)

    literal = run()
    _forget(literal)
    templated = run(execution_text="{{ supplied_execution }}")

    assert _outcome(templated) == _outcome(literal)
    assert templated.checkpoint["operation_identity"]["secondary_cluster_uid"] == "LIVE-SECONDARY"
    assert "cannot be rendered" not in _visible_output(templated)
