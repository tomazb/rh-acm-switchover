# SPDX-License-Identifier: MIT
"""Artifact report helpers for the ACM switchover collection."""

from __future__ import annotations

import json
import os
from pathlib import Path

from ansible_collections.tomazb.acm_switchover.plugins.module_utils.validation import (
    validate_report_artifact_path,
)


def build_report_ref(path: str, phase: str, kind: str = "json-report") -> dict:
    """Return a report-ref dict pointing to an artifact file on disk."""
    return {"phase": phase, "path": path, "kind": kind}


class ArtifactWriteError(Exception):
    """Raised when a validated artifact path cannot be written."""


CHECKPOINT_CONFLICT_MESSAGE = (
    "Refusing to write the report artifact '{destination}': it resolves to the checkpoint file "
    "'{checkpoint}' or one of its lock files, and writing it would overwrite the checkpoint. "
    "Choose a different report or summary path, or a different acm_switchover_execution.checkpoint.path."
)


def checkpoint_protected_paths(checkpoint_path: str) -> tuple[str, ...]:
    """Return the checkpoint and the lock-file names derived from it (#683).

    The lock names mirror the Python CLI's state file locks (``<state>.lock`` and
    ``<realpath(state)>.run.lock``). The collection itself creates neither.
    """
    return (checkpoint_path, checkpoint_path + ".lock", os.path.realpath(checkpoint_path) + ".run.lock")


def destination_conflicts_with_checkpoint(destination: str, checkpoint_path: str) -> bool:
    """Return True when destination resolves to the checkpoint or one of its lock files.

    "Resolves to" means the same realpath (a symlink alias), or the same device and inode
    when both files exist (a hard-link alias).
    """
    destination_real = os.path.realpath(destination)
    for protected in checkpoint_protected_paths(checkpoint_path):
        if destination_real == os.path.realpath(protected):
            return True
        try:
            if os.path.samefile(destination, protected):
                return True
        except OSError:
            continue
    return False


def _opened_file_is_protected(fd: int, checkpoint_path: str) -> bool:
    opened = os.fstat(fd)
    for protected in checkpoint_protected_paths(checkpoint_path):
        try:
            if os.path.samestat(opened, os.stat(protected)):
                return True
        except OSError:
            continue
    return False


def _parse_file_mode(mode: str | int) -> int:
    try:
        file_mode = mode if isinstance(mode, int) else int(str(mode), 8)
    except ValueError as exc:
        raise ArtifactWriteError(f"Invalid report artifact mode '{mode}'") from exc

    if file_mode < 0 or file_mode > 0o777:
        raise ArtifactWriteError(f"Invalid report artifact mode '{mode}'")

    if file_mode & 0o600 != 0o600:
        raise ArtifactWriteError(
            f"Invalid report artifact mode '{mode}': owner read and write permissions are required"
        )

    return file_mode


def write_json_artifact(
    report: dict,
    destination: str,
    *,
    checkpoint_path: str,
    check_mode: bool = False,
    mode: str | int = "0644",
) -> tuple[str, bool]:
    """Validate and optionally write a JSON artifact on the controller.

    ``checkpoint_path`` is the absolute checkpoint path the run uses. A destination that
    resolves to it, or to one of its lock files, is refused before the destination is read,
    opened or chmodded, in check mode too (#683).
    """
    file_mode = _parse_file_mode(mode)
    validate_report_artifact_path(destination)
    if not isinstance(checkpoint_path, str) or not os.path.isabs(checkpoint_path):
        raise ArtifactWriteError(
            f"Cannot write report artifact '{destination}': the checkpoint path to protect must be absolute, "
            f"got '{checkpoint_path}'."
        )
    if destination_conflicts_with_checkpoint(destination, checkpoint_path):
        raise ArtifactWriteError(
            CHECKPOINT_CONFLICT_MESSAGE.format(destination=destination, checkpoint=checkpoint_path)
        )

    path = Path(destination)
    content = json.dumps(report, indent=2, sort_keys=True) + "\n"

    try:
        current_content = path.read_text() if path.exists() else None
        current_mode = path.stat().st_mode & 0o777 if path.exists() else None
        changed = current_content != content or current_mode != file_mode

        if check_mode or not changed:
            return str(path), changed

        path.parent.mkdir(parents=True, exist_ok=True)
        validate_report_artifact_path(destination)
        if path.exists() and current_mode != file_mode:
            path.chmod(file_mode)

        # No O_TRUNC: the opened inode is compared with the checkpoint before anything is
        # truncated, so a destination swapped in after the check above still cannot wipe it.
        flags = os.O_WRONLY | os.O_CREAT
        if hasattr(os, "O_NOFOLLOW"):
            flags |= os.O_NOFOLLOW
        fd = os.open(str(path), flags, file_mode)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            if _opened_file_is_protected(handle.fileno(), checkpoint_path):
                raise ArtifactWriteError(
                    CHECKPOINT_CONFLICT_MESSAGE.format(destination=destination, checkpoint=checkpoint_path)
                )
            handle.truncate(0)
            handle.write(content)
        path.chmod(file_mode)
    except OSError as exc:
        raise ArtifactWriteError(f"Cannot write report artifact to '{path}': {exc}") from exc

    return str(path), True
