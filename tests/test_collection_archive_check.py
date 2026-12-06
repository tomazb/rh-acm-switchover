"""Tests for the collection archive content checker.

The checker compares the member names of a built collection archive with git's tracked file
list. These tests write their archives with tarfile, so they need neither Ansible nor a
collection build and run in the root lane.
"""

import io
import subprocess
import sys
import tarfile
from pathlib import Path, PurePosixPath

import pytest

from scripts.release import check_collection_archive as checker

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = REPO_ROOT / "scripts" / "release" / "check_collection_archive.py"
RBAC_SCRIPT = "roles/rbac_bootstrap/files/scripts/generate-sa-kubeconfig.sh"


@pytest.fixture(scope="module")
def expected():
    return checker.expected_files(REPO_ROOT)


def _member(name, kind, linkname="meta/runtime.yml"):
    member = tarfile.TarInfo(name)
    member.type = kind
    member.linkname = linkname
    return member


def _write_archive(path, files, directories=(), members=(), mode="w:gz"):
    with tarfile.open(path, mode) as archive:
        for name in directories:
            archive.addfile(_member(name, tarfile.DIRTYPE))
        for name in sorted(files):
            archive.addfile(tarfile.TarInfo(name), io.BytesIO(b""))
        for member in members:
            archive.addfile(member, io.BytesIO(b"") if member.isreg() else None)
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


def test_nested_tests_directory_is_judged_by_the_tracked_list_only(tmp_path, expected):
    """Only the top-level tests directory is excluded; a role's own tests directory may ship."""
    nested = "roles/x/tests/a.yml"

    assert _problems(tmp_path, expected | {nested}, expected | {nested}) == []


def test_dot_slash_member_names_do_not_match(tmp_path, expected):
    """ansible-galaxy writes no leading ./, so a name spelled with one is a problem, not normalised away."""
    problems = _problems(tmp_path, expected, {f"./{name}" for name in expected})

    assert "invalid name: ./README.md" in problems
    assert "missing: README.md" in problems


@pytest.mark.parametrize("name", ["/tests", "./tests", "roles/../tests", "plugins/./modules", "roles//activation"])
def test_member_name_that_is_not_canonical_is_reported(tmp_path, expected, name):
    """A name must be relative, without an empty, . or .. component, whatever the member's type."""
    assert _problems(tmp_path, expected, expected, directories=[name]) == [f"invalid name: {name}"]


def test_untracked_empty_directory_is_reported(tmp_path, expected):
    """ansible-galaxy packs an empty untracked directory; no shipped file needs it."""
    problems = _problems(tmp_path, expected, expected, directories=["roles/scratch"])

    assert problems == ["unexpected directory: roles/scratch"]


def test_directories_that_hold_expected_files_are_accepted(tmp_path, expected):
    """ansible-galaxy writes a member for every directory it packs."""
    parents = {str(parent) for name in expected for parent in PurePosixPath(name).parents} - {"."}

    assert "roles/rbac_bootstrap/files/scripts" in parents
    assert _problems(tmp_path, expected, expected, directories=sorted(parents)) == []


@pytest.mark.parametrize(
    ("kind", "label"),
    [(tarfile.SYMTYPE, "symbolic link"), (tarfile.LNKTYPE, "hard link"), (tarfile.FIFOTYPE, "fifo")],
    ids=["symbolic-link", "hard-link", "fifo"],
)
def test_special_member_at_an_expected_path_does_not_count_as_the_file(tmp_path, expected, kind, label):
    problems = _problems(tmp_path, expected, expected - {"README.md"}, members=[_member("README.md", kind)])

    assert problems == [f"not a regular file: README.md ({label})", "missing: README.md"]


def test_symbolic_link_at_an_unexpected_path_is_reported(tmp_path, expected):
    problems = _problems(tmp_path, expected, expected, members=[_member("plugins/link", tarfile.SYMTYPE)])

    assert problems == ["not a regular file: plugins/link (symbolic link)"]


def test_duplicate_member_is_reported(tmp_path, expected):
    """Two members with one name extract as one file, so the archive does not hold what it lists."""
    problems = _problems(tmp_path, expected, expected, members=[_member("README.md", tarfile.REGTYPE)])

    assert problems == ["duplicate: README.md"]


def test_expected_files_hold_runtime_assets_and_nothing_under_tests(expected):
    for required in ("meta/runtime.yml", "README.md", "MANIFEST.json", "FILES.json", RBAC_SCRIPT):
        assert required in expected

    assert "galaxy.yml" not in expected
    assert not [name for name in expected if name.split("/", 1)[0] == "tests"]


@pytest.fixture
def galaxy_only_repository(tmp_path):
    """A repository whose collection directory tracks galaxy.yml, README.md and one test, and nothing else."""
    collection = tmp_path / checker.COLLECTION_PATH
    (collection / "tests").mkdir(parents=True)
    for name in ("galaxy.yml", "README.md", "tests/test_x.py"):
        (collection / name).write_text("x\n")
    subprocess.run(["git", "init", "--quiet", str(tmp_path)], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "add", "."], check=True)
    return tmp_path


@pytest.mark.parametrize(
    "redirect",
    [{"GIT_INDEX_FILE": ".git/index"}, {"GIT_DIR": ".git", "GIT_WORK_TREE": "."}],
    ids=["GIT_INDEX_FILE", "GIT_DIR"],
)
def test_git_environment_cannot_redirect_the_listing(galaxy_only_repository, expected, monkeypatch, redirect):
    """The expected list comes from the checkout that holds the script, whatever git variables the caller set."""
    for variable, relative in redirect.items():
        monkeypatch.setenv(variable, str(galaxy_only_repository / relative))

    assert checker.expected_files(REPO_ROOT) == expected


def test_expected_files_fail_when_too_few_files_would_ship(galaxy_only_repository):
    with pytest.raises(checker.ArchiveCheckError):
        checker.expected_files(galaxy_only_repository)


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


def test_main_fails_for_an_uncompressed_tar(tmp_path, expected, capsys):
    """ansible-galaxy writes a gzip archive; a plain tar is not the file it built."""
    archive = _write_archive(tmp_path / "collection.tar.gz", expected, mode="w:")

    assert checker.main([str(archive)]) == 2
    assert capsys.readouterr().err.startswith("error: ")


@pytest.mark.parametrize("damage", ["trailer removed", "wrong checksum"])
def test_main_fails_for_a_gzip_stream_with_a_damaged_end(tmp_path, expected, capsys, damage):
    """The member list ends before the gzip trailer, so the trailer must be read and checked as well."""
    archive = _write_archive(tmp_path / "collection.tar.gz", expected)
    data = archive.read_bytes()
    inverted_checksum = bytes(byte ^ 0xFF for byte in data[-8:-4])
    archive.write_bytes(data[:-8] if damage == "trailer removed" else data[:-8] + inverted_checksum + data[-4:])

    assert checker.main([str(archive)]) == 2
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
