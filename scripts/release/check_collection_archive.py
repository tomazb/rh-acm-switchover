#!/usr/bin/env python3
"""Check a built tomazb.acm_switchover archive against the collection files git tracks.

The archive must be a complete gzip tar that holds exactly the tracked collection files outside
``tests/``, without ``galaxy.yml``, plus the ``MANIFEST.json`` and ``FILES.json`` that
``ansible-galaxy`` generates, and no directory member other than the directories that hold those
files. Each of these is a problem:

- a member name that is not in canonical relative form: a leading ``/``, or an empty, ``.`` or
  ``..`` component. ``ansible-galaxy`` writes no leading ``./``, so a name with one is a problem
  too rather than being normalised away;
- two members with the same name;
- any member under ``tests/``;
- a member that is neither a regular file nor a directory, such as a link or a FIFO. It never
  stands in for an expected file;
- a directory that holds no expected file, such as an empty untracked one;
- a file git does not track, and a tracked file that is missing.

The expected list comes from the repository that holds this script, with git's environment
variables removed, so the check can be run on an archive anywhere, including the file about to be
published.

Exit status: 0 when the archive matches, 1 when it does not, 2 when the check cannot run.
"""

from __future__ import annotations

import argparse
import gzip
import os
import subprocess
import sys
import tarfile
import zlib
from collections import Counter
from collections.abc import Iterable
from pathlib import Path, PurePosixPath
from typing import NamedTuple

COLLECTION_PATH = "ansible_collections/tomazb/acm_switchover"
REPO_ROOT = Path(__file__).resolve().parents[2]

_EXCLUDED_DIRECTORY = "tests"
_NOT_SHIPPED = frozenset({"galaxy.yml"})
_GENERATED = frozenset({"MANIFEST.json", "FILES.json"})
# The collection ships about 200 files. A listing below this floor means git read another repository
# or index, not that the collection shrank; lower it only together with a deliberate cut to the collection.
_MINIMUM_SHIPPED = 100
_NON_CANONICAL_PARTS = frozenset({"", ".", ".."})
_SPECIAL_KINDS = {
    tarfile.SYMTYPE: "symbolic link",
    tarfile.LNKTYPE: "hard link",
    tarfile.FIFOTYPE: "fifo",
    tarfile.CHRTYPE: "character device",
    tarfile.BLKTYPE: "block device",
}
_READ_CHUNK = 1 << 16


class ArchiveCheckError(Exception):
    """The check could not run: git or the archive could not be read."""


class Member(NamedTuple):
    name: str
    kind: str  # "file", "directory", or what else the member is, e.g. "symbolic link"


def _first_component(name: str) -> str:
    return name.split("/", 1)[0]


def _is_canonical(name: str) -> bool:
    return not _NON_CANONICAL_PARTS.intersection(name.split("/"))


def _kind(member: tarfile.TarInfo) -> str:
    if member.isreg():
        return "file"
    if member.isdir():
        return "directory"
    return _SPECIAL_KINDS.get(member.type, f"member type {member.type!r}")


def _git_environment() -> dict[str, str]:
    """The caller's environment without GIT_* variables, which can point git at another repository or index."""
    return {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}


def expected_files(repo_root: Path) -> set[str]:
    """Return the archive's expected file names, relative to the collection root."""
    try:
        listing = subprocess.run(
            ["git", "ls-files", "-z", "--", COLLECTION_PATH],
            cwd=repo_root,
            env=_git_environment(),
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
    shipped = {name for name in tracked if _first_component(name) != _EXCLUDED_DIRECTORY} - _NOT_SHIPPED
    if len(shipped) < _MINIMUM_SHIPPED:
        raise ArchiveCheckError(
            f"git lists {len(shipped)} files to ship under {COLLECTION_PATH} in {repo_root}, "
            f"fewer than {_MINIMUM_SHIPPED}; that is not a full checkout of the collection"
        )
    return shipped | _GENERATED


def archive_entries(archive: Path) -> list[Member]:
    """Return each member's name and kind without extracting anything; fail unless the archive is a whole gzip tar."""
    try:
        with gzip.open(archive, "rb") as stream:
            with tarfile.open(fileobj=stream, mode="r:") as tar:
                members = [Member(member.name, _kind(member)) for member in tar.getmembers()]
            # The member list ends before the gzip trailer; reading on to the end checks its checksum and length.
            while stream.read(_READ_CHUNK):
                pass
    except (OSError, EOFError, tarfile.TarError, zlib.error) as exc:
        raise ArchiveCheckError(f"cannot read {archive} as a gzip tar: {exc}") from exc
    return members


def find_problems(members: Iterable[Member], expected: set[str]) -> list[str]:
    """Return one line per problem, grouped by kind of problem in the order the module docstring lists them."""
    members = list(members)
    names = Counter(member.name for member in members)
    expected_directories = {str(parent) for name in expected for parent in PurePosixPath(name).parents} - {"."}

    invalid: set[str] = set()
    tests_entries: set[str] = set()
    special: set[tuple[str, str]] = set()
    directories: set[str] = set()
    files: set[str] = set()
    for name, kind in members:
        if not _is_canonical(name):
            invalid.add(name)
        elif _first_component(name) == _EXCLUDED_DIRECTORY:
            tests_entries.add(name)
        elif kind == "file":
            files.add(name)
        elif kind == "directory":
            if name not in expected_directories:
                directories.add(name)
        else:
            special.add((name, kind))

    return (
        [f"invalid name: {name}" for name in sorted(invalid)]
        + [f"duplicate: {name}" for name in sorted(name for name, count in names.items() if count > 1)]
        + [f"tests entry: {name}" for name in sorted(tests_entries)]
        + [f"not a regular file: {name} ({kind})" for name, kind in sorted(special)]
        + [f"unexpected directory: {name}" for name in sorted(directories)]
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
