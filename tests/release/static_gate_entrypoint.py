"""Non-live release static-gate entry point.

Runs release metadata validation (when a profile supplies the files) and the static
gates for the selected streams, then writes a redacted ``static-gates.json`` and a
non-live summary. It never contacts a cluster: this module must not import the live
orchestrator, the Kubernetes client, or the discovery code, and it makes no ``oc`` or
``kubectl`` call. Its output is never certification evidence.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from collections.abc import Callable, Sequence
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
from tests.release.reporting.artifacts import ReleaseArtifacts

NON_LIVE_MODE = "non_live_static_gates"
STATUS_PASSED = "non_live_passed"
STATUS_PARTIAL = "non_live_partial"
STATUS_FAILED = "non_live_failed"
SUPPORTED_STREAMS = ("python", "ansible")
NOT_CERTIFICATION_NOTICE = (
    "Non-live static-gate evidence. Not live certification evidence and never certification eligible."
)

GateRunner = Callable[[GateCommand, Path], Any]
ToolchainProbe = Callable[[Path], dict[str, Any]]


def _run_probe(argv: list[str], env: dict[str, str] | None = None) -> str | None:
    try:
        completed = subprocess.run(argv, text=True, capture_output=True, check=False, timeout=60, env=env)
    except (OSError, subprocess.SubprocessError):
        return None
    if completed.returncode != 0:
        return None
    return (completed.stdout or "").strip() or None


def probe_toolchain(repo_root: Path) -> dict[str, Any]:
    """Record the resolved Python, ansible-core and kubernetes.core versions (read-only, no cluster)."""
    search_path = os.pathsep.join((str(repo_root), str(Path.home() / ".ansible/collections")))
    env = {**os.environ, "ANSIBLE_COLLECTIONS_PATH": search_path}
    ansible_first = (_run_probe(["ansible", "--version"], env) or "").splitlines()
    ansible_core = None
    if ansible_first:
        match = re.search(r"core\s+(\S+?)\]?\s*$", ansible_first[0]) or re.search(
            r"(\d+\.\d+\.\d+\S*)", ansible_first[0]
        )
        ansible_core = match.group(1).rstrip("]") if match else ansible_first[0]
    kubernetes_core = None
    listing = _run_probe(["ansible-galaxy", "collection", "list", "kubernetes.core", "--format", "json"], env)
    if listing:
        try:
            for collections in json.loads(listing).values():
                if "kubernetes.core" in collections:
                    kubernetes_core = collections["kubernetes.core"].get("version")
                    break
        except (ValueError, AttributeError):
            kubernetes_core = None
    return {
        "python": sys.version.split()[0],
        "python_executable": sys.executable,
        "ansible_core": ansible_core,
        "kubernetes_core": kubernetes_core,
        "collections_path": search_path,
    }


def _git_state(repo_root: Path) -> dict[str, Any]:
    state: dict[str, Any] = {"commit": None, "dirty": None}
    commit = _run_probe(["git", "-C", str(repo_root), "rev-parse", "HEAD"])
    if commit:
        state["commit"] = commit
        state["dirty"] = bool(_run_probe(["git", "-C", str(repo_root), "status", "--porcelain"]))
    return state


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
    gate_runner: GateRunner = run_gate_command,
    toolchain_probe: ToolchainProbe = probe_toolchain,
    run_id: str | None = None,
) -> dict[str, Any]:
    """Run the non-live gate set and return the summary payload (also written to disk)."""
    run_id = run_id or "static-gates-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    artifacts = ReleaseArtifacts.create(root=output_root, run_id=run_id)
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
        commands = build_default_gate_commands(
            enabled_streams=streams, repo_root=repo_root, build_output_dir=Path(build_dir)
        )
        available_ids = list(dict.fromkeys(command.gate_id for command in commands))
        for command in commands:
            if selected_gate_ids and command.gate_id not in selected_gate_ids:
                continue
            gate = replace(command, required=command.gate_id not in optional)
            results.append(asdict(gate_runner(gate, gate_artifact_dir)))

    failed_required = [item["gate_id"] for item in results if item["required"] and item["status"] != "passed"]
    failure_reasons = [f"required gate failed: {gate_id}" for gate_id in dict.fromkeys(failed_required)]
    if metadata["status"] == "failed":
        failure_reasons.extend(f"release metadata: {reason}" for reason in metadata.get("failure_reasons", []))
    skipped = [gate_id for gate_id in available_ids if selected_gate_ids and gate_id not in selected_gate_ids]
    unknown = [gate_id for gate_id in selected_gate_ids if gate_id not in available_ids]
    failure_reasons.extend(f"unknown gate id: {gate_id}" for gate_id in unknown)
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
        "git": _git_state(repo_root),
        "toolchain": toolchain_probe(repo_root),
        "gates": [
            {key: item[key] for key in ("gate_id", "label", "status", "required", "returncode") if key in item}
            | ({"diagnostics": item["diagnostics"]} if item.get("diagnostics") else {})
            for item in results
        ],
        "warnings": [],
        "failure_reasons": failure_reasons,
    }
    artifacts.write_json("summary.json", summary)
    artifacts.write_json(
        "manifest.json",
        {
            k: summary[k]
            for k in ("schema_version", "run_id", "mode", "non_live", "certification_eligible", "status", "git")
        },
    )
    (artifacts.run_dir / "release-report.md").write_text(
        f"# Non-live static gate report\n\n{NOT_CERTIFICATION_NOTICE}\n\nStatus: {status}\n", encoding="utf-8"
    )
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
    runner = gate_runner or (
        lambda command, artifact_dir: run_gate_command(command, artifact_dir, rejection_diagnostics=True)
    )
    summary = run_static_gates(
        repo_root=repo_root,
        output_root=args.output_dir,
        streams=streams,
        selected_gate_ids=tuple(args.gate),
        optional_gate_ids=optional,
        metadata_files=metadata_files,
        expected_version=expected_version,
        profile_name=profile_name,
        gate_runner=runner,
    )
    print(f"{summary['status']} (non-live, not certification evidence): {summary['run_dir']}")
    for reason in summary["failure_reasons"]:
        print(f"  {reason}", file=sys.stderr)
    return 1 if summary["status"] == STATUS_FAILED else 0


if __name__ == "__main__":
    raise SystemExit(main())
