"""Helpers for fixture-driven preflight integration tests."""

from __future__ import annotations

import json
import os
import subprocess
from dataclasses import dataclass
from pathlib import Path

import pytest
import yaml

from ansible_collections.tomazb.acm_switchover.tests.conftest import (
    _ansible_env,
    _fail_ansible_playbook_timeout,
    _materialize_fixture_kubeconfigs,
    _merge_test_vars,
    _seed_fixture_defaults,
    internal_inventory,
)
from ansible_collections.tomazb.acm_switchover.tests.integration.argocd_fake_api import (
    FakeArgoCDHub,
    write_kubeconfig,
)
from ansible_collections.tomazb.acm_switchover.tests.integration.preflight_fake_api import (
    take_preflight_inventory,
)
from ansible_collections.tomazb.acm_switchover.tests.integration.uid_guarded_delete_fake_api import (
    FakeGuardedDeleteAPI,
    mco_object,
)

_COLLECTION = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="session")
def installed_collection(tmp_path_factory) -> Path:
    """The collections path of a private install of the built archive (#517).

    For tests that must prove a behaviour of the packaged collection, not of the checkout.
    """
    root = tmp_path_factory.mktemp("archive")
    # A checkout that ansible-galaxy can see makes the install a silent "already installed" no-op.
    env = {key: value for key, value in os.environ.items() if key != "PYTHONPATH"}
    env.update(ANSIBLE_NOCOLOR="1", ANSIBLE_COLLECTIONS_PATH=str(root), ANSIBLE_COLLECTIONS_SCAN_SYS_PATH="False")

    def galaxy(*arguments):
        completed = subprocess.run(
            ["ansible-galaxy", "collection", *arguments],
            capture_output=True,
            text=True,
            check=False,
            cwd=root,
            env=env,
            timeout=300,
        )
        assert completed.returncode == 0, completed.stdout + completed.stderr

    galaxy("build", str(_COLLECTION), "--output-path", str(root / "dist"))
    (archive,) = (root / "dist").glob("tomazb-acm_switchover-*.tar.gz")
    galaxy("install", str(archive), "-p", str(root), "--no-deps", "--force")
    installed = root / "ansible_collections/tomazb/acm_switchover"
    assert (installed / "MANIFEST.json").is_file() and not (installed / "tests").exists()
    return root


@dataclass(frozen=True)
class DistinctHubPlaybookRun:
    """Captured shipped-playbook result and fake Kubernetes request evidence."""

    completed: subprocess.CompletedProcess[str]
    report: dict
    preflight_report: dict
    checkpoint: dict
    checkpoint_before: bytes | None
    checkpoint_after: bytes | None
    primary_requests: list[dict[str, str]]
    secondary_requests: list[dict[str, str]]
    primary_patches: list[dict]
    secondary_patches: list[dict]
    checkpoint_mode_before: int | None = None
    checkpoint_mode_after: int | None = None
    checkpoint_path: str = ""
    # (st_ino, st_mtime_ns): an unchanged pair means the file was neither replaced nor rewritten.
    checkpoint_stat_before: tuple[int, int] | None = None
    checkpoint_stat_after: tuple[int, int] | None = None


def _identity_stat(path: Path) -> tuple[int, int] | None:
    if not path.exists():
        return None
    stat = path.stat()
    return (stat.st_ino, stat.st_mtime_ns)


def _find_repo_root() -> Path:
    """Walk upward from this file to find the repository root (contains .git)."""
    current = Path(__file__).resolve().parent
    while current != current.parent:
        if (current / ".git").exists():
            return current
        current = current.parent
    raise RuntimeError("Could not find repository root from %s" % Path(__file__))


def _materialize_report_dir(report_dir: str, tmp_path: Path) -> Path:
    materialized = Path(report_dir.replace("__TMP_PATH__", str(tmp_path)))
    if "__TMP_PATH__" not in report_dir and not materialized.is_absolute():
        return tmp_path / materialized
    return materialized


def _write_preflight_fixture_kubeconfig(kubeconfig_path: Path, context: str, server: str) -> None:
    kubeconfig_path.parent.mkdir(parents=True, exist_ok=True)
    cluster_name = f"{context}-cluster"
    user_name = f"{context}-user"
    kubeconfig_path.write_text(
        yaml.safe_dump(
            {
                "apiVersion": "v1",
                "kind": "Config",
                "clusters": [
                    {
                        "name": cluster_name,
                        "cluster": {
                            "server": server,
                            "insecure-skip-tls-verify": True,
                        },
                    }
                ],
                "contexts": [
                    {
                        "name": context,
                        "context": {
                            "cluster": cluster_name,
                            "user": user_name,
                        },
                    }
                ],
                "current-context": context,
                "users": [
                    {
                        "name": user_name,
                        "user": {
                            "username": "fixture",
                            "password": "fixture",
                        },
                    }
                ],
            },
            sort_keys=False,
        ),
        encoding="utf-8",
    )


def _materialize_preflight_fixture_kubeconfigs(vars_payload: dict, tmp_path: Path) -> None:
    test_overrides = vars_payload.get("acm_switchover_test_overrides")
    if not isinstance(test_overrides, dict) or not (
        "fixture_kubeconfig_server" in test_overrides or "fixture_kubeconfig_servers" in test_overrides
    ):
        _materialize_fixture_kubeconfigs(vars_payload, tmp_path)
        return

    hubs = vars_payload.get("acm_switchover_hubs")
    if not isinstance(hubs, dict):
        return

    kubeconfig_dir = tmp_path / "kubeconfigs"
    common_server = test_overrides.get("fixture_kubeconfig_server")
    hub_servers = test_overrides.get("fixture_kubeconfig_servers")
    if not isinstance(hub_servers, dict):
        hub_servers = {}
    for hub_name in ("primary", "secondary"):
        hub = hubs.get(hub_name)
        if not isinstance(hub, dict) or not hub.get("kubeconfig"):
            continue
        kubeconfig_server = hub_servers.get(hub_name, common_server)
        if not kubeconfig_server:
            continue
        context = str(hub.get("context") or f"{hub_name}-hub")
        kubeconfig_path = kubeconfig_dir / f"{hub_name}.kubeconfig"
        _write_preflight_fixture_kubeconfig(
            kubeconfig_path,
            context,
            str(kubeconfig_server),
        )
        hub["kubeconfig"] = str(kubeconfig_path)


def _prepare_execution_vars(vars_payload: dict, tmp_path: Path) -> Path:
    execution = vars_payload.setdefault("acm_switchover_execution", {})
    report_dir = execution.get("report_dir")
    if report_dir:
        effective_report_dir = _materialize_report_dir(str(report_dir), tmp_path)
        execution["report_dir"] = str(effective_report_dir)
    else:
        effective_report_dir = tmp_path / "artifacts"
        execution["report_dir"] = str(effective_report_dir)
    _materialize_preflight_fixture_kubeconfigs(vars_payload, tmp_path)
    return effective_report_dir


@pytest.fixture
def run_preflight_fixture(tmp_path):
    def _run(
        fixture_name: str,
        overrides: dict | None = None,
        *,
        playbook: str = "preflight",
        discover_backups_on: str | None = None,
        native_check: bool = False,
        omit_execution_mode: bool = False,
        verbosity: int = 0,
    ) -> tuple[subprocess.CompletedProcess[str], dict]:
        repo_root = _find_repo_root()
        fixture_path = (
            repo_root / "ansible_collections/tomazb/acm_switchover/tests/integration/fixtures/preflight" / fixture_name
        )
        vars_payload = yaml.safe_load(fixture_path.read_text()) or {}
        if overrides:
            _merge_test_vars(vars_payload, overrides)
        _seed_fixture_defaults(vars_payload)
        if omit_execution_mode:
            vars_payload["acm_switchover_execution"].pop("mode", None)
        if discover_backups_on:
            # A registered Backup inventory must be writable by Ansible during the test.
            vars_payload.pop(f"acm_{discover_backups_on}_backups_info", None)
        if playbook == "restore_only":
            # Let the shipped playbook set its own operation flags.
            vars_payload.pop("acm_switchover_operation", None)
        report_dir = _prepare_execution_vars(vars_payload, tmp_path)

        vars_file = tmp_path / "vars.yml"
        vars_file.write_text(yaml.safe_dump(vars_payload, sort_keys=False))

        env = _ansible_env(repo_root, tmp_path)

        completed = subprocess.run(
            [
                "ansible-playbook",
                f"ansible_collections/tomazb/acm_switchover/playbooks/{playbook}.yml",
                "-i",
                "ansible_collections/tomazb/acm_switchover/examples/inventory.yml",
                "-e",
                f"@{vars_file}",
                *(["--check"] if native_check else []),
                *(["-" + "v" * verbosity] if verbosity else []),
            ],
            cwd=repo_root,
            capture_output=True,
            text=True,
            check=False,
            env=env,
            timeout=300,
        )

        report_path = report_dir / "preflight-report.json"
        report = json.loads(report_path.read_text()) if report_path.exists() else {}
        return completed, report

    return _run


# A sitecustomize that fails the checkpoint directory fsync once the Argo CD re-pause marker
# is in the replaced file: the write is visible but its durability unacknowledged.
_FSYNC_FAULT_PATH = Path(__file__).resolve().parent / "fsync_fault"


@pytest.fixture
def run_distinct_hub_playbook(tmp_path):
    def _run(
        *,
        primary_uid: str = "LIVE-PRIMARY",
        secondary_uid: str = "LIVE-SECONDARY",
        primary_context: str = "primary-hub",
        secondary_context: str = "secondary-hub",
        primary_kubeconfig_name: str = "primary.kubeconfig",
        secondary_kubeconfig_name: str = "secondary.kubeconfig",
        primary_identity_status: int = 200,
        secondary_identity_status: int = 200,
        primary_identity_body: dict | None = None,
        secondary_identity_body: dict | None = None,
        primary_applications: list[dict] | None = None,
        secondary_applications: list[dict] | None = None,
        secondary_denied_get_paths: tuple[str, ...] = (),
        mode: str = "execute",
        omit_execution_mode: bool = False,
        checkpoint_enabled: bool = True,
        checkpoint_record: dict | None = None,
        variables: dict | None = None,
        internal_vars: dict | None = None,
        native_check: bool = False,
        secondary_patch_failure_status: int | None = None,
        primary_patch_failure_status: int | None = None,
        checkpoint_dir_read_only: bool = False,
        restore_only: bool = False,
        mode_text: str | None = None,
        execution_text: str | None = None,
        playbook: str | None = None,
        fail_directory_fsync_after_marker: bool = False,
        checkpoint_report_alias: str = "",
        cli_args: tuple[str, ...] = (),
        env_update: dict[str, str] | None = None,
    ) -> DistinctHubPlaybookRun:
        repo_root = _find_repo_root()
        primary = FakeArgoCDHub(
            cluster_uid=primary_uid,
            applications=list(primary_applications or []),
            kube_system_status=primary_identity_status,
            kube_system_body=primary_identity_body,
            patch_failure_status=primary_patch_failure_status,
        )
        secondary = FakeArgoCDHub(
            cluster_uid=secondary_uid,
            applications=list(secondary_applications or []),
            kube_system_status=secondary_identity_status,
            kube_system_body=secondary_identity_body,
            patch_failure_status=secondary_patch_failure_status,
        )
        try:
            secondary.preflight_denials.update(secondary_denied_get_paths)
            primary_kubeconfig = tmp_path / primary_kubeconfig_name
            secondary_kubeconfig = tmp_path / secondary_kubeconfig_name
            kubeconfig_credentials = {
                "token": "ssa01-secret-token-TK72",
                "username": "fixture",
                "password": "ssa01-secret-credential-CR77",
            }
            write_kubeconfig(
                primary_kubeconfig,
                context=primary_context,
                server=primary.url,
                **kubeconfig_credentials,
            )
            write_kubeconfig(
                secondary_kubeconfig,
                context=secondary_context,
                server=secondary.url,
                **kubeconfig_credentials,
            )

            fixture_path = (
                repo_root
                / "ansible_collections/tomazb/acm_switchover/tests/integration/fixtures/switchover"
                / "passive_activation_success.yml"
            )
            vars_payload = yaml.safe_load(fixture_path.read_text(encoding="utf-8")) or {}
            vars_payload["acm_switchover_hubs"] = {
                "primary": (
                    {"context": "", "kubeconfig": ""}
                    if restore_only
                    else {"context": primary_context, "kubeconfig": str(primary_kubeconfig)}
                ),
                "secondary": {
                    "context": secondary_context,
                    "kubeconfig": str(secondary_kubeconfig),
                },
            }
            if restore_only:
                # Extra vars outrank the playbook's pinned flags, so the run supplies them itself.
                # The fixture's operation is complete (#630); only the restore-only flags change.
                vars_payload["acm_switchover_operation"].update(
                    {
                        "restore_only": True,
                        "method": "full",
                        "old_hub_action": "none",
                        "activation_method": "patch",
                    }
                )
            report_dir = tmp_path / "identity-barrier-artifacts"
            checkpoint_store = tmp_path / "checkpoint-store" if checkpoint_dir_read_only else tmp_path
            checkpoint_store.mkdir(exist_ok=True)
            checkpoint_path = checkpoint_store / "identity-barrier-checkpoint.json"
            if checkpoint_report_alias:
                # #683: the checkpoint is the very file one of the run's reports would be written to.
                report_dir.mkdir(parents=True, exist_ok=True)
                checkpoint_path = report_dir / checkpoint_report_alias
            # Keep the fixture's complete execution dictionary (#630) and set only what this run needs.
            vars_payload["acm_switchover_execution"].update(
                {"run_id": "identity-barrier-run", "report_dir": str(report_dir), "mode": mode}
            )
            if variables:
                _merge_test_vars(vars_payload, variables)
            if omit_execution_mode:
                vars_payload["acm_switchover_execution"].pop("mode", None)
            else:
                vars_payload["acm_switchover_execution"]["mode"] = mode
            vars_payload["acm_switchover_execution"]["report_dir"] = str(report_dir)
            vars_payload["acm_switchover_execution"]["checkpoint"].update(
                {
                    "enabled": checkpoint_enabled,
                    "backend": "file",
                    "path": str(checkpoint_path),
                }
            )
            _seed_fixture_defaults(vars_payload)
            inv_vars = dict(internal_vars or {})
            if "acm_switchover_hubs" in inv_vars:  # templated hubs belong in inventory; #515 refuses them in -e
                vars_payload.pop("acm_switchover_hubs", None)
            if mode_text is not None:  # after the defaults, which depend on the mode
                vars_payload["run_mode"] = mode
                vars_payload["acm_switchover_execution"]["mode"] = mode_text
            if execution_text is not None:  # one template for the whole mapping (in inventory; #515 refuses it in -e)
                inv_vars["supplied_execution"] = vars_payload.pop("acm_switchover_execution")
                inv_vars["acm_switchover_execution"] = execution_text
                if "run_mode" in vars_payload:
                    inv_vars["run_mode"] = vars_payload.pop("run_mode")

            if checkpoint_record is not None:
                checkpoint_path.write_text(
                    json.dumps(checkpoint_record, indent=2),
                    encoding="utf-8",
                )
                checkpoint_path.chmod(0o600)
            checkpoint_before = checkpoint_path.read_bytes() if checkpoint_path.exists() else None
            checkpoint_mode_before = checkpoint_path.stat().st_mode & 0o777 if checkpoint_path.exists() else None
            checkpoint_stat_before = _identity_stat(checkpoint_path)
            retained = json.loads(checkpoint_before) if checkpoint_before else {}
            if (omit_execution_mode or mode == "execute") and "preflight" not in retained.get("completed_phases", []):
                primary.preflight_inventory = take_preflight_inventory(vars_payload, "primary")
                secondary.preflight_inventory = take_preflight_inventory(vars_payload, "secondary")
            else:
                # Past preflight, primary_prep and the restore-only pause still read each hub's
                # MultiClusterHubs live to decide its controller contract (#418).
                primary.multiclusterhubs = (vars_payload.get("acm_primary_mch_info") or {}).get("resources", [])
                secondary.multiclusterhubs = (vars_payload.get("acm_secondary_mch_info") or {}).get("resources", [])

            vars_file = tmp_path / "identity-barrier-vars.yml"
            vars_file.write_text(
                yaml.safe_dump(vars_payload, sort_keys=False),
                encoding="utf-8",
            )
            playbook_name = playbook or ("restore_only.yml" if restore_only else "switchover.yml")
            command = [
                "ansible-playbook",
                f"ansible_collections/tomazb/acm_switchover/playbooks/{playbook_name}",
                "-i",
                "ansible_collections/tomazb/acm_switchover/examples/inventory.yml",
                *internal_inventory(tmp_path, inv_vars),
                "-e",
                f"@{vars_file}",
            ]
            if native_check:
                command.append("--check")
            command.extend(cli_args)
            if checkpoint_dir_read_only:
                # Every checkpoint write fails; reads still succeed.
                checkpoint_store.chmod(0o555)
            try:
                env = _ansible_env(repo_root, tmp_path)
                env.update(env_update or {})
                if fail_directory_fsync_after_marker:
                    # First on the path: it chains to the compatibility sitecustomize it shadows.
                    env["PYTHONPATH"] = f"{_FSYNC_FAULT_PATH}:{env['PYTHONPATH']}"
                    env["ACM_TEST_FAIL_DIRECTORY_FSYNC_AFTER_MARKER"] = str(checkpoint_path)
                completed = subprocess.run(
                    command,
                    cwd=repo_root,
                    capture_output=True,
                    text=True,
                    check=False,
                    env=env,
                    timeout=300,
                )
            except subprocess.TimeoutExpired as exc:
                _fail_ansible_playbook_timeout(exc, 300)
            finally:
                if checkpoint_dir_read_only:
                    checkpoint_store.chmod(0o755)

            report_path = report_dir / ("restore-only-report.json" if restore_only else "switchover-report.json")
            report = json.loads(report_path.read_text(encoding="utf-8")) if report_path.exists() else {}
            preflight_report_path = report_dir / "preflight-report.json"
            preflight_report = (
                json.loads(preflight_report_path.read_text(encoding="utf-8")) if preflight_report_path.exists() else {}
            )
            checkpoint_after = checkpoint_path.read_bytes() if checkpoint_path.exists() else None
            checkpoint_mode_after = checkpoint_path.stat().st_mode & 0o777 if checkpoint_path.exists() else None
            checkpoint_stat_after = _identity_stat(checkpoint_path)
            checkpoint = json.loads(checkpoint_after) if checkpoint_after is not None else {}
            return DistinctHubPlaybookRun(
                completed=completed,
                report=report,
                preflight_report=preflight_report,
                checkpoint=checkpoint,
                checkpoint_before=checkpoint_before,
                checkpoint_after=checkpoint_after,
                primary_requests=primary.requests,
                secondary_requests=secondary.requests,
                primary_patches=list(primary.patches),
                secondary_patches=list(secondary.patches),
                checkpoint_mode_before=checkpoint_mode_before,
                checkpoint_mode_after=checkpoint_mode_after,
                checkpoint_path=str(checkpoint_path),
                checkpoint_stat_before=checkpoint_stat_before,
                checkpoint_stat_after=checkpoint_stat_after,
            )
        finally:
            primary.close()
            secondary.close()

    return _run


@pytest.fixture
def run_argocd_discovery_fixture(tmp_path):
    def _run(
        *,
        server: str | None = None,
        advisory: bool = False,
        mock_apps: list[dict] | None = None,
        check_mode: bool = False,
    ) -> subprocess.CompletedProcess[str]:
        repo_root = _find_repo_root()
        hubs = {
            "primary": {
                "context": "primary-hub",
                "kubeconfig": "",
            },
            "secondary": {
                "context": "secondary-hub",
                "kubeconfig": "",
            },
        }
        if server:
            kubeconfig_path = tmp_path / "argocd-discovery.kubeconfig"
            _write_preflight_fixture_kubeconfig(kubeconfig_path, "primary-hub", server)
            hubs["primary"]["kubeconfig"] = str(kubeconfig_path)

        vars_payload = {
            "acm_switchover_hubs": hubs,
            "acm_switchover_argocd": {"mode": "discover"},
            "acm_switchover_argocd_mode_override": "discover",
            "acm_switchover_argocd_advisory": advisory,
            "_argocd_discover_hub": "primary",
        }
        if mock_apps is not None:
            vars_payload["acm_switchover_argocd_mock_apps"] = mock_apps
            # #517: the mock Application list is a preview fixture; execute refuses it.
            vars_payload["acm_switchover_execution"] = {"mode": "validate"}

        # #517: reserved internal names are play variables here, never extra vars.
        playbook_path = tmp_path / "argocd-discovery.yml"
        playbook_path.write_text(
            yaml.safe_dump(
                [
                    {
                        "hosts": "localhost",
                        "connection": "local",
                        "gather_facts": False,
                        "vars": vars_payload,
                        "tasks": [
                            {
                                "name": "Run Argo CD discovery task path",
                                "ansible.builtin.include_role": {
                                    "name": "tomazb.acm_switchover.argocd_manage",
                                    "tasks_from": "discover",
                                },
                            },
                            {
                                "name": "Publish safe discovery result",
                                "ansible.builtin.debug": {
                                    "msg": (
                                        "DISCOVERY_STATUS="
                                        "{{ acm_switchover_argocd_discovery_status.status }} "
                                        "COUNT={{ acm_switchover_argocd_acm_apps | length }}"
                                    )
                                },
                            },
                        ],
                    }
                ],
                sort_keys=False,
            )
        )

        command = [
            "ansible-playbook",
            str(playbook_path),
            "-i",
            "ansible_collections/tomazb/acm_switchover/examples/inventory.yml",
        ]
        if check_mode:
            command.append("--check")
        return subprocess.run(
            command,
            cwd=repo_root,
            capture_output=True,
            text=True,
            check=False,
            env=_ansible_env(repo_root, tmp_path),
            timeout=300,
        )

    return _run


_PAUSED_BY = "acm-switchover.argoproj.io/paused-by"


def _live_application(app: dict) -> dict:
    """A fixture Application as the API serves it (the mock list omits server fields)."""
    served = json.loads(json.dumps(app))
    served.setdefault("apiVersion", "argoproj.io/v1alpha1")
    served.setdefault("kind", "Application")
    served["metadata"].setdefault("resourceVersion", "1")
    served["metadata"].setdefault("annotations", {})
    served.setdefault("spec", {}).setdefault("syncPolicy", {})
    return served


def _fixture_run_id(pause_apps: list[dict], resume_apps: list[dict]) -> str | None:
    """The run ID the resume Applications were paused under for the Applications this run pauses."""
    automated = {
        (app["metadata"]["namespace"], app["metadata"]["name"])
        for app in pause_apps
        if ((app.get("spec") or {}).get("syncPolicy") or {}).get("automated")
    }
    run_ids = {
        ((app["metadata"].get("annotations") or {}).get(_PAUSED_BY))
        for app in resume_apps
        if (app["metadata"]["namespace"], app["metadata"]["name"]) in automated
    } - {None}
    assert len(run_ids) <= 1, run_ids
    return next(iter(run_ids), None)


@pytest.fixture
def run_argocd_fixture(tmp_path):
    """Run playbooks/argocd_manage_test.yml with a fixture's variables as play variables.

    #517: reserved internal names are refused as extra vars, and the mock Application list is
    a preview-only fixture. Previews keep it; an execute run serves the same Applications
    from a stateful fake API on each hub instead (pause on primary, resume on secondary),
    unless ``mock_in_execute`` asks for the refused combination itself.
    """
    hubs: list[FakeArgoCDHub] = []

    def _run(
        fixture_name: str,
        overrides: dict | None = None,
        *,
        mock_in_execute: bool = False,
        native_check: bool = False,
    ) -> tuple[subprocess.CompletedProcess[str], dict]:
        repo_root = _find_repo_root()
        fixture_path = (
            repo_root / "ansible_collections/tomazb/acm_switchover/tests/integration/fixtures/argocd" / fixture_name
        )
        vars_payload = yaml.safe_load(fixture_path.read_text()) or {}
        if overrides:
            _merge_test_vars(vars_payload, overrides)
        # The examples inventory pins acm_switchover_execution.mode to execute.
        mode = (vars_payload.get("acm_switchover_execution") or {}).get("mode", "execute")
        if mode == "execute" and not mock_in_execute:
            pause_apps = vars_payload.pop("acm_switchover_argocd_mock_apps", [])
            resume_apps = vars_payload.pop("acm_switchover_argocd_mock_apps_for_resume", pause_apps)
            primary = FakeArgoCDHub(
                cluster_uid="primary-uid", applications=[_live_application(app) for app in pause_apps]
            )
            hubs.append(primary)
            secondary = FakeArgoCDHub(
                cluster_uid="secondary-uid", applications=[_live_application(app) for app in resume_apps]
            )
            hubs.append(secondary)
            served = {}
            for role, hub in (("primary", primary), ("secondary", secondary)):
                kubeconfig = tmp_path / f"{role}.kubeconfig"
                write_kubeconfig(kubeconfig, context=f"{role}-hub", server=hub.url)
                served[role] = {"kubeconfig": str(kubeconfig), "context": f"{role}-hub"}
            vars_payload["acm_switchover_hubs"] = served
            run_id = _fixture_run_id(pause_apps, resume_apps)
            if run_id is not None and not (vars_payload.get("acm_switchover_argocd") or {}).get("run_id"):
                vars_payload.setdefault("acm_switchover_argocd", {})["run_id"] = run_id

        playbook_path = tmp_path / "argocd-manage-test.yml"
        playbook_path.write_text(
            yaml.safe_dump(
                [
                    {
                        "ansible.builtin.import_playbook": str(
                            repo_root / "ansible_collections/tomazb/acm_switchover/playbooks/argocd_manage_test.yml"
                        ),
                        "vars": vars_payload,
                    }
                ],
                sort_keys=False,
            )
        )
        summary_path = tmp_path / "summary.json"
        completed = subprocess.run(
            [
                "ansible-playbook",
                str(playbook_path),
                "-i",
                "ansible_collections/tomazb/acm_switchover/examples/inventory.yml",
                "-e",
                f"summary_path={summary_path}",
                *(["--check"] if native_check else []),
            ],
            cwd=repo_root,
            capture_output=True,
            text=True,
            check=False,
            env=_ansible_env(repo_root, tmp_path),
            timeout=300,
        )

        summary = json.loads(summary_path.read_text()) if summary_path.exists() else {}
        return completed, summary

    try:
        yield _run
    finally:
        for hub in hubs:
            hub.close()


@pytest.fixture
def run_argocd_scoped_validation(tmp_path):
    def _run(*, query, namespaces) -> subprocess.CompletedProcess[str]:
        repo_root = _find_repo_root()
        # #517: the injected internal results are play variables, never extra vars.
        playbook_path = tmp_path / "argocd-scoped-validation.yml"
        playbook_path.write_text(
            yaml.safe_dump(
                [
                    {
                        "ansible.builtin.import_playbook": str(
                            repo_root
                            / "ansible_collections/tomazb/acm_switchover/tests/integration/playbooks"
                            / "argocd_scoped_validation.yml"
                        ),
                        "vars": {
                            "_argocd_scoped_live_query": query,
                            "_argocd_trusted_discovery_namespaces": namespaces,
                        },
                    }
                ],
                sort_keys=False,
            ),
            encoding="utf-8",
        )

        return subprocess.run(
            [
                "ansible-playbook",
                str(playbook_path),
                "-i",
                "ansible_collections/tomazb/acm_switchover/examples/inventory.yml",
            ],
            cwd=repo_root,
            capture_output=True,
            text=True,
            check=False,
            env=_ansible_env(repo_root, tmp_path),
            timeout=300,
        )

    return _run


@pytest.fixture
def run_noncore_fixture(tmp_path):
    def _run(fixture_name: str, playbook_name: str) -> tuple[subprocess.CompletedProcess[str], dict]:
        repo_root = _find_repo_root()
        fixture_path = (
            repo_root / "ansible_collections/tomazb/acm_switchover/tests/integration/fixtures/noncore" / fixture_name
        )
        vars_payload = yaml.safe_load(fixture_path.read_text()) or {}

        mco_api = None
        if fixture_name == "decommission_dry_run.yml":
            mco_api = FakeGuardedDeleteAPI(
                mco_object("fixture-mco-uid"),
                served_empty_lists=[
                    {
                        "group": "cluster.open-cluster-management.io",
                        "version": "v1",
                        "plural": "managedclusters",
                        "kind": "ManagedCluster",
                    },
                    {
                        "group": "hive.openshift.io",
                        "version": "v1",
                        "plural": "clusterdeployments",
                        "kind": "ClusterDeployment",
                    },
                    # E6: a dry run performs the same strict MultiClusterHub discovery an
                    # execute run does, so the fixture hub must positively serve the kind
                    # with an empty inventory instead of leaving it unverifiable.
                    {
                        "group": "operator.open-cluster-management.io",
                        "version": "v1",
                        "plural": "multiclusterhubs",
                        "kind": "MultiClusterHub",
                        "namespaced": True,
                        "namespace": "open-cluster-management",
                    },
                ],
            )

        # The `try` starts the instant the fake server is listening, so a failure in the
        # remaining setup -- a missing hub key, an unwritable kubeconfig, a YAML dump
        # error -- still closes it instead of leaking a bound socket and its thread for
        # the rest of the session.
        try:
            if mco_api is not None:
                primary = vars_payload["acm_switchover_hubs"]["primary"]
                kubeconfig_path = tmp_path / "decommission-primary.kubeconfig"
                write_kubeconfig(
                    kubeconfig_path,
                    context=primary["context"],
                    server=mco_api.url,
                    token="fixture-token",
                )
                primary["kubeconfig"] = str(kubeconfig_path)

            vars_file = tmp_path / "vars.yml"
            vars_file.write_text(yaml.safe_dump(vars_payload, sort_keys=False))

            env = _ansible_env(repo_root, tmp_path)

            summary_path = tmp_path / "summary.json"

            completed = subprocess.run(
                [
                    "ansible-playbook",
                    f"ansible_collections/tomazb/acm_switchover/playbooks/{playbook_name}.yml",
                    "-i",
                    "ansible_collections/tomazb/acm_switchover/examples/inventory.yml",
                    "-e",
                    f"@{vars_file}",
                    "-e",
                    f"summary_path={summary_path}",
                ],
                cwd=repo_root,
                capture_output=True,
                text=True,
                check=False,
                env=env,
                timeout=300,
            )
        finally:
            if mco_api is not None:
                mco_api.close()

        summary = json.loads(summary_path.read_text()) if summary_path.exists() else {}
        return completed, summary

    return _run
