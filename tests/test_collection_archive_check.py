"""Tests for the collection archive content checker.

The checker compares the member names of a built collection archive with git's tracked file
list. These tests write their archives with tarfile, so they need neither Ansible nor a
collection build and run in the root lane.
"""

import io
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

from scripts.release import check_collection_archive as checker

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = REPO_ROOT / "scripts" / "release" / "check_collection_archive.py"
RBAC_SCRIPT = "roles/rbac_bootstrap/files/scripts/generate-sa-kubeconfig.sh"


@pytest.fixture(scope="module")
def expected():
    return checker.expected_files(REPO_ROOT)


def _write_archive(path, files, directories=(), symlinks=()):
    with tarfile.open(path, "w:gz") as archive:
        for name in directories:
            member = tarfile.TarInfo(name)
            member.type = tarfile.DIRTYPE
            archive.addfile(member)
        for name in sorted(files):
            archive.addfile(tarfile.TarInfo(name), io.BytesIO(b""))
        for name in symlinks:
            member = tarfile.TarInfo(name)
            member.type = tarfile.SYMTYPE
            member.linkname = "README.md"
            archive.addfile(member)
    return path


def _problems(tmp_path, expected, files, **members):
    archive = _write_archive(tmp_path / "collection.tar.gz", files, **members)
    return checker.find_problems(checker.archive_entries(archive), expected)


def test_archive_with_exactly_the_tracked_files_passes(tmp_path, expected):
    assert _problems(tmp_path, expected, expected) == []


def test_file_under_tests_is_reported_as_a_tests_entry(tmp_path, expected):
    problems = _problems(tmp_path, expected, expected | {"tests/unit/test_x.py"})

    assert problems == ["tests entry: tests/unit/test_x.py"]


def test_empty_tests_directory_is_reported(tmp_path, expected):
    """A file comparison cannot see an empty directory, so the directory entry itself counts."""
    assert _problems(tmp_path, expected, expected, directories=["tests"]) == ["tests entry: tests"]


def test_untracked_file_is_reported_as_unexpected(tmp_path, expected):
    assert _problems(tmp_path, expected, expected | {".venv/x"}) == ["unexpected: .venv/x"]


def test_missing_rbac_bootstrap_file_is_reported(tmp_path, expected):
    assert _problems(tmp_path, expected, expected - {RBAC_SCRIPT}) == [f"missing: {RBAC_SCRIPT}"]


def test_galaxy_yml_in_the_archive_is_unexpected(tmp_path, expected):
    """ansible-galaxy replaces galaxy.yml with MANIFEST.json; an archive that carries it was not built."""
    assert _problems(tmp_path, expected, expected | {"galaxy.yml"}) == ["unexpected: galaxy.yml"]


def test_nested_tests_directory_is_judged_by_the_tracked_list_only():
    """Only the top-level tests directory is excluded; a role's own tests directory may ship."""
    assert checker.find_problems([("roles/x/tests/a.yml", False)], {"roles/x/tests/a.yml"}) == []


def test_symlink_member_counts_as_a_file(tmp_path, expected):
    assert _problems(tmp_path, expected, expected, symlinks=["plugins/link"]) == ["unexpected: plugins/link"]


def test_dot_slash_member_names_do_not_match(tmp_path, expected):
    """An archive that spells its members differently must fail, not pass by normalisation."""
    problems = _problems(tmp_path, expected, {f"./{name}" for name in expected})

    assert "unexpected: ./README.md" in problems
    assert "missing: README.md" in problems


def test_expected_files_hold_runtime_assets_and_nothing_under_tests(expected):
    for required in ("meta/runtime.yml", "README.md", "MANIFEST.json", "FILES.json", RBAC_SCRIPT):
        assert required in expected

    assert "galaxy.yml" not in expected
    assert not [name for name in expected if name.split("/", 1)[0] == "tests"]


def test_expected_files_fail_outside_a_git_repository(tmp_path):
    with pytest.raises(checker.ArchiveCheckError):
        checker.expected_files(tmp_path)


def test_expected_files_fail_when_nothing_is_tracked(tmp_path):
    subprocess.run(["git", "init", "--quiet", str(tmp_path)], check=True)

    with pytest.raises(checker.ArchiveCheckError):
        checker.expected_files(tmp_path)


def test_main_passes_for_an_archive_of_the_tracked_files(tmp_path, expected, capsys):
    archive = _write_archive(tmp_path / "collection.tar.gz", expected)

    assert checker.main([str(archive)]) == 0
    assert capsys.readouterr().out.strip() == f"collection archive ok: {len(expected)} files"


def test_main_names_every_problem_and_exits_1(tmp_path, expected, capsys):
    files = (expected - {RBAC_SCRIPT}) | {"tests/unit/test_x.py", ".venv/x"}
    archive = _write_archive(tmp_path / "collection.tar.gz", files)

    assert checker.main([str(archive)]) == 1
    assert capsys.readouterr().out.splitlines() == [
        "tests entry: tests/unit/test_x.py",
        "unexpected: .venv/x",
        f"missing: {RBAC_SCRIPT}",
        "collection archive check failed: 3 problems",
    ]


def test_main_fails_for_a_missing_archive(tmp_path, capsys):
    assert checker.main([str(tmp_path / "absent.tar.gz")]) == 2
    assert capsys.readouterr().err.startswith("error: ")


def test_main_fails_for_a_file_that_is_not_an_archive(tmp_path, capsys):
    not_an_archive = tmp_path / "collection.tar.gz"
    not_an_archive.write_text("not a tar archive\n")

    assert checker.main([str(not_an_archive)]) == 2
    assert capsys.readouterr().err.startswith("error: ")


@pytest.mark.parametrize("arguments", [[], ["first.tar.gz", "second.tar.gz"]])
def test_main_requires_exactly_one_archive(arguments):
    """An unmatched glob passes nothing useful and a glob over stale builds passes several paths."""
    with pytest.raises(SystemExit) as raised:
        checker.main(arguments)

    assert raised.value.code == 2


def test_script_runs_from_another_directory(tmp_path, expected):
    """At publish time the checker is run on a file elsewhere; it must still compare with this repository."""
    archive = _write_archive(tmp_path / "collection.tar.gz", expected)

    result = subprocess.run(
        [sys.executable, str(SCRIPT), str(archive)], cwd=tmp_path, capture_output=True, text=True, check=False
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == f"collection archive ok: {len(expected)} files"
