"""Stage the release sanity check's collection and installed dependency for ansible-test."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

SANITY_GATE_ID = "collection-ansible-test-sanity"
_INSTALL_DEPENDENCY = "ansible-galaxy collection install -r ansible_collections/tomazb/acm_switchover/requirements.yml"


class SanityStagingError(Exception):
    """Report a preparation failure in the sanity gate's captured diagnostics."""


def _copy_file(root: Path, dest: Path, relative: Path, *, skip_deleted: bool = False) -> None:
    if relative.is_absolute() or ".." in relative.parts:
        raise SanityStagingError("Invalid collection manifest path")
    src = root / relative
    if src.parent.resolve() != src.parent or not src.resolve().is_relative_to(root):
        raise SanityStagingError(
            "Cannot stage a collection symlink outside its source tree or through a linked directory"
        )
    if src.is_symlink() and src.readlink().is_absolute():
        raise SanityStagingError("Cannot stage an absolute collection symlink")
    if skip_deleted and not src.is_symlink() and (not src.exists() or src.is_dir()):
        return  # Git still lists tracked files deleted or replaced by a directory in the working tree.
    if not src.is_file():
        raise SanityStagingError("Expected a regular collection file")
    target = dest / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, target, follow_symlinks=False)


def _stage_collections(source: Path, stage: Path, env: Mapping[str, str] | None) -> Path:
    repo = source.parents[2].resolve()
    source = repo / source.relative_to(source.parents[2])
    if source.resolve() != source:
        raise SanityStagingError("Cannot stage the collection through a symlink")
    dest = stage / source.relative_to(repo)
    # Use the same tracked/nonignored working-tree inventory as ansible-test's Git provider.
    # Previous sanity output is disposable and must never become input to the next run.
    listing = subprocess.run(
        [
            "git",
            "-c",
            "core.fsmonitor=false",
            "-c",
            "core.untrackedCache=false",
            "ls-files",
            "-z",
            "--cached",
            "--others",
            "--exclude-standard",
            "--",
            ".",
            ":(exclude)tests/output",
        ],
        cwd=source,
        env=env,
        capture_output=True,
        check=True,
        timeout=30,
    )
    for name in listing.stdout.split(b"\0"):
        if name:
            _copy_file(source, dest, Path(os.fsdecode(name)), skip_deleted=True)

    # ansible-test transfers sibling collections to the container. Galaxy's installed file
    # list excludes local additions such as bytecode, credentials or other scratch files.
    dependency = Path("ansible_collections/kubernetes/core")
    for base in (repo, Path.home() / ".ansible/collections"):
        root = (base / dependency).resolve()
        if root.is_dir():
            break
    else:
        raise SanityStagingError(f"Missing kubernetes.core. Run {_INSTALL_DEPENDENCY}")
    dep_dest = stage / dependency
    _copy_file(root, dep_dest, Path("FILES.json"))
    _copy_file(root, dep_dest, Path("MANIFEST.json"))
    entries = json.loads((dep_dest / "FILES.json").read_text(encoding="utf-8"))["files"]
    for entry in entries:
        if entry["ftype"] == "file":
            _copy_file(root, dep_dest, Path(entry["name"]))
    return dest


@contextmanager
def staged_sanity_collection(source: Path, env: Mapping[str, str] | None) -> Iterator[Path]:
    with TemporaryDirectory(prefix="acm-release-sanity-") as stage:
        try:
            dest = _stage_collections(source, Path(stage), env)
        except (OSError, RuntimeError, subprocess.SubprocessError, KeyError, TypeError, ValueError) as exc:
            raise SanityStagingError(
                f"Could not stage collection source or installed kubernetes.core ({type(exc).__name__})"
            ) from exc
        yield dest
