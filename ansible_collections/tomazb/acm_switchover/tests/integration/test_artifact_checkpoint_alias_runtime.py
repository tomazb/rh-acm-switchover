"""#683 shipped-playbook runtime: a report path that names the checkpoint never overwrites it.

``checkpoint.path`` is set to the very file the playbook's final report is written to
(``<report_dir>/switchover-report.json`` or ``restore-only-report.json``). The report
writer must refuse that destination before opening or chmodding it, the checkpoint must
keep its content and its 0600 mode, and the refusal must not hide the run's own failure.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
import yaml

from ansible_collections.tomazb.acm_switchover.tests.conftest import _ansible_env, _seed_fixture_defaults
from ansible_collections.tomazb.acm_switchover.tests.integration.argocd_fake_api import FakeArgoCDHub
from ansible_collections.tomazb.acm_switchover.tests.integration.preflight_fake_api import take_preflight_inventory
from ansible_collections.tomazb.acm_switchover.tests.settings_payloads import complete_settings

RUN_ID = "artifact-alias-run"
_VECTORS = Path(__file__).resolve().parents[5] / "tests" / "fixtures" / "r4_04_migration_evidence_vectors.json"
_REFUSAL = "resolves to the checkpoint file"


def _journal() -> dict:
    cases = json.loads(_VECTORS.read_text(encoding="utf-8"))["cases"]
    return next(case["input"] for case in cases if case["id"] == "transition-pre-to-completed")["previous"]


def _checkpoint(*, restore_only: bool) -> dict:
    """A schema 2.0 checkpoint past primary_prep that holds a migration journal."""
    return {
        "schema_version": "2.0",
        "phase": "primary_prep",
        "phase_status": "pass",
        "completed_phases": ["preflight", "primary_prep"],
        "operational_data": {
            "argocd_run_id": RUN_ID,
            "argocd_discovery_namespaces": {"primary": ["argocd"], "secondary": ["argocd"]},
            "expected_managed_cluster_names": [],
            "expected_managed_cluster_count": 0,
            "primary_has_observability": False,
            "secondary_has_observability": False,
            "migration_backups": _journal(),
        },
        "operation_identity": {
            "primary_context": "" if restore_only else "primary-hub",
            "secondary_context": "secondary-hub",
            "primary_cluster_uid": "" if restore_only else "LIVE-PRIMARY",
            "secondary_cluster_uid": "LIVE-SECONDARY",
            "method": "full" if restore_only else "passive",
            "activation_method": "patch",
            "restore_only": restore_only,
            "old_hub_action": "none" if restore_only else "secondary",
            "collection_version": "",
        },
        "errors": [],
        "report_refs": [],
        "created_at": "2026-12-12T00:00:00+00:00",
        "updated_at": "2026-12-12T00:00:00+00:00",
    }


def _output(run) -> str:
    return run.completed.stdout + run.completed.stderr


@pytest.mark.parametrize(
    ("restore_only", "original_failure"),
    [
        # Input validation refuses the unknown method at the identity barrier.
        (False, "Preflight failed with 1 critical finding(s)"),
        # The restore-only entry compares the operation with the checkpoint first.
        (True, "Checkpoint operation identity does not match the current execution"),
    ],
    ids=["switchover", "restore-only"],
)
def test_a_refused_dry_run_leaves_an_aliased_checkpoint_unchanged(
    run_distinct_hub_playbook, restore_only, original_failure
):
    """The issue's reproduction: a refused dry run with checkpoint.path == the report path."""
    run = run_distinct_hub_playbook(
        mode="dry_run",
        restore_only=restore_only,
        checkpoint_report_alias="restore-only-report.json" if restore_only else "switchover-report.json",
        checkpoint_record=_checkpoint(restore_only=restore_only),
        # An unknown method: input validation refuses at the identity barrier, before any phase.
        variables={"acm_switchover_operation": {"method": "not-a-method"}},
    )
    output = _output(run)
    label = "restore-only" if restore_only else "switchover"

    assert run.completed.returncode != 0, output
    assert run.checkpoint_before is not None
    assert run.checkpoint_after == run.checkpoint_before, "the report write replaced the checkpoint"
    assert run.checkpoint_mode_before == 0o600
    assert run.checkpoint_mode_after == 0o600, "the report write changed the checkpoint mode"
    assert run.checkpoint["operational_data"]["migration_backups"] == _journal()
    # A clear refusal, and the input-validation failure is still reported and named as the outcome.
    assert f"Refusing to write the report artifact '{run.checkpoint_path}'" in output, output
    assert _REFUSAL in output
    assert original_failure in output
    assert output.index(original_failure) < output.index("Refusing to write the report artifact")
    assert f"The {label} run had already failed before the report write" in output


def test_an_execute_failure_under_an_aliased_checkpoint_reports_both_failures(run_distinct_hub_playbook):
    """Inner-rescue path: the original phase failure is carried into the refusal message."""
    run = run_distinct_hub_playbook(
        checkpoint_report_alias="switchover-report.json",
        checkpoint_record=_checkpoint(restore_only=False),
    )
    output = _output(run)

    assert run.completed.returncode != 0, output
    # The checkpoint is still the checkpoint: the run's own transitions rewrote it, the report did not.
    assert run.checkpoint["schema_version"] == "2.0"
    assert run.checkpoint["operational_data"]["migration_backups"] == _journal()
    assert run.checkpoint["errors"][-1]["phase"] == "activation"
    assert "source" not in run.checkpoint, "the switchover report replaced the checkpoint"
    assert _REFUSAL in output
    assert "The switchover run had already failed: " in output


def test_a_preflight_report_naming_the_checkpoint_is_refused_with_the_preflight_findings(run_distinct_hub_playbook):
    """The preflight report is written before preflight fails; its refusal must carry the findings."""
    run = run_distinct_hub_playbook(
        mode="dry_run",
        checkpoint_report_alias="preflight-report.json",
        checkpoint_record=_checkpoint(restore_only=False),
        variables={"acm_switchover_operation": {"method": "not-a-method"}},
    )
    output = _output(run)

    assert run.completed.returncode != 0, output
    assert run.checkpoint_after == run.checkpoint_before, "the preflight report replaced the checkpoint"
    assert run.checkpoint_mode_after == 0o600
    # The refusal itself is the failed write task's own result; the rescue message stays static
    # (no raw failure result in public preflight fields) and adds the preflight findings.
    assert f"Refusing to write the report artifact '{run.checkpoint_path}'" in output, output
    assert "The preflight report artifact was not written; the write error is reported above." in output
    assert "Preflight also failed with 1 critical finding(s): preflight-input-" in output


# --------------------------------------------- round 2: a checkpoint config the run accepts never fails a write
#
# The writers protect the default checkpoint path when the run's checkpoint has no usable path:
# checkpointing disabled with an empty or null path. Those configs are valid for the run
# (checkpoint_phase ignores the path while disabled), so the report or summary must be written and
# the run must succeed. `checkpoint: null` is refused at the entry (#630).

_REPO_ROOT = Path(__file__).resolve().parents[5]
_UNUSABLE_CHECKPOINTS = [{"enabled": False, "path": ""}, {"enabled": False, "path": None}]
_UNUSABLE_IDS = ["disabled-empty-path", "disabled-null-path"]


def _run_discovery(tmp_path: Path, checkpoint, summary: Path, *, cwd: Path = _REPO_ROOT):
    """Run the shipped discovery.yml; ``cwd`` is the controller directory checkpoint paths resolve against."""
    vars_file = tmp_path / "vars.yml"
    vars_file.write_text(
        yaml.safe_dump(
            {
                "acm_switchover_discovery_restore_state": "none",
                "acm_switchover_discovery_managed_clusters": 0,
                "summary_path": str(summary),
                "acm_switchover_execution": complete_settings(
                    "acm_switchover_execution", {"mode": "execute", "checkpoint": checkpoint}
                ),
            }
        ),
        encoding="utf-8",
    )
    collection = _REPO_ROOT / "ansible_collections/tomazb/acm_switchover"
    return subprocess.run(
        [
            "ansible-playbook",
            str(collection / "playbooks/discovery.yml"),
            "-i",
            str(collection / "examples/inventory.yml"),
            "-e",
            f"@{vars_file}",
        ],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
        env={**_ansible_env(_REPO_ROOT, tmp_path), "PWD": str(cwd)},
        timeout=300,
    )


@pytest.mark.parametrize("checkpoint", _UNUSABLE_CHECKPOINTS, ids=_UNUSABLE_IDS)
def test_discovery_writes_its_summary_without_a_usable_checkpoint_path(tmp_path, checkpoint):
    summary = tmp_path / "out" / "discovery-summary.json"
    completed = _run_discovery(tmp_path, checkpoint, summary)
    output = completed.stdout + completed.stderr

    assert completed.returncode == 0, output
    assert json.loads(summary.read_text(encoding="utf-8"))["playbook"] == "discovery"


def test_a_whitespace_only_checkpoint_path_is_protected_where_checkpoint_phase_uses_it(tmp_path):
    """Neon's #683 round-2 reproduction: checkpoint_phase accepts path '   ' and uses <cwd>/'   '.

    The summary path is a hard link to that checkpoint. The writer must protect the file
    checkpoint_phase would use, not the default checkpoint, so the summary is refused and the
    checkpoint keeps its content and its 0600 mode. The controller runs in tmp_path so the
    whitespace-named checkpoint never lands in the repository.
    """
    checkpoint = tmp_path / "   "
    checkpoint.write_text(json.dumps(_checkpoint(restore_only=False), indent=2), encoding="utf-8")
    checkpoint.chmod(0o600)
    before = checkpoint.read_bytes()
    summary = tmp_path / "out" / "discovery-summary.json"
    summary.parent.mkdir()
    summary.hardlink_to(checkpoint)

    completed = _run_discovery(tmp_path, {"enabled": True, "path": "   "}, summary, cwd=tmp_path)
    output = completed.stdout + completed.stderr

    assert completed.returncode != 0, output
    assert _REFUSAL in output, output
    assert checkpoint.read_bytes() == before, "the discovery summary replaced the checkpoint"
    assert checkpoint.stat().st_mode & 0o777 == 0o600, "the summary write changed the checkpoint mode"


@pytest.fixture
def preflight_hubs():
    """Two loopback hubs serving the passive_success preflight inventory (as test_preflight_discovery_runtime)."""
    fixture = Path(__file__).parent / "fixtures/preflight/passive_success.yml"
    variables = yaml.safe_load(fixture.read_text())
    _seed_fixture_defaults(variables)
    hubs = {
        name: FakeArgoCDHub(cluster_uid=f"fixture-{name}-uid", applications=[]) for name in ("primary", "secondary")
    }
    try:
        for name, hub in hubs.items():
            hub.preflight_inventory = take_preflight_inventory(variables, name)
        yield hubs
    finally:
        for hub in hubs.values():
            hub.close()


def _preflight_overrides(hubs, checkpoint) -> dict:
    return {
        "acm_switchover_execution": {"mode": "execute", "checkpoint": checkpoint},
        "acm_switchover_test_overrides": {"fixture_kubeconfig_servers": {name: hub.url for name, hub in hubs.items()}},
    }


@pytest.mark.parametrize("checkpoint", _UNUSABLE_CHECKPOINTS, ids=_UNUSABLE_IDS)
def test_preflight_writes_its_report_without_a_usable_checkpoint_path(
    run_preflight_fixture, preflight_hubs, checkpoint
):
    completed, report = run_preflight_fixture(
        "passive_success.yml", overrides=_preflight_overrides(preflight_hubs, checkpoint)
    )
    output = completed.stdout + completed.stderr

    assert completed.returncode == 0, output
    assert report["status"] == "pass", output


def test_an_enabled_checkpoint_with_an_empty_path_still_gets_its_preflight_report(
    run_preflight_fixture, preflight_hubs
):
    """The run refuses the empty path itself; the report that says so must still be written."""
    completed, report = run_preflight_fixture(
        "passive_success.yml", overrides=_preflight_overrides(preflight_hubs, {"enabled": True, "path": ""})
    )
    output = completed.stdout + completed.stderr

    assert completed.returncode != 0, output
    assert report, f"preflight-report.json was not written\n{output}"
    finding = next(item for item in report["results"] if item["id"] == "preflight-input-checkpoint-path")
    assert finding["status"] == "fail"
    assert "checkpoint.path is required when checkpoint.enabled=true" in finding["message"]
    assert _REFUSAL not in output
