"""Regression checks for bash completion coverage, helpers, and install verification."""

import os
import pty
import re
import select
import stat
import subprocess
import time
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
COMPLETIONS_DIR = REPO_ROOT / "completions"
LIB_SCRIPT = COMPLETIONS_DIR / "_acm_completion_lib.sh"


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


def _write_fake_oc(bin_dir: Path) -> Path:
    """Create a fake oc CLI whose output depends on KUBECONFIG and PWD."""
    oc_path = bin_dir / "oc"
    oc_path.write_text(
        """#!/usr/bin/env bash
if [[ "${1:-}" == "config" && "${2:-}" == "get-contexts" && "${3:-}" == "-o" && "${4:-}" == "name" ]]; then
    if [[ -n "${FAKE_OC_LOG:-}" ]]; then
        printf '%s\\n' "${KUBECONFIG:-}" >> "${FAKE_OC_LOG}"
    fi
    if [[ -n "${KUBECONFIG:-}" && -f "${KUBECONFIG}" ]]; then
        cat "${KUBECONFIG}"
    elif [[ "${KUBECONFIG:-}" == *"kube-b"* ]]; then
        printf '%s\\n' "cluster-b-primary" "cluster-b-secondary"
    else
        printf '%s\\n' "alpha-ctx" "ctx-a*b" "ctx-axb" "[bracket-ctx]" 'ctx-$HOME' "ctx-(1)"
    fi
    exit 0
fi
exit 1
""",
        encoding="utf-8",
    )
    oc_path.chmod(0o755)
    return oc_path


def _run_bash(script: str, env: dict[str, str], cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", "-c", script],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        env=env,
        cwd=str(cwd) if cwd is not None else None,
        timeout=15,
    )


def _base_env(tmp_path: Path, bin_dir: Path | None = None) -> dict[str, str]:
    path_parts = [str(bin_dir)] if bin_dir is not None else []
    path_parts.append(os.environ.get("PATH", "/usr/bin:/bin"))
    return {
        "PATH": ":".join(path_parts),
        "HOME": str(tmp_path / "home"),
        "XDG_CACHE_HOME": str(tmp_path / "xdg-cache"),
        "ACM_CLI_BIN": "oc",
    }


def test_all_completion_scripts_pass_bash_syntax_and_avoid_compgen_w():
    completion_files = sorted(
        p for p in COMPLETIONS_DIR.iterdir() if p.is_file() and _is_repo_owned_completion_name(p.name)
    )
    assert completion_files

    for path in completion_files:
        proc = subprocess.run(
            ["bash", "-n", str(path)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=10,
        )
        assert proc.returncode == 0, f"bash -n failed for {path.name}: {proc.stderr}"
        content = path.read_text(encoding="utf-8")
        assert re.search(r"\bcompgen\s+-W\b", content) is None, f"Unexpected compgen -W in {path.name}"


def test_cache_dir_selection_uses_private_paths(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _write_fake_oc(bin_dir)

    env_xdg = _base_env(tmp_path, bin_dir)
    res_xdg = _run_bash(f'source "{LIB_SCRIPT}" && _acm_cache_dir_path', env_xdg)
    assert res_xdg.returncode == 0, res_xdg.stderr
    assert res_xdg.stdout.strip() == str(tmp_path / "xdg-cache" / "acm_switchover_completion")

    env_home = _base_env(tmp_path, bin_dir)
    env_home["XDG_CACHE_HOME"] = ""
    res_home = _run_bash(f'source "{LIB_SCRIPT}" && _acm_cache_dir_path', env_home)
    assert res_home.returncode == 0, res_home.stderr
    assert res_home.stdout.strip() == str(tmp_path / "home" / ".cache" / "acm_switchover_completion")

    env_uid = _base_env(tmp_path, bin_dir)
    env_uid["XDG_CACHE_HOME"] = ""
    env_uid["HOME"] = ""
    env_uid["TMPDIR"] = str(tmp_path / "tmpbase")
    res_uid = _run_bash(f'source "{LIB_SCRIPT}" && _acm_cache_dir_path', env_uid)
    assert res_uid.returncode == 0, res_uid.stderr
    assert res_uid.stdout.strip() == str(tmp_path / "tmpbase" / f"acm_switchover_completion_{os.geteuid()}")


def test_cache_directory_created_with_0700_and_separates_kubeconfigs(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _write_fake_oc(bin_dir)
    log_file = tmp_path / "oc.log"

    env_a = _base_env(tmp_path, bin_dir)
    env_a["KUBECONFIG"] = str(tmp_path / "kube-a")
    env_a["FAKE_OC_LOG"] = str(log_file)
    res_a = _run_bash(f'source "{LIB_SCRIPT}" && _acm_get_contexts && _acm_get_contexts', env_a)
    assert res_a.returncode == 0, res_a.stderr

    cache_dir = tmp_path / "xdg-cache" / "acm_switchover_completion"
    assert cache_dir.is_dir()
    assert stat.S_IMODE(cache_dir.stat().st_mode) == 0o700
    assert len(log_file.read_text(encoding="utf-8").splitlines()) == 1

    env_b = _base_env(tmp_path, bin_dir)
    env_b["KUBECONFIG"] = str(tmp_path / "kube-b")
    env_b["FAKE_OC_LOG"] = str(log_file)
    res_b = _run_bash(f'source "{LIB_SCRIPT}" && _acm_get_contexts', env_b)
    assert res_b.returncode == 0, res_b.stderr
    assert res_b.stdout.splitlines() == ["cluster-b-primary", "cluster-b-secondary"]
    cache_files = sorted(cache_dir.glob("contexts_*.txt"))
    assert len(cache_files) == 2


def test_absolute_cli_path_and_relative_kubeconfig_isolate_cache_entries(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    oc_bin = _write_fake_oc(bin_dir)

    dir_a = tmp_path / "proj-a"
    dir_b = tmp_path / "proj-b"
    dir_a.mkdir()
    dir_b.mkdir()
    (dir_a / "kubeconfig").write_text("ctx-from-dir-a\n", encoding="utf-8")
    (dir_b / "kubeconfig").write_text("ctx-from-dir-b\n", encoding="utf-8")

    env = _base_env(tmp_path, bin_dir)
    env["ACM_CLI_BIN"] = str(oc_bin)
    env["KUBECONFIG"] = "./kubeconfig"

    res_a = _run_bash(f'source "{LIB_SCRIPT}" && _acm_get_contexts', env, cwd=dir_a)
    res_b = _run_bash(f'source "{LIB_SCRIPT}" && _acm_get_contexts', env, cwd=dir_b)
    assert res_a.returncode == 0, res_a.stderr
    assert res_b.returncode == 0, res_b.stderr
    assert res_a.stdout.splitlines() == ["ctx-from-dir-a"]
    assert res_b.stdout.splitlines() == ["ctx-from-dir-b"]

    cache_dir = tmp_path / "xdg-cache" / "acm_switchover_completion"
    assert len(list(cache_dir.glob("contexts_*.txt"))) == 2


def test_cache_dir_and_file_checks_fall_back_safely(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _write_fake_oc(bin_dir)

    xdg_cache = tmp_path / "xdg-cache"
    xdg_cache.mkdir()
    real_target_dir = tmp_path / "real-target-dir"
    real_target_dir.mkdir()
    (xdg_cache / "acm_switchover_completion").symlink_to(real_target_dir)

    env = _base_env(tmp_path, bin_dir)
    res_dir_sym = _run_bash(f'source "{LIB_SCRIPT}" && _acm_get_contexts', env)
    assert res_dir_sym.returncode == 0, res_dir_sym.stderr
    assert "alpha-ctx" in res_dir_sym.stdout.splitlines()
    assert list(real_target_dir.iterdir()) == []

    # Replace linked dir with real dir, then test an existing link at the cache file path.
    (xdg_cache / "acm_switchover_completion").unlink()
    real_cache_dir = xdg_cache / "acm_switchover_completion"
    real_cache_dir.mkdir(mode=0o700)
    preserved_target = tmp_path / "preserved-target.txt"
    preserved_target.write_text("unrelated-content\n", encoding="utf-8")

    key_proc = _run_bash(
        f'source "{LIB_SCRIPT}" && _acm_cache_key "${{ACM_CLI_BIN}}"',
        env,
    )
    assert key_proc.returncode == 0, key_proc.stderr
    cache_file = real_cache_dir / f"contexts_{key_proc.stdout.strip()}.txt"
    cache_file.symlink_to(preserved_target)

    res_file_sym = _run_bash(f'source "{LIB_SCRIPT}" && _acm_get_contexts', env)
    assert res_file_sym.returncode == 0, res_file_sym.stderr
    lines = res_file_sym.stdout.splitlines()
    assert "alpha-ctx" in lines
    assert "unrelated-content" not in lines
    assert preserved_target.read_text(encoding="utf-8") == "unrelated-content\n"

    # A dangling link at the cache file path must also fall back to direct query without creating the target.
    cache_file.unlink()
    missing_target = tmp_path / "missing-target.txt"
    cache_file.symlink_to(missing_target)
    res_dangling = _run_bash(f'source "{LIB_SCRIPT}" && _acm_get_contexts', env)
    assert res_dangling.returncode == 0, res_dangling.stderr
    assert "alpha-ctx" in res_dangling.stdout.splitlines()
    assert not missing_target.exists()

    # Non-0700 cache dirs (0755 or 0500) and writable file modes must be normalized or ignored.
    cache_file.unlink()
    cache_file.write_text("stale-entry\n", encoding="utf-8")
    cache_file.chmod(0o666)
    real_cache_dir.chmod(0o755)
    res_mode = _run_bash(f'source "{LIB_SCRIPT}" && _acm_get_contexts', env)
    assert res_mode.returncode == 0, res_mode.stderr
    assert stat.S_IMODE(real_cache_dir.stat().st_mode) == 0o700
    assert "alpha-ctx" in res_mode.stdout.splitlines()
    assert "stale-entry" not in res_mode.stdout.splitlines()

    cache_file.unlink()
    real_cache_dir.chmod(0o500)
    res_ro_dir = _run_bash(f'source "{LIB_SCRIPT}" && _acm_get_contexts', env)
    assert res_ro_dir.returncode == 0, res_ro_dir.stderr
    assert stat.S_IMODE(real_cache_dir.stat().st_mode) == 0o700
    assert "alpha-ctx" in res_ro_dir.stdout.splitlines()

    # When the cache dir cannot be created at all, direct fallback still returns contexts.
    locked_parent = tmp_path / "locked-parent"
    locked_parent.mkdir(mode=0o500)
    try:
        env_locked = _base_env(tmp_path, bin_dir)
        env_locked["XDG_CACHE_HOME"] = str(locked_parent)
        res_locked = _run_bash(f'source "{LIB_SCRIPT}" && _acm_get_contexts', env_locked)
        assert res_locked.returncode == 0, res_locked.stderr
        assert "alpha-ctx" in res_locked.stdout.splitlines()
    finally:
        locked_parent.chmod(0o700)


@pytest.mark.parametrize(
    ("script_name", "func_name", "flag", "inline_mode"),
    [
        ("acm_switchover.py", "_acm_switchover_complete", "--primary-context", False),
        ("acm_switchover.py", "_acm_switchover_complete", "--secondary-context=", True),
        ("check_rbac.py", "_check_rbac_complete", "--context=", True),
        ("discover-hub.sh", "_discover_hub_complete", "--contexts", False),
        ("generate-sa-kubeconfig.sh", "_generate_sa_kubeconfig_complete", "--context=", True),
        ("postflight-check.sh", "_postflight_check_complete", "--new-hub-context", False),
        ("preflight-check.sh", "_preflight_check_complete", "--primary-context=", True),
    ],
)
def test_context_completion_matches_literally_and_handles_empty_prefix(
    tmp_path, script_name, func_name, flag, inline_mode
):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _write_fake_oc(bin_dir)
    env = _base_env(tmp_path, bin_dir)
    script_path = COMPLETIONS_DIR / script_name

    if inline_mode:
        words_bracket = f'COMP_WORDS=("{script_name}" "{flag}[bracket"); COMP_CWORD=1'
        words_glob = f'COMP_WORDS=("{script_name}" "{flag}ctx-a*"); COMP_CWORD=1'
        words_empty = f'COMP_WORDS=("{script_name}" "{flag}"); COMP_CWORD=1'
        expected_bracket = f"{flag}[bracket-ctx]"
        expected_glob = f"{flag}ctx-a*b"
        expected_empty = f"{flag}alpha-ctx"
        expected_literal_var = f"{flag}ctx-$HOME"
        expected_paren = f"{flag}ctx-(1)"
    else:
        words_bracket = f'COMP_WORDS=("{script_name}" "{flag}" "[bracket"); COMP_CWORD=2'
        words_glob = f'COMP_WORDS=("{script_name}" "{flag}" "ctx-a*"); COMP_CWORD=2'
        words_empty = f'COMP_WORDS=("{script_name}" "{flag}" ""); COMP_CWORD=2'
        expected_bracket = "[bracket-ctx]"
        expected_glob = "ctx-a*b"
        expected_empty = "alpha-ctx"
        expected_literal_var = "ctx-$HOME"
        expected_paren = "ctx-(1)"

    res_literal = _run_bash(
        f"""
        source "{script_path}"
        {words_bracket}
        {func_name}
        printf '%s\\n' "${{COMPREPLY[@]}}"
        """,
        env,
    )
    assert res_literal.returncode == 0, res_literal.stderr
    assert res_literal.stdout.splitlines() == [expected_bracket]

    # Literal prefix matching must distinguish "ctx-a*" from "ctx-axb".
    res_glob = _run_bash(
        f"""
        source "{script_path}"
        {words_glob}
        {func_name}
        printf '%s\\n' "${{COMPREPLY[@]}}"
        """,
        env,
    )
    assert res_glob.returncode == 0, res_glob.stderr
    assert res_glob.stdout.splitlines() == [expected_glob]

    # Empty inline prefixes and metacharacter strings must remain literal.
    res_empty = _run_bash(
        f"""
        source "{script_path}"
        {words_empty}
        {func_name}
        printf '%s\\n' "${{COMPREPLY[@]}}"
        """,
        env,
    )
    assert res_empty.returncode == 0, res_empty.stderr
    lines = res_empty.stdout.splitlines()
    assert expected_empty in lines
    assert expected_literal_var in lines
    assert expected_paren in lines


def test_split_equals_and_inline_list_completion(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _write_fake_oc(bin_dir)
    env = _base_env(tmp_path, bin_dir)
    preflight_script = COMPLETIONS_DIR / "preflight-check.sh"

    # Interactive Bash splits "--flag=" across COMP_WORDS ("--flag" "=" [prefix]).
    res_split_empty = _run_bash(
        f"""
        source "{preflight_script}"
        COMP_WORDS=("preflight-check.sh" "--method" "=")
        COMP_CWORD=2
        _preflight_check_complete
        printf '%s\\n' "${{COMPREPLY[@]}}"
        """,
        env,
    )
    assert res_split_empty.returncode == 0, res_split_empty.stderr
    assert res_split_empty.stdout.splitlines() == ["passive", "full"]

    res_split_prefix = _run_bash(
        f"""
        source "{preflight_script}"
        COMP_WORDS=("preflight-check.sh" "--method" "=" "p")
        COMP_CWORD=3
        _preflight_check_complete
        printf '%s\\n' "${{COMPREPLY[@]}}"
        """,
        env,
    )
    assert res_split_prefix.returncode == 0, res_split_prefix.stderr
    assert res_split_prefix.stdout.splitlines() == ["passive"]

    res_split_ctx = _run_bash(
        f"""
        source "{preflight_script}"
        COMP_WORDS=("preflight-check.sh" "--primary-context" "=")
        COMP_CWORD=2
        _preflight_check_complete
        printf '%s\\n' "${{COMPREPLY[@]}}"
        """,
        env,
    )
    assert res_split_ctx.returncode == 0, res_split_ctx.stderr
    assert "alpha-ctx" in res_split_ctx.stdout.splitlines()

    # Non-split inline "--method=" with no trailing empty word must expand both methods.
    res_inline = _run_bash(
        f"""
        source "{preflight_script}"
        COMP_WORDS=("preflight-check.sh" "--method=")
        COMP_CWORD=1
        _preflight_check_complete
        printf '%s\\n' "${{COMPREPLY[@]}}"
        """,
        env,
    )
    assert res_inline.returncode == 0, res_inline.stderr
    assert res_inline.stdout.splitlines() == ["--method=passive", "--method=full"]


def test_interactive_bash_completes_inline_options_and_contexts(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _write_fake_oc(bin_dir)
    env = _base_env(tmp_path, bin_dir)
    env["TERM"] = "dumb"
    env["PS1"] = "P> "
    preflight_script = COMPLETIONS_DIR / "preflight-check.sh"

    master, slave = pty.openpty()
    proc = subprocess.Popen(
        ["bash", "--norc", "--noprofile", "-i"],
        stdin=slave,
        stdout=slave,
        stderr=slave,
        close_fds=True,
        env=env,
    )
    os.close(slave)

    def _read_until(needle: str, timeout: float = 5.0) -> str:
        chunks = bytearray()
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            remaining = max(0.01, min(0.05, deadline - time.monotonic()))
            readable, _, _ = select.select([master], [], [], remaining)
            if readable:
                try:
                    data = os.read(master, 4096)
                except OSError:
                    break
                if not data:
                    break
                chunks.extend(data)
                if needle in chunks.decode(errors="replace"):
                    return chunks.decode(errors="replace")
        return chunks.decode(errors="replace")

    try:
        _read_until("P> ")
        os.write(master, f'source "{preflight_script}"\n'.encode())
        _read_until("P> ")

        os.write(master, b"preflight-check.sh --method=\t\t")
        list_out = _read_until("passive")
        if "full" not in list_out:
            list_out += _read_until("full")
        assert "passive" in list_out and "full" in list_out, list_out

        os.write(master, b"\x15preflight-check.sh --method=p\t")
        method_out = _read_until("passive")
        assert "passive" in method_out and "--method=--method=" not in method_out, method_out

        os.write(master, b"\x15preflight-check.sh --primary-context=al\t")
        ctx_out = _read_until("alpha-ctx")
        assert "alpha-ctx" in ctx_out, ctx_out

        os.write(master, b"\x03exit\n")
    finally:
        try:
            proc.wait(timeout=1.5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=2)
        os.close(master)


@pytest.mark.parametrize(
    ("script_name", "func_name", "flag", "prefix", "expected"),
    [
        ("acm_switchover.py", "_acm_switchover_complete", "--method", "p", "passive"),
        ("check_rbac.py", "_check_rbac_complete", "--role", "o", "operator"),
        ("discover-hub.sh", "_discover_hub_complete", "--contexts", "al", "alpha-ctx"),
        ("generate-merged-kubeconfig.sh", "_generate_merged_kubeconfig_complete", "--output", "kcfg", "kcfg.yaml"),
        ("generate-sa-kubeconfig.sh", "_generate_sa_kubeconfig_complete", "--context", "al", "alpha-ctx"),
        ("postflight-check.sh", "_postflight_check_complete", "--new-hub-context", "al", "alpha-ctx"),
        ("preflight-check.sh", "_preflight_check_complete", "--method", "p", "passive"),
        ("show_state.py", "_show_state_complete", "--state-file", "kcfg", "kcfg.yaml"),
    ],
)
def test_split_equals_across_all_completion_callers(tmp_path, script_name, func_name, flag, prefix, expected):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _write_fake_oc(bin_dir)
    work_dir = tmp_path / "work"
    work_dir.mkdir()
    (work_dir / "kcfg.yaml").write_text("", encoding="utf-8")
    env = _base_env(tmp_path, bin_dir)
    script_path = COMPLETIONS_DIR / script_name

    res = _run_bash(
        f"""
        source "{script_path}"
        COMP_WORDS=("{script_name}" "{flag}" "=" "{prefix}")
        COMP_CWORD=3
        {func_name}
        printf '%s\\n' "${{COMPREPLY[@]}}"
        """,
        env,
        cwd=work_dir,
    )
    assert res.returncode == 0, res.stderr
    assert expected in res.stdout.splitlines()


def test_cold_cache_failure_partial_output_and_empty_success(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    count_file = tmp_path / "calls.txt"
    oc_path = bin_dir / "oc"
    oc_path.write_text(
        """#!/usr/bin/env bash
count=0
if [[ -f "${COUNT_FILE}" ]]; then
    count=$(<"${COUNT_FILE}")
fi
count=$((count + 1))
printf '%s\\n' "$count" > "${COUNT_FILE}"
case "${OC_BEHAVIOR}" in
    empty-then-ok)
        if (( count == 1 )); then
            exit 1
        fi
        printf '%s\\n' "recovered-ctx"
        exit 0
        ;;
    partial-fail)
        printf '%s\\n' "partial-ctx"
        exit 1
        ;;
    empty-ok)
        exit 0
        ;;
esac
exit 1
""",
        encoding="utf-8",
    )
    oc_path.chmod(0o755)

    env = _base_env(tmp_path, bin_dir)
    env["COUNT_FILE"] = str(count_file)
    env["OC_BEHAVIOR"] = "empty-then-ok"
    res_recovered = _run_bash(f'source "{LIB_SCRIPT}" && _acm_get_contexts', env)
    assert res_recovered.returncode == 0, res_recovered.stderr
    assert res_recovered.stdout.splitlines() == ["recovered-ctx"]
    assert count_file.read_text(encoding="utf-8").strip() == "2"

    count_file.unlink()
    env_partial = _base_env(tmp_path, bin_dir)
    env_partial["XDG_CACHE_HOME"] = str(tmp_path / "xdg-partial")
    env_partial["COUNT_FILE"] = str(count_file)
    env_partial["OC_BEHAVIOR"] = "partial-fail"
    res_partial = _run_bash(f'source "{LIB_SCRIPT}" && _acm_get_contexts', env_partial)
    assert res_partial.returncode == 0, res_partial.stderr
    assert res_partial.stdout == ""
    cache_dir_partial = tmp_path / "xdg-partial" / "acm_switchover_completion"
    assert not list(cache_dir_partial.glob("contexts_*.txt"))

    count_file.unlink()
    env_empty = _base_env(tmp_path, bin_dir)
    env_empty["XDG_CACHE_HOME"] = str(tmp_path / "xdg-empty")
    env_empty["COUNT_FILE"] = str(count_file)
    env_empty["OC_BEHAVIOR"] = "empty-ok"
    res_empty = _run_bash(f'source "{LIB_SCRIPT}" && _acm_get_contexts', env_empty)
    assert res_empty.returncode == 0, res_empty.stderr
    assert res_empty.stdout == ""
    assert count_file.read_text(encoding="utf-8").strip() == "1"


def test_unreadable_cache_special_dir_bits_and_stale_refresh_fallbacks(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _write_fake_oc(bin_dir)
    env = _base_env(tmp_path, bin_dir)

    key_proc = _run_bash(f'source "{LIB_SCRIPT}" && _acm_cache_key "${{ACM_CLI_BIN}}"', env)
    assert key_proc.returncode == 0, key_proc.stderr
    cache_dir = tmp_path / "xdg-cache" / "acm_switchover_completion"
    cache_dir.mkdir(parents=True, mode=0o700)
    cache_file = cache_dir / f"contexts_{key_proc.stdout.strip()}.txt"

    # Special bits on cache directory (sticky 1700, setgid 2700 when supported) normalize to 0700.
    cache_dir.chmod(0o1700)
    res_sticky = _run_bash(f'source "{LIB_SCRIPT}" && _acm_get_contexts', env)
    assert res_sticky.returncode == 0, res_sticky.stderr
    assert stat.S_IMODE(cache_dir.stat().st_mode) == 0o700
    assert "alpha-ctx" in res_sticky.stdout.splitlines()

    cache_dir.chmod(0o2700)
    if stat.S_IMODE(cache_dir.stat().st_mode) & stat.S_ISGID:
        cache_file.unlink()
        res_setgid = _run_bash(f'source "{LIB_SCRIPT}" && _acm_get_contexts', env)
        assert res_setgid.returncode == 0, res_setgid.stderr
        assert stat.S_IMODE(cache_dir.stat().st_mode) == 0o700
        assert "alpha-ctx" in res_setgid.stdout.splitlines()

    # Stale cache refreshes synchronously on success, and falls back directly when mv or mktemp fails.
    old_mtime = time.time() - 3600
    cache_file.write_text("stale-ctx\n", encoding="utf-8")
    os.utime(cache_file, (old_mtime, old_mtime))
    res_stale_ok = _run_bash(f'source "{LIB_SCRIPT}" && _acm_get_contexts', env)
    assert res_stale_ok.returncode == 0, res_stale_ok.stderr
    assert "alpha-ctx" in res_stale_ok.stdout.splitlines()
    assert "stale-ctx" not in res_stale_ok.stdout.splitlines()

    fail_bin = tmp_path / "fail-bin"
    fail_bin.mkdir()
    _write_fake_oc(fail_bin)
    (fail_bin / "mv").write_text("#!/usr/bin/env bash\nexit 1\n", encoding="utf-8")
    (fail_bin / "mv").chmod(0o755)
    env_fail_mv = _base_env(tmp_path, fail_bin)
    cache_file.write_text("stale-ctx\n", encoding="utf-8")
    os.utime(cache_file, (old_mtime, old_mtime))
    res_fail_mv = _run_bash(f'source "{LIB_SCRIPT}" && _acm_get_contexts', env_fail_mv)
    assert res_fail_mv.returncode == 0, res_fail_mv.stderr
    assert "alpha-ctx" in res_fail_mv.stdout.splitlines()
    assert "stale-ctx" not in res_fail_mv.stdout.splitlines()

    (fail_bin / "mv").unlink()
    (fail_bin / "mktemp").write_text("#!/usr/bin/env bash\nexit 1\n", encoding="utf-8")
    (fail_bin / "mktemp").chmod(0o755)
    os.utime(cache_file, (old_mtime, old_mtime))
    res_fail_mktemp = _run_bash(f'source "{LIB_SCRIPT}" && _acm_get_contexts', env_fail_mv)
    assert res_fail_mktemp.returncode == 0, res_fail_mktemp.stderr
    assert "alpha-ctx" in res_fail_mktemp.stdout.splitlines()
    assert "stale-ctx" not in res_fail_mktemp.stdout.splitlines()


@pytest.mark.skipif(
    hasattr(os, "geteuid") and os.geteuid() == 0,
    reason="root can read mode-000 files, so the unreadable-cache path is unreachable",
)
def test_unreadable_cache_file_falls_back_to_direct_query(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _write_fake_oc(bin_dir)
    env = _base_env(tmp_path, bin_dir)

    key_proc = _run_bash(f'source "{LIB_SCRIPT}" && _acm_cache_key "${{ACM_CLI_BIN}}"', env)
    assert key_proc.returncode == 0, key_proc.stderr
    cache_dir = tmp_path / "xdg-cache" / "acm_switchover_completion"
    cache_dir.mkdir(parents=True, mode=0o700)
    cache_file = cache_dir / f"contexts_{key_proc.stdout.strip()}.txt"

    # Unreadable owner cache file falls back cleanly without read errors.
    cache_file.write_text("stale-ctx\n", encoding="utf-8")
    cache_file.chmod(0o000)
    try:
        res_unreadable = _run_bash(f'source "{LIB_SCRIPT}" && _acm_get_contexts', env)
    finally:
        cache_file.chmod(0o600)
    assert res_unreadable.returncode == 0
    assert res_unreadable.stderr == ""
    assert "alpha-ctx" in res_unreadable.stdout.splitlines()
    assert "stale-ctx" not in res_unreadable.stdout.splitlines()


def test_newline_kubeconfig_paths_and_cksum_failure_do_not_collide(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _write_fake_oc(bin_dir)

    dir_one = tmp_path / "dir\nfirst"
    dir_two = tmp_path / "dir\nsecond"
    dir_one.mkdir()
    dir_two.mkdir()
    cfg_one = dir_one / "kubeconfig"
    cfg_two = dir_two / "kubeconfig"
    cfg_one.write_text("ctx-newline-one\n", encoding="utf-8")
    cfg_two.write_text("ctx-newline-two\n", encoding="utf-8")

    env_one = _base_env(tmp_path, bin_dir)
    env_one["KUBECONFIG"] = str(cfg_one)
    env_two = _base_env(tmp_path, bin_dir)
    env_two["KUBECONFIG"] = str(cfg_two)

    res_one = _run_bash(f'source "{LIB_SCRIPT}" && _acm_get_contexts', env_one)
    res_two = _run_bash(f'source "{LIB_SCRIPT}" && _acm_get_contexts', env_two)
    assert res_one.returncode == 0, res_one.stderr
    assert res_two.returncode == 0, res_two.stderr
    assert res_one.stdout.splitlines() == ["ctx-newline-one"]
    assert res_two.stdout.splitlines() == ["ctx-newline-two"]
    cache_dir = tmp_path / "xdg-cache" / "acm_switchover_completion"
    assert len(list(cache_dir.glob("contexts_*.txt"))) == 2

    # If cksum fails, direct fallback returns distinct contexts with zero shared cache files.
    cksum_fail_bin = tmp_path / "cksum-fail-bin"
    cksum_fail_bin.mkdir()
    _write_fake_oc(cksum_fail_bin)
    (cksum_fail_bin / "cksum").write_text("#!/usr/bin/env bash\nexit 1\n", encoding="utf-8")
    (cksum_fail_bin / "cksum").chmod(0o755)

    xdg_no_cksum = tmp_path / "xdg-no-cksum"
    env_ck_one = _base_env(tmp_path, cksum_fail_bin)
    env_ck_one["XDG_CACHE_HOME"] = str(xdg_no_cksum)
    env_ck_one["KUBECONFIG"] = str(cfg_one)
    env_ck_two = _base_env(tmp_path, cksum_fail_bin)
    env_ck_two["XDG_CACHE_HOME"] = str(xdg_no_cksum)
    env_ck_two["KUBECONFIG"] = str(cfg_two)

    res_ck_one = _run_bash(f'source "{LIB_SCRIPT}" && _acm_get_contexts', env_ck_one)
    res_ck_two = _run_bash(f'source "{LIB_SCRIPT}" && _acm_get_contexts', env_ck_two)
    assert res_ck_one.returncode == 0, res_ck_one.stderr
    assert res_ck_two.returncode == 0, res_ck_two.stderr
    assert res_ck_one.stdout.splitlines() == ["ctx-newline-one"]
    assert res_ck_two.stdout.splitlines() == ["ctx-newline-two"]
    no_cksum_dir = xdg_no_cksum / "acm_switchover_completion"
    assert not (no_cksum_dir.exists() and list(no_cksum_dir.glob("contexts_*.txt")))


def test_completion_helpers_preserve_caller_umask_and_ifs(tmp_path):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    _write_fake_oc(bin_dir)
    env = _base_env(tmp_path, bin_dir)

    res = _run_bash(
        f"""
        umask 0027
        IFS=':'
        before_umask=$(umask)
        source "{LIB_SCRIPT}"
        after_source_umask=$(umask)
        _acm_get_contexts >/dev/null
        COMP_WORDS=(cmd "--method=" "")
        COMP_CWORD=2
        _acm_complete_from_list "passive full" "--method=" ""
        printf '%s|%s|%s|%s\\n' "$before_umask" "$after_source_umask" "$(umask)" "${{#IFS}}"
        printf '%s\\n' "${{COMPREPLY[@]}}"
        """,
        env,
    )
    assert res.returncode == 0, res.stderr
    lines = res.stdout.splitlines()
    assert lines[0] == "0027|0027|0027|1"
    assert lines[1:] == ["--method=passive", "--method=full"]

    cache_dir = tmp_path / "xdg-cache" / "acm_switchover_completion"
    cache_files = list(cache_dir.glob("contexts_*.txt"))
    assert len(cache_files) == 1
    assert " " not in cache_files[0].name
