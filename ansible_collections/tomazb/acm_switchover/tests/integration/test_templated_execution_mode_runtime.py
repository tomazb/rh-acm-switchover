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
    Path(literal.checkpoint_path).unlink(missing_ok=True)
    shutil.rmtree(Path(literal.checkpoint_path).parent / "identity-barrier-artifacts")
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
    """Ansible drops the mode from the arguments, so the input check passes and the barrier would
    take its default, execute. The roles see neither execute nor a preview."""
    run = run_distinct_hub_playbook(
        restore_only=restore_only,
        checkpoint_record=_bound_checkpoint(restore_only) if recorded else None,
        mode_text="{{ nowhere_defined | default(omit) }}",
    )

    output = _visible_output(run)
    assert run.completed.returncode != 0, output
    assert "acm_switchover_execution.mode" in output and "place_holder" not in output
    assert run.checkpoint_after == run.checkpoint_before
    assert run.checkpoint_stat_after == run.checkpoint_stat_before
    assert _write_requests(run) == []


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
