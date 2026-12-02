"""Non-live release static-gate entry point.

Runs release metadata validation (when a profile supplies the files) and the static
gates for the selected streams, then writes a redacted ``static-gates.json`` and a
non-live summary. It never contacts a cluster: this module must not import the live
orchestrator, the Kubernetes client, or the discovery code, and it makes no ``oc`` or
``kubectl`` call. Its output is never certification evidence.
Trust boundary: the runner neutralizes the environment variables and user-directory locations that can select a
cluster, an inventory, plugins or a release mode. The interpreter found on PATH, its own site-packages and installed
pytest plugins, the container runtime, the gates' collections path, and the checkout with its local Git
metadata (repo-local config such as filter or clean drivers, and tracked .gitattributes) are trusted inputs; run this entry point
from a dedicated, controlled toolchain.
"""

from __future__ import annotations

import argparse
import copy
import json
import os
import re
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, replace
from datetime import datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from tests.release.checks.metadata import validate_release_metadata
from tests.release.checks.static_gates import (
    GateCommand,
    build_default_gate_commands,
    run_gate_command,
)
from tests.release.reporting.artifacts import REQUIRED_JSON_ARTIFACTS, ReleaseArtifacts

NON_LIVE_MODE = "non_live_static_gates"
STATUS_PASSED = "non_live_passed"
STATUS_PARTIAL = "non_live_partial"
STATUS_FAILED = "non_live_failed"
SUPPORTED_STREAMS = ("python", "ansible")
NOT_CERTIFICATION_NOTICE = (
    "Non-live static-gate evidence. Not live certification evidence and never certification eligible."
)

GateRunner = Callable[[GateCommand, Path], Any]
ToolchainProbe = Callable[[Path], dict[str, Any]]  # test seam; the default probe uses the controlled environment


def _run_controlled(argv: list[str], *, env: Mapping[str, str], cwd: Path) -> str | None:
    """The only place this module starts a subprocess itself: env and cwd are mandatory, never inherited.

    Returns raw stdout, or None when the process could not start or exited non-zero.
    """
    try:
        completed = subprocess.run(
            argv, text=True, capture_output=True, check=False, timeout=60, env=dict(env), cwd=cwd
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return completed.stdout or "" if completed.returncode == 0 else None


def probe_toolchain(repo_root: Path, env: Mapping[str, str], *, ansible: bool = True) -> dict[str, Any]:
    """Record the resolved Python, ansible-core and kubernetes.core versions (read-only, no cluster).

    The Ansible probes run in the same controlled environment as the gates, and are skipped (``not_probed``)
    when no Ansible gate ran.
    """
    result: dict[str, Any] = {
        "launcher_python": sys.version.split()[0],
        "launcher_python_executable": sys.executable,
        "ansible_core": "not_probed",
        "kubernetes_core": "not_probed",
    }
    if not ansible:
        return result
    search_path = os.pathsep.join((str(repo_root), str(Path.home() / ".ansible/collections")))
    probe_env = {**env, "ANSIBLE_COLLECTIONS_PATH": search_path}
    first = (_run_controlled(["ansible", "--version"], env=probe_env, cwd=repo_root) or "").splitlines()
    ansible_core = None
    if first:
        match = re.search(r"core\s+(\S+?)\]?\s*$", first[0]) or re.search(r"(\d+\.\d+\.\d+\S*)", first[0])
        ansible_core = match.group(1).rstrip("]") if match else first[0]
    kubernetes_core = None
    listing = _run_controlled(
        ["ansible-galaxy", "collection", "list", "kubernetes.core", "--format", "json"], env=probe_env, cwd=repo_root
    )
    if listing:
        try:
            for collections in json.loads(listing).values():
                if "kubernetes.core" in collections:
                    kubernetes_core = collections["kubernetes.core"].get("version")
                    break
        except (ValueError, AttributeError):
            kubernetes_core = None
    result.update({"ansible_core": ansible_core, "kubernetes_core": kubernetes_core, "collections_path": search_path})
    return result


def probe_gate_python(env: Mapping[str, str], cwd: Path) -> dict[str, Any]:
    """Version and executable of the `python` the gates will run (PATH resolved in the child env and gate cwd)."""
    script = "import sys;print(sys.version.split()[0]);print(sys.executable)"
    out = _run_controlled(["python", "-c", script], env=env, cwd=cwd)
    lines = out.splitlines() if out else []
    return {"python": lines[0] if lines else None, "python_executable": lines[1] if len(lines) > 1 else None}


def _launch_failure(command: GateCommand, exc: OSError) -> dict[str, Any]:
    """Failed gate result for a gate whose executable could not be launched (class and fixed executable basename only)."""
    missing = os.path.basename(command.command[0])
    return {
        "gate_id": command.gate_id,
        "label": command.label,
        "command": command.command,
        "returncode": None,
        "status": "failed",
        "stdout_path": "",
        "stderr_path": "",
        "required": command.required,
        "diagnostics": [f"launch_failed: {type(exc).__name__}: {missing}"],
    }


GIT_NEUTRAL_FLAGS = ("-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null", "-c", "core.untrackedCache=false")


def _git_state(repo_root: Path, env: Mapping[str, str]) -> dict[str, Any]:
    """Commit, dirty flag and changed paths (paths only, never contents). Read-only, config and hooks neutralized.

    ``status`` is ``ok`` or ``unreadable``; an unreadable state has no commit or dirty flag and must never be read
    as clean. ``failure`` is a fixed class name, never free text from git.
    """
    state: dict[str, Any] = {"status": "ok", "failure": None, "commit": None, "dirty": None, "changed_paths": []}
    base = ["git", *GIT_NEUTRAL_FLAGS, "-C", str(repo_root)]
    commit = (_run_controlled([*base, "rev-parse", "HEAD"], env=env, cwd=repo_root) or "").strip()
    if not commit:
        return {**state, "status": "unreadable", "failure": "rev_parse_failed"}
    status = _run_controlled([*base, "status", "--porcelain"], env=env, cwd=repo_root)
    if status is None:
        return {**state, "status": "unreadable", "failure": "status_failed", "commit": commit}
    lines = [line for line in status.splitlines() if line.strip()]
    return {**state, "commit": commit, "changed_paths": sorted(line[3:] for line in lines), "dirty": bool(lines)}


def _git_report(before: dict[str, Any], after: dict[str, Any]) -> dict[str, Any]:
    readable = before["status"] == "ok" and after["status"] == "ok"
    new_paths = sorted(set(after["changed_paths"]) - set(before["changed_paths"])) if readable else []
    return {
        "before": before,
        "after": after,
        "gates_dirtied_checkout": bool(new_paths) if readable else None,
        "new_paths_after_gates": new_paths,
    }


# Prefixes removed from the child environment: cluster credentials, Ansible loaders, and every switch that
# selects a release profile or live behaviour (ACM_RELEASE_PROFILE, ACM_ENABLE_LIVE_*, E2E_*), or injects pytest
# options and plugins (PYTEST_ADDOPTS, PYTEST_PLUGINS) or Python start-up code.
CLUSTER_ENV_PREFIXES = (
    "KUBECONFIG",
    "KUBERNETES_",
    "K8S_AUTH_",
    "OC_",
    "ANSIBLE_",
    "GIT_",
    "ACM_",
    "E2E_",
    "PYTEST_",
    "HYPOTHESIS_",
    "PYTHONPATH",
    "PYTHONHOME",
    "PYTHONUSERBASE",
    "PYTHONSTARTUP",
    "PYTHONINSPECT",
    "PYTHONBREAKPOINT",
)


# Every ansible-core setting that adds a plugin, module or role search directory (ansible/config/base.yml).
PRIVATE_PATH_KEYS = (
    "action_plugins",
    "become_plugins",
    "cache_plugins",
    "callback_plugins",
    "cliconf_plugins",
    "connection_plugins",
    "doc_fragment_plugins",
    "filter_plugins",
    "httpapi_plugins",
    "inventory_plugins",
    "lookup_plugins",
    "netconf_plugins",
    "strategy_plugins",
    "terminal_plugins",
    "test_plugins",
    "vars_plugins",
    "library",
    "module_utils",
    "roles_path",
)


def controlled_gate_env(scratch: Path, base: Mapping[str, str] | None = None) -> dict[str, str]:
    """Child environment for non-live gates, so inherited settings cannot reach a cluster.

    Removed: every GIT_* variable (GIT_CONFIG_*, GIT_DIR, GIT_EXEC_PATH ...), KUBECONFIG, KUBERNETES_*, K8S_AUTH_*, OC_*, ACM_*, E2E_*, PYTEST_*, HYPOTHESIS_*, PYTHONPATH, PYTHONHOME, PYTHONUSERBASE,
    PYTHONSTARTUP, PYTHONINSPECT, PYTHONBREAKPOINT and every ANSIBLE_* variable. ANSIBLE_* can load
    code or inventory (ANSIBLE_INVENTORY script/plugin sources, ANSIBLE_CONFIG, plugin and module paths,
    vault and Galaxy server tokens). Set ANSIBLE_HOME to a private directory, every plugin, module and role
    search path to a private empty directory, and the enabled inventory plugins to ansible.builtin.ini only.
    Set: KUBECONFIG=/dev/null, PYTHONNOUSERSITE=1, ANSIBLE_INVENTORY to a private
    localhost-only file, ANSIBLE_CONFIG to a private empty file. Kept: PATH, HOME, container runtime
    variables, and the collections path, which the gate commands set explicitly.
    """
    env = {k: v for k, v in (os.environ if base is None else base).items() if not k.startswith(CLUSTER_ENV_PREFIXES)}
    inventory = scratch / "inventory.ini"
    inventory.write_text("localhost ansible_connection=local\n", encoding="utf-8")
    empty = scratch / "empty-plugins"
    empty.mkdir(exist_ok=True)
    ansible_home = scratch / "ansible-home"
    ansible_home.mkdir(exist_ok=True)
    defaults = "".join(f"{key} = {empty}\n" for key in PRIVATE_PATH_KEYS)
    config = scratch / "ansible.cfg"
    config.write_text(
        f"[defaults]\n{defaults}[inventory]\nenable_plugins = ansible.builtin.ini\n",
        encoding="utf-8",
    )
    env.update(
        {
            "KUBECONFIG": "/dev/null",
            "PYTHONNOUSERSITE": "1",
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": "/dev/null",
            "GIT_TERMINAL_PROMPT": "0",
            "ANSIBLE_INVENTORY": str(inventory),
            "ANSIBLE_CONFIG": str(config),
            "ANSIBLE_HOME": str(ansible_home),
        }
    )
    return env


def run_static_gates(
    *,
    repo_root: Path,
    output_root: Path,
    streams: tuple[str, ...] = SUPPORTED_STREAMS,
    selected_gate_ids: tuple[str, ...] = (),
    optional_gate_ids: tuple[str, ...] = (),
    metadata_files: tuple[str, ...] = (),
    expected_version: str | None = None,
    profile_name: str | None = None,
    gate_runner: GateRunner | None = None,
    toolchain_probe: ToolchainProbe | None = None,
    run_id: str | None = None,
) -> dict[str, Any]:
    """Run the non-live gate set and return the summary payload (also written to disk)."""
    run_id = run_id or "static-gates-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    # Create only the files this entry point owns; ReleaseArtifacts.create() would add certification-run stubs.
    run_dir = output_root / run_id
    run_dir.mkdir(parents=True, exist_ok=False)
    artifacts = ReleaseArtifacts.bind_existing_run(run_dir)
    artifacts.write_json("redaction.json", copy.deepcopy(REQUIRED_JSON_ARTIFACTS["redaction.json"]))
    gate_artifact_dir = artifacts.run_dir / "static-gates"
    optional = set(optional_gate_ids)

    metadata: dict[str, Any]
    if metadata_files:
        metadata = validate_release_metadata(
            repo_root=repo_root,
            metadata_files=metadata_files,
            expected_version=expected_version,
            profile_hash="non-live",
            matrix_hash="non-live",
        )
    else:
        metadata = {"status": "not_run", "reason": "no profile supplied release metadata files", "files": []}

    results: list[dict[str, Any]] = []
    available_ids: list[str] = []
    with TemporaryDirectory(prefix="acm-release-build-") as build_dir:
        gate_python: dict[str, Any] | None = None
        child_env = controlled_gate_env(Path(build_dir))
        git_before = _git_state(repo_root, child_env)  # before any gate runs
        if gate_runner is None:
            gate_python = probe_gate_python(child_env, repo_root)
            gate_runner = lambda command, artifact_dir: run_gate_command(  # noqa: E731
                command, artifact_dir, rejection_diagnostics=True, env=child_env
            )
        commands = build_default_gate_commands(
            enabled_streams=streams, repo_root=repo_root, build_output_dir=Path(build_dir)
        )
        available_ids = list(dict.fromkeys(command.gate_id for command in commands))
        for command in commands:
            if selected_gate_ids and command.gate_id not in selected_gate_ids:
                continue
            gate = replace(command, required=command.gate_id not in optional)
            try:
                results.append(asdict(gate_runner(gate, gate_artifact_dir)))
            except OSError as exc:
                results.append(_launch_failure(gate, exc))
        ansible_ran = any(item["gate_id"].startswith("collection-") for item in results)
        # Probed inside the scratch directory's lifetime, in the same controlled environment as the gates.
        toolchain = (
            toolchain_probe(repo_root)
            if toolchain_probe is not None
            else probe_toolchain(repo_root, child_env, ansible=ansible_ran)
        )
        if gate_python:
            toolchain = {**toolchain, "gate_python": gate_python}
        git_after = _git_state(repo_root, child_env)

    git = _git_report(git_before, git_after)
    failed_required = [item["gate_id"] for item in results if item["required"] and item["status"] != "passed"]
    failure_reasons = [f"required gate failed: {gate_id}" for gate_id in dict.fromkeys(failed_required)]
    if metadata["status"] == "failed":
        failure_reasons.extend(f"release metadata: {reason}" for reason in metadata.get("failure_reasons", []))
    skipped = [gate_id for gate_id in available_ids if selected_gate_ids and gate_id not in selected_gate_ids]
    unknown = [gate_id for gate_id in selected_gate_ids if gate_id not in available_ids]
    failure_reasons.extend(f"unknown gate id: {gate_id}" for gate_id in unknown)
    warnings = []
    for phase in ("before", "after"):
        if git[phase]["status"] != "ok":
            warnings.append(f"git state unreadable ({phase}): {git[phase]['failure']}")
    if git["gates_dirtied_checkout"]:
        warnings.append("gates changed the checkout: " + ", ".join(git["new_paths_after_gates"]))
    if failure_reasons:
        status = STATUS_FAILED
    elif skipped:
        status = STATUS_PARTIAL
    else:
        status = STATUS_PASSED

    artifacts.write_json(
        "static-gates.json",
        {
            "schema_version": 1,
            "mode": NON_LIVE_MODE,
            "non_live": True,
            "certification_eligible": False,
            "status": status,
            "results": results,
        },
    )
    summary = {
        "schema_version": 1,
        "run_id": run_id,
        "mode": NON_LIVE_MODE,
        "release_mode": NON_LIVE_MODE,
        "non_live": True,
        "certification_eligible": False,
        "notice": NOT_CERTIFICATION_NOTICE,
        "status": status,
        "profile": profile_name,
        "streams": list(streams),
        "gate_set_complete": not skipped and not unknown,
        "selected_gate_ids": list(selected_gate_ids) or available_ids,
        "skipped_gate_ids": skipped,
        "optional_gate_ids": sorted(optional),
        "release_metadata": metadata,
        "git": git,
        "toolchain": toolchain,
        "gates": [
            {key: item[key] for key in ("gate_id", "label", "status", "required", "returncode") if key in item}
            | ({"diagnostics": item["diagnostics"]} if item.get("diagnostics") else {})
            for item in results
        ],
        "warnings": warnings,
        "failure_reasons": failure_reasons,
    }
    artifacts.write_json("summary.json", summary)
    summary["run_dir"] = str(artifacts.run_dir)
    return summary


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run the release static gates without contacting any cluster (non-live, never certification evidence)."
    )
    parser.add_argument("--output-dir", required=True, type=Path, help="directory that receives the run directory")
    parser.add_argument("--repo-root", type=Path, default=Path(__file__).resolve().parents[2])
    parser.add_argument("--stream", action="append", choices=SUPPORTED_STREAMS, help="stream to gate (default: all)")
    parser.add_argument("--gate", action="append", default=[], help="run only this gate id (repeatable)")
    parser.add_argument("--optional-gate", action="append", default=[], help="treat this gate id as optional")
    parser.add_argument("--profile", type=Path, help="optional release profile for metadata files and optional gates")
    parser.add_argument("--list-gates", action="store_true", help="print gate ids for the selected streams and exit")
    return parser


def main(argv: Sequence[str] | None = None, *, gate_runner: GateRunner | None = None) -> int:
    args = _parser().parse_args(argv)
    streams = tuple(args.stream) if args.stream else SUPPORTED_STREAMS
    repo_root = args.repo_root.resolve()
    if args.list_gates:
        for command in build_default_gate_commands(
            enabled_streams=streams, repo_root=repo_root, build_output_dir=Path("-")
        ):
            print(command.gate_id)
        return 0
    optional = tuple(args.optional_gate)
    metadata_files: tuple[str, ...] = ()
    expected_version = None
    profile_name = None
    if args.profile:
        from tests.release.contracts.loader import load_profile

        loaded = load_profile(args.profile)
        profile = loaded.profile
        profile_name = profile.name
        optional = tuple(dict.fromkeys((*profile.baseline.static_gates.optional_gate_ids, *optional)))
        if profile.release is not None:
            metadata_files = profile.release.metadata_files
            expected_version = profile.release.expected_version
    summary = run_static_gates(
        repo_root=repo_root,
        output_root=args.output_dir,
        streams=streams,
        selected_gate_ids=tuple(args.gate),
        optional_gate_ids=optional,
        metadata_files=metadata_files,
        expected_version=expected_version,
        profile_name=profile_name,
        gate_runner=gate_runner,
    )
    print(f"{summary['status']} (non-live, not certification evidence): {summary['run_dir']}")
    for reason in summary["failure_reasons"]:
        print(f"  {reason}", file=sys.stderr)
    return 1 if summary["status"] == STATUS_FAILED else 0


if __name__ == "__main__":
    raise SystemExit(main())
