"""Regression checks for bash completion coverage and install verification."""

import argparse
import os
import pty
import re
import select
import subprocess
import time
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
COMPLETIONS_DIR = REPO_ROOT / "completions"


def _completion_text(name: str) -> str:
    return (COMPLETIONS_DIR / name).read_text(encoding="utf-8")


def _is_repo_owned_completion_name(name: str) -> bool:
    junk_suffixes = ("~", ".swp", ".swo", ".tmp", ".bak", ".orig")
    return not name.startswith(".") and not name.endswith(junk_suffixes)


def test_acm_switchover_completion_tracks_current_cli_surface():
    """Main CLI completion should include newer post-December flags."""
    content = _completion_text("acm_switchover.py")

    required_tokens = (
        "--setup",
        "--restore-only",
        "--activation-method",
        "--min-managed-clusters",
        "--admin-kubeconfig",
        "--role",
        "--token-duration",
        "--output-dir",
        "--skip-kubeconfig-generation",
        "--include-decommission",
        "--disable-observability-on-secondary",
        "--skip-gitops-check",
        "--argocd-manage",
        "--argocd-resume-only",
        "--argocd-resume-on-failure",
        "--force",
    )

    for token in required_tokens:
        assert token in content, f"Missing {token} from acm_switchover.py completion"

    assert "patch restore" in content
    assert "operator validator both" in content


def test_acm_switchover_boolean_flags_do_not_offer_argument_values():
    """Boolean flags should appear in option lists without value completion branches."""
    content = _completion_text("acm_switchover.py")

    assert "--manage-auto-import-strategy" in content
    assert "--manage-auto-import-strategy)" not in content
    assert "--manage-auto-import-strategy=*" not in content


def test_check_rbac_completion_tracks_role_and_managed_cluster_flags():
    """RBAC completion should cover newer mode and role flags."""
    content = _completion_text("check_rbac.py")

    for token in ("--role", "--managed-cluster"):
        assert token in content, f"Missing {token} from check_rbac.py completion"

    assert "operator validator" in content


def test_generate_sa_kubeconfig_completion_tracks_current_options():
    """Service-account kubeconfig completion should expose all supported options."""
    content = _completion_text("generate-sa-kubeconfig.sh")

    for token in ("--kubeconfig", "--user", "--token-duration"):
        assert token in content, f"Missing {token} from generate-sa-kubeconfig.sh completion"


def test_pre_and_postflight_completions_include_gitops_skip_flag():
    """Shell check completions should expose the current GitOps skip flag."""
    for name in ("preflight-check.sh", "postflight-check.sh"):
        content = _completion_text(name)
        assert "--skip-gitops-check" in content, f"Missing --skip-gitops-check from {name} completion"


def test_generate_merged_kubeconfig_completion_exists_and_lists_supported_flags():
    """Merged kubeconfig generator should ship a matching completion file."""
    path = COMPLETIONS_DIR / "generate-merged-kubeconfig.sh"
    assert path.exists(), "Missing completion for generate-merged-kubeconfig.sh"

    content = path.read_text(encoding="utf-8")
    for token in ("--admin-kubeconfig", "--token-duration", "--output", "--namespace", "--managed-cluster"):
        assert token in content, f"Missing {token} from generate-merged-kubeconfig.sh completion"


@pytest.mark.parametrize(
    ("name", "expected"),
    (
        ("acm_switchover.py", True),
        (".DS_Store", False),
        ("check_rbac.py~", False),
        ("generate-merged-kubeconfig.sh.swp", False),
        ("notes.txt", True),
    ),
)
def test_completion_file_filter_ignores_local_junk_names(name: str, expected: bool):
    """Completion parity checks should ignore common local junk files."""
    assert _is_repo_owned_completion_name(name) is expected


def test_install_completion_verification_tracks_all_completion_files():
    """Install verification should fail if any shipped completion file is missing."""
    script_text = (REPO_ROOT / "scripts" / "install-completions.sh").read_text(encoding="utf-8")
    match = re.search(r"EXPECTED_COMPLETION_FILES=\((.*?)\)", script_text, re.DOTALL)
    assert match, "install-completions.sh must declare EXPECTED_COMPLETION_FILES"

    expected = {entry.strip('"').strip("'") for entry in match.group(1).split() if entry.strip()}
    actual = {
        path.name for path in COMPLETIONS_DIR.iterdir() if path.is_file() and _is_repo_owned_completion_name(path.name)
    }

    assert expected == actual


class _CapturedParser(Exception):
    def __init__(self, parser: argparse.ArgumentParser) -> None:
        self.parser = parser


def _extract_acm_switchover_parser(monkeypatch: pytest.MonkeyPatch) -> argparse.ArgumentParser:
    import acm_switchover

    def fake_parse_args(self: argparse.ArgumentParser, args=None, namespace=None):
        raise _CapturedParser(self)

    monkeypatch.setattr(argparse.ArgumentParser, "parse_args", fake_parse_args)
    try:
        acm_switchover.parse_args()
    except _CapturedParser as captured:
        return captured.parser
    raise AssertionError("acm_switchover.parse_args() did not call ArgumentParser.parse_args()")


def test_acm_switchover_completion_opts_match_live_argument_parser(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every public long CLI flag and choice set in acm_switchover.parse_args() must stay synced in completions."""
    parser = _extract_acm_switchover_parser(monkeypatch)
    content = _completion_text("acm_switchover.py")

    opts_match = re.search(r'local opts="([^"]+)"', content)
    assert opts_match, "Expected local opts definition in completions/acm_switchover.py"
    completion_long_opts = {tok for tok in opts_match.group(1).split() if tok.startswith("--")}

    parser_long_opts = {
        opt
        for action in parser._actions
        for opt in action.option_strings
        if opt.startswith("--") and action.help != argparse.SUPPRESS
    }

    assert parser_long_opts == completion_long_opts

    for action in parser._actions:
        long_opts = [opt for opt in action.option_strings if opt.startswith("--")]
        if not long_opts or not action.choices:
            continue
        expected_choices = " ".join(str(choice) for choice in action.choices)
        assert expected_choices in content, f"Missing choices {expected_choices!r} for {long_opts}"

    for bool_flag in (
        "--skip-managed-cluster-expectations",
        "--repair-migration-cleanup",
        "--acknowledge-observability-not-migrated",
    ):
        assert f"{bool_flag})" not in content
        assert f"{bool_flag}=*" not in content


def test_acm_switchover_completion_script_runtime_outputs(tmp_path: Path) -> None:
    """Running _acm_switchover_complete handles all 13 flags, = splits, and spaced paths."""
    completion_file = COMPLETIONS_DIR / "acm_switchover.py"
    cache_home = tmp_path / "xdg-cache"
    workdir = tmp_path / "work"
    workdir.mkdir()
    (workdir / "quarter end").mkdir()
    (workdir / "quarter notes.txt").write_text("notes", encoding="utf-8")

    script = f"""
set -euo pipefail
export XDG_CACHE_HOME={str(cache_home)!r}
cd {str(workdir)!r}
source {str(completion_file)!r}

_print_replies() {{
    local label="$1"
    printf '%s_COUNT:%d\\n' "$label" "${{#COMPREPLY[@]}}"
    local i
    for ((i = 0; i < ${{#COMPREPLY[@]}}; i++)); do
        printf '%s_ITEM_%d:%s\\n' "$label" "$i" "${{COMPREPLY[$i]}}"
    done
}}

COMP_WORDS=(acm_switchover.py --)
COMP_CWORD=1
_acm_switchover_complete
printf 'OPTS:%s\\n' "${{COMPREPLY[*]}}"

COMP_WORDS=(acm_switchover.py --managed-cluster-expectation-waiver-scope "")
COMP_CWORD=2
_acm_switchover_complete
printf 'PREV:%s\\n' "${{COMPREPLY[*]}}"

COMP_WORDS=(acm_switchover.py --managed-cluster-expectation-waiver-scope "=" post)
COMP_CWORD=3
_acm_switchover_complete
_print_replies "SPLIT_EQ"

COMP_WORDS=(acm_switchover.py --managed-cluster-expectation-waiver-scope "=")
COMP_CWORD=2
_acm_switchover_complete
printf 'SPLIT_EQ_EMPTY:%s\\n' "${{COMPREPLY[*]}}"

COMP_WORDS=(acm_switchover.py "--managed-cluster-expectation-waiver-scope=post")
COMP_CWORD=1
_acm_switchover_complete
printf 'EQ:%s\\n' "${{COMPREPLY[*]}}"

COMP_WORDS=(acm_switchover.py "--managed-cluster-expectation-waiver-scope=nomatch")
COMP_CWORD=1
_acm_switchover_complete
printf 'EMPTY:%s\\n' "${{#COMPREPLY[@]}}"

COMP_WORDS=(acm_switchover.py --report-dir qua)
COMP_CWORD=2
_acm_switchover_complete
_print_replies "REPORT_DIR"

COMP_WORDS=(acm_switchover.py --report-dir "=" qua)
COMP_CWORD=3
_acm_switchover_complete
_print_replies "REPORT_DIR_EQ"

COMP_WORDS=(acm_switchover.py --state-file qua)
COMP_CWORD=2
_acm_switchover_complete
_print_replies "STATE_FILE"
"""
    proc = subprocess.run(["bash", "-c", script], text=True, capture_output=True, check=True)
    lines = dict(line.split(":", 1) for line in proc.stdout.strip().splitlines())
    returned_opts = set(lines["OPTS"].split())
    for expected in (
        "--skip-managed-cluster-expectations",
        "--managed-cluster-expectation-waiver-scope",
        "--managed-cluster-expectation-waiver-actor",
        "--managed-cluster-expectation-waiver-reason",
        "--managed-cluster-expectation-waiver-request-id",
        "--repair-migration-cleanup",
        "--cleanup-repair-actor",
        "--cleanup-repair-reason",
        "--cleanup-repair-evidence",
        "--cleanup-repair-run-id",
        "--cleanup-repair-operation-id",
        "--report-dir",
        "--acknowledge-observability-not-migrated",
    ):
        assert expected in returned_opts
    assert sorted(lines["PREV"].split()) == ["activation", "both", "post_activation"]
    assert lines["SPLIT_EQ_COUNT"] == "1"
    assert lines["SPLIT_EQ_ITEM_0"] == "post_activation"
    assert sorted(lines["SPLIT_EQ_EMPTY"].split()) == ["activation", "both", "post_activation"]
    assert lines["EQ"].split() == ["--managed-cluster-expectation-waiver-scope=post_activation"]
    assert lines["EMPTY"] == "0"
    assert lines["REPORT_DIR_COUNT"] == "1"
    assert lines["REPORT_DIR_ITEM_0"] == "quarter end"
    assert lines["REPORT_DIR_EQ_COUNT"] == "1"
    assert lines["REPORT_DIR_EQ_ITEM_0"] == "quarter end"
    assert lines["STATE_FILE_COUNT"] == "2"
    assert sorted([lines["STATE_FILE_ITEM_0"], lines["STATE_FILE_ITEM_1"]]) == [
        "quarter end",
        "quarter notes.txt",
    ]


def test_acm_switchover_completion_interactive_bash_eq_and_spaced_paths(tmp_path: Path) -> None:
    """Interactive bash completion handles default = word-splitting and paths with spaces."""
    completion_file = COMPLETIONS_DIR / "acm_switchover.py"
    cache_home = tmp_path / "xdg-cache"
    workdir = tmp_path / "work"
    workdir.mkdir()
    (workdir / "quarter end").mkdir()
    (workdir / "quarter notes.txt").write_text("notes", encoding="utf-8")

    master, slave = pty.openpty()
    env = os.environ.copy()
    env["TERM"] = "vt100"
    env["PS1"] = "__ACM_PROMPT__> "
    env["INPUTRC"] = "/dev/null"
    env["XDG_CACHE_HOME"] = str(cache_home)

    proc = subprocess.Popen(
        ["bash", "--norc", "--noprofile", "-i"],
        stdin=slave,
        stdout=slave,
        stderr=slave,
        env=env,
        cwd=workdir,
        start_new_session=True,
        close_fds=True,
    )
    os.close(slave)

    buf = bytearray()

    def wait_for(needle: bytes, timeout: float = 5.0) -> bytes:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            ready, _, _ = select.select([master], [], [], 0.05)
            if ready:
                try:
                    chunk = os.read(master, 4096)
                except OSError:
                    break
                if not chunk:
                    break
                buf.extend(chunk)
                if needle in buf:
                    return bytes(buf)
        raise AssertionError(f"Timed out waiting for {needle!r}; got: {buf.decode(errors='replace')!r}")

    try:
        wait_for(b"__ACM_PROMPT__> ")
        setup_cmd = (
            f"source {str(completion_file)!r}\n"
            "acm_switchover.py() { printf 'ARGV:'; printf '<%s>' \"$@\"; printf '\\n'; }\n"
            "echo __READY__\n"
        )
        interactions = [
            (setup_cmd, "__READY__"),
            (
                "acm_switchover.py --managed-cluster-expectation-waiver-scope=post\t\n",
                "ARGV:<--managed-cluster-expectation-waiver-scope=post_activation>",
            ),
            ("acm_switchover.py --report-dir qua\t\n", "ARGV:<--report-dir><quarter end/>"),
            ("acm_switchover.py --report-dir=qua\t\n", "ARGV:<--report-dir=quarter end/>"),
            ("acm_switchover.py --state-file quarter\\ n\t\n", "ARGV:<--state-file><quarter notes.txt>"),
        ]
        for payload, marker in interactions:
            buf.clear()
            os.write(master, payload.encode("utf-8"))
            wait_for(marker.encode("utf-8"))

        os.write(master, b"exit\n")
        proc.wait(timeout=5)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)
        os.close(master)
