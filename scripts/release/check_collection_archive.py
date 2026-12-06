#!/usr/bin/env python3
"""Check a built tomazb.acm_switchover archive against the collection files git tracks.

The archive must hold exactly the tracked collection files outside ``tests/``, without
``galaxy.yml``, plus the ``MANIFEST.json`` and ``FILES.json`` that ``ansible-galaxy`` generates.
Any member under ``tests/``, any file git does not track and any tracked file that is missing
fails the check. The expected list comes from the repository that holds this script, so the
check can be run on an archive anywhere, including the file about to be published.

Exit status: 0 when the archive matches, 1 when it does not, 2 when the check cannot run.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
import tarfile
import zlib
from collections.abc import Iterable
from pathlib import Path

COLLECTION_PATH = "ansible_collections/tomazb/acm_switchover"
REPO_ROOT = Path(__file__).resolve().parents[2]

_EXCLUDED_DIRECTORY = "tests"
_NOT_SHIPPED = frozenset({"galaxy.yml"})
_GENERATED = frozenset({"MANIFEST.json", "FILES.json"})


class ArchiveCheckError(Exception):
    """The check could not run: git or the archive could not be read."""


def _first_component(name: str) -> str:
    return name.split("/", 1)[0]


def expected_files(repo_root: Path) -> set[str]:
    """Return the archive's expected file names, relative to the collection root."""
    try:
        listing = subprocess.run(
            ["git", "ls-files", "-z", "--", COLLECTION_PATH],
            cwd=repo_root,
            capture_output=True,
            check=False,
        )
    except OSError as exc:
        raise ArchiveCheckError(f"cannot run git: {exc}") from exc
    if listing.returncode != 0:
        detail = listing.stderr.decode(errors="replace").strip().splitlines()
        raise ArchiveCheckError(f"git ls-files failed in {repo_root}: {detail[0] if detail else listing.returncode}")

    prefix = COLLECTION_PATH + "/"
    tracked = {name[len(prefix) :] for name in listing.stdout.decode().split("\0") if name.startswith(prefix)}
    if not tracked:
        raise ArchiveCheckError(f"git tracks no files under {COLLECTION_PATH} in {repo_root}")

    shipped = {name for name in tracked if _first_component(name) != _EXCLUDED_DIRECTORY} - _NOT_SHIPPED
    return shipped | _GENERATED


def archive_entries(archive: Path) -> list[tuple[str, bool]]:
    """Return each member's name and whether it is a directory, without extracting anything."""
    try:
        with tarfile.open(archive, "r:*") as tar:
            return [(member.name, member.isdir()) for member in tar.getmembers()]
    except (OSError, EOFError, tarfile.TarError, zlib.error) as exc:
        raise ArchiveCheckError(f"cannot read {archive}: {exc}") from exc


def find_problems(entries: Iterable[tuple[str, bool]], expected: set[str]) -> list[str]:
    """Return one line per problem: tests entries, then unexpected files, then missing files."""
    entries = list(entries)
    tests_entries = sorted({name for name, _ in entries if _first_component(name) == _EXCLUDED_DIRECTORY})
    files = {name for name, is_dir in entries if not is_dir and _first_component(name) != _EXCLUDED_DIRECTORY}

    return (
        [f"tests entry: {name}" for name in tests_entries]
        + [f"unexpected: {name}" for name in sorted(files - expected)]
        + [f"missing: {name}" for name in sorted(expected - files)]
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("archive", type=Path, help="the built tomazb-acm_switchover-<version>.tar.gz")
    args = parser.parse_args(argv)

    try:
        expected = expected_files(REPO_ROOT)
        entries = archive_entries(args.archive)
    except ArchiveCheckError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    problems = find_problems(entries, expected)
    if problems:
        for line in problems:
            print(line)
        print(f"collection archive check failed: {len(problems)} problem{'' if len(problems) == 1 else 's'}")
        return 1

    print(f"collection archive ok: {len(expected)} files")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
