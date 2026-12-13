"""#683: the collection report writer never writes over the checkpoint or its lock files.

``write_json_artifact`` refuses a destination that resolves to the checkpoint (same realpath,
or the same device and inode) before it reads, opens or chmods the destination, in check
mode too. The Python CLI's ``lib/report_artifacts.py`` (hardened in #530) is the model.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
import yaml

from ansible_collections.tomazb.acm_switchover.plugins.action.acm_report_artifact import (
    resolve_protected_checkpoint_path,
)
from ansible_collections.tomazb.acm_switchover.plugins.module_utils import artifacts
from ansible_collections.tomazb.acm_switchover.plugins.module_utils.artifacts import (
    ArtifactWriteError,
    write_json_artifact,
)
from ansible_collections.tomazb.acm_switchover.plugins.module_utils.checkpoint import (
    CHECKPOINT_DEFAULT_PATH,
)
from ansible_collections.tomazb.acm_switchover.plugins.module_utils.validation import (
    ValidationError,
)
from ansible_collections.tomazb.acm_switchover.plugins.modules.acm_report_artifact import (
    main,
)

COLLECTION_ROOT = Path(__file__).resolve().parents[4]
CHECKPOINT_CONTENT = json.dumps({"schema_version": "2.0", "operational_data": {"migration_backups": {"k": 1}}}) + "\n"
REPORT = {"schema_version": "1.0", "status": "fail"}


@pytest.fixture
def checkpoint(tmp_path) -> Path:
    path = tmp_path / "state" / "checkpoint.json"
    path.parent.mkdir()
    path.write_text(CHECKPOINT_CONTENT, encoding="utf-8")
    path.chmod(0o600)
    return path


def _assert_checkpoint_untouched(path: Path) -> None:
    assert path.read_text(encoding="utf-8") == CHECKPOINT_CONTENT
    assert path.stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize("check_mode", [False, True], ids=["write", "check-mode"])
def test_the_checkpoint_path_itself_is_refused(checkpoint, check_mode):
    with pytest.raises(ArtifactWriteError, match="resolves to the checkpoint file"):
        write_json_artifact(REPORT, str(checkpoint), checkpoint_path=str(checkpoint), check_mode=check_mode)
    _assert_checkpoint_untouched(checkpoint)


def test_a_checkpoint_path_that_does_not_exist_yet_is_still_protected(tmp_path):
    """The checkpoint reader accepts any JSON object, so a report there would later be read as it."""
    checkpoint = tmp_path / "state" / "checkpoint.json"

    with pytest.raises(ArtifactWriteError, match="resolves to the checkpoint file"):
        write_json_artifact(REPORT, str(checkpoint), checkpoint_path=str(checkpoint))
    assert not checkpoint.exists()
    assert not checkpoint.parent.exists()


@pytest.mark.parametrize("check_mode", [False, True], ids=["write", "check-mode"])
def test_a_symlinked_report_directory_aliasing_the_checkpoint_is_refused(tmp_path, check_mode):
    """The report directory is a symlink to the checkpoint's directory and the names match.

    The safe-path policy accepts a symlinked parent inside the allowed roots, so only the
    realpath comparison stops this write.
    """
    state = tmp_path / "state"
    state.mkdir()
    checkpoint = state / "switchover-report.json"
    checkpoint.write_text(CHECKPOINT_CONTENT, encoding="utf-8")
    checkpoint.chmod(0o600)
    report_dir = tmp_path / "artifacts"
    report_dir.symlink_to(state, target_is_directory=True)
    alias = report_dir / "switchover-report.json"

    with pytest.raises(ArtifactWriteError, match="resolves to the checkpoint file"):
        write_json_artifact(REPORT, str(alias), checkpoint_path=str(checkpoint), check_mode=check_mode, mode="0644")
    _assert_checkpoint_untouched(checkpoint)


def test_a_final_symlink_to_the_checkpoint_is_refused(tmp_path, checkpoint):
    """Already refused by the safe-path policy (no final symlink); the checkpoint stays intact."""
    alias = tmp_path / "artifacts" / "switchover-report.json"
    alias.parent.mkdir()
    alias.symlink_to(checkpoint)

    with pytest.raises((ArtifactWriteError, ValidationError)):
        write_json_artifact(REPORT, str(alias), checkpoint_path=str(checkpoint), mode="0644")
    _assert_checkpoint_untouched(checkpoint)
    assert alias.is_symlink()


def test_a_symlinked_checkpoint_is_protected_at_its_target(tmp_path, checkpoint):
    """The checkpoint path itself may be a symlink; the report path names its target."""
    link = tmp_path / "checkpoint-link.json"
    link.symlink_to(checkpoint)

    with pytest.raises(ArtifactWriteError, match="resolves to the checkpoint file"):
        write_json_artifact(REPORT, str(checkpoint), checkpoint_path=str(link))
    _assert_checkpoint_untouched(checkpoint)


@pytest.mark.parametrize("check_mode", [False, True], ids=["write", "check-mode"])
def test_a_hard_link_alias_of_the_checkpoint_is_refused(tmp_path, checkpoint, check_mode):
    alias = tmp_path / "artifacts" / "switchover-report.json"
    alias.parent.mkdir()
    os.link(checkpoint, alias)

    with pytest.raises(ArtifactWriteError, match="resolves to the checkpoint file"):
        write_json_artifact(REPORT, str(alias), checkpoint_path=str(checkpoint), check_mode=check_mode, mode="0644")
    _assert_checkpoint_untouched(checkpoint)


@pytest.mark.parametrize("lock", ["lock", "run-lock"])
def test_the_checkpoint_lock_files_are_refused(tmp_path, checkpoint, lock):
    lock_path = Path(f"{checkpoint}.lock") if lock == "lock" else Path(f"{os.path.realpath(checkpoint)}.run.lock")
    lock_path.write_text("", encoding="utf-8")

    with pytest.raises(ArtifactWriteError, match="resolves to the checkpoint file"):
        write_json_artifact(REPORT, str(lock_path), checkpoint_path=str(checkpoint))
    assert lock_path.read_text(encoding="utf-8") == ""


def test_a_destination_swapped_for_a_hard_link_after_the_check_is_refused_at_open(tmp_path, checkpoint, monkeypatch):
    """The opened inode is compared with the checkpoint before anything is truncated."""
    destination = tmp_path / "artifacts" / "switchover-report.json"
    destination.parent.mkdir()
    os.link(checkpoint, destination)
    monkeypatch.setattr(artifacts, "destination_conflicts_with_checkpoint", lambda *_args: False)

    with pytest.raises(ArtifactWriteError, match="resolves to the checkpoint file"):
        write_json_artifact(REPORT, str(destination), checkpoint_path=str(checkpoint), mode="0600")
    _assert_checkpoint_untouched(checkpoint)


def test_an_unrelated_destination_next_to_the_checkpoint_is_written(tmp_path, checkpoint):
    destination = checkpoint.parent / "switchover-report.json"

    written, changed = write_json_artifact(REPORT, str(destination), checkpoint_path=str(checkpoint))

    assert (written, changed) == (str(destination), True)
    assert json.loads(destination.read_text(encoding="utf-8")) == REPORT
    _assert_checkpoint_untouched(checkpoint)


def test_a_relative_checkpoint_path_is_refused(tmp_path, checkpoint, monkeypatch):
    """A module resolves relative paths against the playbook directory, not the controller cwd."""
    monkeypatch.chdir(checkpoint.parent)
    destination = tmp_path / "report.json"

    with pytest.raises(ArtifactWriteError, match="must be absolute"):
        write_json_artifact(REPORT, str(destination), checkpoint_path="checkpoint.json")
    assert not destination.exists()


def test_the_module_fails_with_the_refusal(checkpoint, monkeypatch):
    captured = {}

    class FakeModule:
        def __init__(self, *args, **kwargs):
            self.params = {
                "path": str(checkpoint),
                "report": REPORT,
                "mode": "0644",
                "checkpoint_path": str(checkpoint),
            }
            self.check_mode = False

        def exit_json(self, **kwargs):
            raise AssertionError(f"unexpected exit_json: {kwargs}")

        def fail_json(self, **kwargs):
            captured["fail"] = kwargs

    monkeypatch.setattr(
        "ansible_collections.tomazb.acm_switchover.plugins.modules.acm_report_artifact.AnsibleModule", FakeModule
    )

    main()

    assert "Refusing to write the report artifact" in captured["fail"]["msg"]
    assert "acm_switchover_execution.checkpoint.path" in captured["fail"]["msg"]
    _assert_checkpoint_untouched(checkpoint)


# ------------------------------------------------------------------ controller-side resolution


@pytest.mark.parametrize(
    ("config", "expected"),
    [
        ({}, CHECKPOINT_DEFAULT_PATH),
        ({"enabled": False, "path": "state/run.json"}, "state/run.json"),
        ({"enabled": True, "path": "state/run.json"}, "state/run.json"),
    ],
    ids=["default-path", "disabled-still-protected", "enabled"],
)
def test_the_checkpoint_path_resolves_like_checkpoint_phase(tmp_path, monkeypatch, config, expected):
    monkeypatch.chdir(tmp_path)
    assert resolve_protected_checkpoint_path(config) == str(tmp_path / expected)


@pytest.mark.parametrize(
    "config",
    [
        {"enabled": False, "path": None},
        {"enabled": False, "path": ""},
        {"enabled": True, "path": ""},
        {"enabled": False},
    ],
    ids=["null-path", "empty-path-disabled", "empty-path-enabled", "missing-key"],
)
def test_an_unusable_checkpoint_path_protects_the_default_checkpoint(tmp_path, monkeypatch, config):
    """Configs the run itself accepts (or refuses on its own) must not fail the report write.

    With checkpointing disabled checkpoint_phase never reads the path; with it enabled the run
    refuses an empty path itself (preflight-input-checkpoint-path). Either way the only
    checkpoint file such a run can find is the default one, so that is the one protected.
    """
    monkeypatch.chdir(tmp_path)
    assert resolve_protected_checkpoint_path(config) == str(tmp_path / CHECKPOINT_DEFAULT_PATH)


@pytest.mark.parametrize("enabled", [True, False], ids=["enabled", "disabled"])
def test_a_whitespace_only_path_is_protected_where_checkpoint_phase_resolves_it(tmp_path, monkeypatch, enabled):
    """checkpoint_phase accepts a whitespace-only path and reads and writes os.path.abspath(path)."""
    monkeypatch.chdir(tmp_path)
    assert resolve_protected_checkpoint_path({"enabled": enabled, "path": "   "}) == str(tmp_path / "   ")


@pytest.mark.parametrize("check_mode", [False, True], ids=["write", "check-mode"])
def test_a_hard_link_to_a_whitespace_named_checkpoint_is_refused(tmp_path, monkeypatch, check_mode):
    """Neon's #683 round-2 reproduction at the writer: the checkpoint lives at <cwd>/'   '."""
    monkeypatch.chdir(tmp_path)
    checkpoint = tmp_path / "   "
    checkpoint.write_text(CHECKPOINT_CONTENT, encoding="utf-8")
    checkpoint.chmod(0o600)
    alias = tmp_path / "artifacts" / "discovery-summary.json"
    alias.parent.mkdir()
    os.link(checkpoint, alias)
    protected = resolve_protected_checkpoint_path({"enabled": True, "path": "   "})

    with pytest.raises(ArtifactWriteError, match="resolves to the checkpoint file"):
        write_json_artifact(REPORT, str(alias), checkpoint_path=protected, check_mode=check_mode, mode="0644")
    _assert_checkpoint_untouched(checkpoint)


@pytest.mark.parametrize(
    "config",
    [None, "path", ["path"], {"path": 7}, {"path": ["a"]}],
    ids=["omitted-or-null", "string", "list", "int-path", "list-path"],
)
def test_a_missing_or_malformed_checkpoint_setting_is_refused(config):
    with pytest.raises(ValueError):
        resolve_protected_checkpoint_path(config)


# ------------------------------------------------------------------ every caller is protected

#: The checkpoint mapping every caller hands the writer: what checkpoint_phase receives.
_CHECKPOINT_ARGUMENT = "{{ (acm_switchover_execution | default({})).checkpoint | default({}, true) }}"
_WRITERS = ("tomazb.acm_switchover.acm_report_artifact", "tomazb.acm_switchover.acm_preflight_report")


def _tasks(node):
    if isinstance(node, list):
        for item in node:
            yield from _tasks(item)
    elif isinstance(node, dict):
        if any(writer in node for writer in _WRITERS):
            yield node
        for key in ("tasks", "pre_tasks", "post_tasks", "handlers", "block", "rescue", "always"):
            if key in node:
                yield from _tasks(node[key])


def test_every_shipped_writer_task_passes_the_checkpoint():
    files = sorted((COLLECTION_ROOT / "playbooks").glob("*.yml")) + sorted(
        (COLLECTION_ROOT / "roles").glob("*/tasks/**/*.yml")
    )
    found: dict[str, list] = {}
    for path in files:
        for task in _tasks(yaml.safe_load(path.read_text(encoding="utf-8"))):
            writer = next(writer for writer in _WRITERS if writer in task)
            found.setdefault(str(path.relative_to(COLLECTION_ROOT)), []).append(task[writer].get("checkpoint"))

    assert found == {
        "playbooks/argocd_manage_test.yml": [_CHECKPOINT_ARGUMENT],
        "playbooks/restore_only.yml": [_CHECKPOINT_ARGUMENT],
        "playbooks/switchover.yml": [_CHECKPOINT_ARGUMENT],
        "roles/decommission/tasks/main.yml": [_CHECKPOINT_ARGUMENT],
        "roles/discovery/tasks/main.yml": [_CHECKPOINT_ARGUMENT],
        "roles/preflight/tasks/write_report.yml": [_CHECKPOINT_ARGUMENT],
        "roles/rbac_bootstrap/tasks/main.yml": [_CHECKPOINT_ARGUMENT],
    }
