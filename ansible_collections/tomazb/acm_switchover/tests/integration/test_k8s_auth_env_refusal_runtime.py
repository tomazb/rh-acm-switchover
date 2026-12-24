# SPDX-License-Identifier: MIT
"""#669 at runtime: K8S_AUTH_* in the module environment is refused before any Kubernetes call.

kubernetes.core takes the API server and credentials from ``K8S_AUTH_*`` in place of the hub
kubeconfig and context, while the collection's UID-guarded deletes and spoke clients use the
kubeconfig. Each run here goes through the real packaged playbooks and roles with complete
settings dictionaries (#630). Two recording HTTP servers stand in for the hubs: the one every
kubeconfig names and the one ``K8S_AUTH_HOST`` names. A refused run must reach neither, write
no checkpoint and no report, and print no variable value.
"""

from __future__ import annotations

import contextlib
import json
import re
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
import yaml

from ansible_collections.tomazb.acm_switchover.tests.conftest import _ansible_env

REPO_ROOT = Path(__file__).resolve().parents[5]
COLLECTION = REPO_ROOT / "ansible_collections/tomazb/acm_switchover"
CHECK_TASK = "Refuse K8S_AUTH_* connection overrides before any Kubernetes call"
REFUSAL = "Refusing before any Kubernetes request"
SECRET = "sha256~runtime-refusal-token-must-not-print"
# discovery makes no Kubernetes call and is tested on its own below.
PLAYBOOKS = sorted(path.stem for path in (COLLECTION / "playbooks").glob("*.yml") if path.stem != "discovery")
ROLES = sorted(path.parts[-3] for path in COLLECTION.glob("roles/*/tasks/main.yml") if path.parts[-3] != "discovery")
# The documented task files a caller may enter with tasks_from.
TASKS_FROM_ENTRIES = (
    ("preflight", "identity_barrier"),
    ("finalization", "handle_old_hub"),
    ("finalization", "disable_old_hub_observability"),
)
_STATUS = re.compile(r"^(ok|changed|skipping|fatal|failed|included):")


class _RecordingServer(ThreadingHTTPServer):
    """A local HTTP server that keeps the request lines it saw."""

    def __init__(self, handler):
        super().__init__(("127.0.0.1", 0), handler)
        self.requests: list[str] = []


class _RecordingHub(BaseHTTPRequestHandler):
    """Records every request and answers 500, so a request never looks like a usable hub."""

    server: _RecordingServer

    def _record(self):
        self.server.requests.append(f"{self.command} {self.path}")
        self.send_response(500)
        self.send_header("Content-Length", "0")
        self.end_headers()

    do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = _record

    def log_message(self, *_args):
        pass


@contextlib.contextmanager
def recording_hubs():
    """Two recording servers: ``routed`` is in every kubeconfig, ``override`` is K8S_AUTH_HOST."""
    servers = {}
    for name in ("routed", "override"):
        server = _RecordingServer(_RecordingHub)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        servers[name] = server
    try:
        yield servers
    finally:
        for server in servers.values():
            server.shutdown()
            server.server_close()


@pytest.fixture
def hubs():
    with recording_hubs() as servers:
        yield servers


def _url(server) -> str:
    return f"http://127.0.0.1:{server.server_address[1]}"


ENVIRONMENTS = {
    "host-alone": lambda override: {"K8S_AUTH_HOST": override},
    "host-and-api-key": lambda override: {"K8S_AUTH_HOST": override, "K8S_AUTH_API_KEY": SECRET},
    "verify-ssl-alone": lambda override: {"K8S_AUTH_VERIFY_SSL": "false"},
}


def _kubeconfig(path: Path, server: str) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    config = {
        "apiVersion": "v1",
        "kind": "Config",
        "clusters": [{"name": f"{role}-cluster", "cluster": {"server": server}} for role in ("primary", "secondary")],
        "users": [{"name": "fixture-user", "user": {"token": "kubeconfig-token"}}],
        "contexts": [
            {"name": f"{role}-hub", "context": {"cluster": f"{role}-cluster", "user": "fixture-user"}}
            for role in ("primary", "secondary")
        ],
        "current-context": "primary-hub",
    }
    path.write_text(yaml.safe_dump(config), encoding="utf-8")
    return str(path)


def _variables(tmp_path: Path, hubs) -> dict:
    """Complete settings dictionaries (#630) for an executing, checkpointed run."""
    example = yaml.safe_load((COLLECTION / "examples/group_vars/all.yml").read_text(encoding="utf-8"))
    rbac = yaml.safe_load((COLLECTION / "roles/rbac_bootstrap/defaults/main.yml").read_text(encoding="utf-8"))
    kubeconfig = _kubeconfig(tmp_path / "kubeconfigs/hub.kubeconfig", _url(hubs["routed"]))
    work = tmp_path / "work"
    execution = example["acm_switchover_execution"]
    execution["report_dir"] = str(work / "artifacts")
    execution["checkpoint"]["path"] = str(work / ".state/switchover.json")
    rbac["acm_switchover_rbac_bootstrap"]["output_dir"] = str(work / "generated-kubeconfigs")
    return {
        "acm_switchover_hubs": {
            role: {"context": f"{role}-hub", "kubeconfig": kubeconfig} for role in ("primary", "secondary")
        },
        "acm_switchover_operation": example["acm_switchover_operation"],
        "acm_switchover_features": example["acm_switchover_features"],
        "acm_switchover_execution": execution,
        **rbac,
        "acm_switchover_decommission": {"confirmed": True},
        "acm_switchover_discovery_restore_state": "none",
        "acm_switchover_discovery_managed_clusters": 0,
    }


class _Output(str):
    """The combined stdout and stderr of one ``ansible-playbook`` run, with its return code."""

    rc: int

    def __new__(cls, text: str, rc: int):
        output = super().__new__(cls, text)
        output.rc = rc
        return output


def _run(tmp_path, hubs, playbook: Path, environ: dict, *, extra_args=(), variables=None) -> _Output:
    vars_file = tmp_path / "vars.yml"
    vars_file.write_text(yaml.safe_dump(variables or _variables(tmp_path, hubs), sort_keys=False), encoding="utf-8")
    work = tmp_path / "work"
    work.mkdir(exist_ok=True)
    env = _ansible_env(REPO_ROOT, tmp_path)
    for name in [name for name in env if name.startswith("K8S_AUTH_")]:
        del env[name]
    env["KUBECONFIG"] = "/dev/null"
    env.update(environ)
    completed = subprocess.run(
        ["ansible-playbook", str(playbook), "-i", "localhost,", "-c", "local", "-e", f"@{vars_file}", *extra_args],
        cwd=work,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=300,
    )
    return _Output(completed.stdout + completed.stderr, completed.returncode)


def _statuses(output: str, task: str) -> list[str]:
    statuses = []
    lines = output.splitlines()
    for index, line in enumerate(lines):
        if line.startswith("TASK [") and line.split("]", 1)[0].endswith(task):
            for item in lines[index + 1 :]:
                if item.startswith(("TASK [", "PLAY RECAP")):
                    break
                match = _STATUS.match(item)
                if match:
                    statuses.append(match.group(1))
                    break
    return statuses


def _tasks(output: str) -> list[str]:
    return [task.split(" : ")[-1] for task in re.findall(r"^TASK \[(.*?)\] \*", output, flags=re.M)]


def _assert_nothing_written(tmp_path: Path) -> None:
    work = tmp_path / "work"
    assert not (work / ".state").exists(), "a checkpoint was written"
    assert not (work / "artifacts").exists(), "a report was written"
    assert not (work / "generated-kubeconfigs").exists(), "a kubeconfig was written"


def _assert_refused(output: _Output, tmp_path: Path, hubs, names: list[str]) -> None:
    assert output.rc != 0, output
    assert _statuses(output, CHECK_TASK)[-1:] == ["fatal"], output
    assert _tasks(output)[-1] == CHECK_TASK, output
    assert REFUSAL in output, output
    assert ", ".join(sorted(names)) in output, output
    assert SECRET not in output
    assert hubs["routed"].requests == [], hubs["routed"].requests
    assert hubs["override"].requests == [], hubs["override"].requests
    _assert_nothing_written(tmp_path)


def _role_playbook(tmp_path: Path, role: str, *, play_extra=None, **include) -> Path:
    playbook = tmp_path / f"direct-{role}.yml"
    task = {"ansible.builtin.include_role": {"name": f"tomazb.acm_switchover.{role}", **include}}
    play = {"hosts": "localhost", "gather_facts": False, "tasks": [task], **(play_extra or {})}
    playbook.write_text(yaml.safe_dump([play]), encoding="utf-8")
    return playbook


@pytest.mark.parametrize("environment", ENVIRONMENTS)
@pytest.mark.parametrize("playbook", PLAYBOOKS)
def test_every_playbook_refuses_before_any_kubernetes_call(tmp_path, hubs, playbook, environment):
    environ = ENVIRONMENTS[environment](_url(hubs["override"]))

    output = _run(tmp_path, hubs, COLLECTION / f"playbooks/{playbook}.yml", environ)

    _assert_refused(output, tmp_path, hubs, list(environ))


@pytest.mark.parametrize("role", ROLES)
def test_every_direct_role_entry_refuses_before_any_kubernetes_call(tmp_path, hubs, role):
    environ = ENVIRONMENTS["host-and-api-key"](_url(hubs["override"]))

    output = _run(tmp_path, hubs, _role_playbook(tmp_path, role), environ)

    _assert_refused(output, tmp_path, hubs, list(environ))


@pytest.mark.parametrize(("role", "tasks_from"), TASKS_FROM_ENTRIES)
def test_every_documented_tasks_from_entry_refuses(tmp_path, hubs, role, tasks_from):
    environ = ENVIRONMENTS["verify-ssl-alone"](_url(hubs["override"]))

    output = _run(tmp_path, hubs, _role_playbook(tmp_path, role, tasks_from=tasks_from), environ)

    _assert_refused(output, tmp_path, hubs, list(environ))


@pytest.mark.parametrize(
    ("playbook", "selection"),
    [
        *((playbook, ("--skip-tags", "always")) for playbook in PLAYBOOKS),
        ("preflight", ("--tags", "preflight")),
        ("preflight", ("--tags", "validate", "--skip-tags", "always")),
        ("switchover", ("--check",)),
        ("decommission", ("--check",)),
    ],
    ids=lambda value: "-".join(value) if isinstance(value, tuple) else value,
)
def test_no_tag_selection_or_check_mode_runs_a_kubernetes_call_without_the_check(tmp_path, hubs, playbook, selection):
    """Untagged like the work (#630): ``--skip-tags always`` drops neither, and --check runs the check."""
    environ = ENVIRONMENTS["host-and-api-key"](_url(hubs["override"]))

    output = _run(tmp_path, hubs, COLLECTION / f"playbooks/{playbook}.yml", environ, extra_args=selection)

    _assert_refused(output, tmp_path, hubs, list(environ))


@pytest.mark.parametrize("role", ["preflight", "activation", "decommission"])
def test_a_tagged_role_listed_in_a_play_refuses_under_its_tag(tmp_path, hubs, role):
    playbook = tmp_path / "static.yml"
    play = {
        "hosts": "localhost",
        "gather_facts": False,
        "roles": [{"role": f"tomazb.acm_switchover.{role}", "tags": [role]}],
    }
    playbook.write_text(yaml.safe_dump([play]), encoding="utf-8")
    environ = ENVIRONMENTS["host-alone"](_url(hubs["override"]))

    output = _run(tmp_path, hubs, playbook, environ, extra_args=("--tags", role))

    _assert_refused(output, tmp_path, hubs, list(environ))


def test_a_play_environment_keyword_is_refused_like_the_process_environment(tmp_path, hubs):
    """The check runs as a module, so it sees what kubernetes.core would see, keyword included."""
    environ = {"K8S_AUTH_HOST": _url(hubs["override"]), "K8S_AUTH_API_KEY": SECRET}
    playbook = _role_playbook(tmp_path, "preflight", play_extra={"environment": environ})

    output = _run(tmp_path, hubs, playbook, {})

    _assert_refused(output, tmp_path, hubs, list(environ))


def test_tags_always_runs_no_kubernetes_call(tmp_path, hubs):
    environ = ENVIRONMENTS["host-and-api-key"](_url(hubs["override"]))

    output = _run(tmp_path, hubs, COLLECTION / "playbooks/switchover.yml", environ, extra_args=("--tags", "always"))

    assert CHECK_TASK not in _tasks(output), output
    assert all(task.startswith("Reject externally supplied internal") for task in _tasks(output)), output
    assert hubs["routed"].requests == [] and hubs["override"].requests == []
    _assert_nothing_written(tmp_path)


def test_discovery_makes_no_kubernetes_call_and_needs_no_refusal(tmp_path, hubs):
    environ = ENVIRONMENTS["host-and-api-key"](_url(hubs["override"]))

    output = _run(tmp_path, hubs, COLLECTION / "playbooks/discovery.yml", environ)

    assert "failed=0" in output, output
    assert CHECK_TASK not in _tasks(output), output
    assert hubs["routed"].requests == [] and hubs["override"].requests == []


# --- --start-at-task past the entry check: the documented known limit. ---


def test_past_the_entry_check_the_checkpoint_identity_read_still_refuses(tmp_path, hubs):
    """The standalone decommission's first task after the skipped pre_tasks is the checkpoint
    action's live identity read, which refuses on its own before reading or writing."""
    environ = ENVIRONMENTS["host-and-api-key"](_url(hubs["override"]))

    output = _run(
        tmp_path,
        hubs,
        COLLECTION / "playbooks/decommission.yml",
        environ,
        extra_args=("--start-at-task", "Enter the standalone decommission checkpoint phase"),
    )

    assert CHECK_TASK not in _tasks(output), output
    assert _statuses(output, "Enter the standalone decommission checkpoint phase") == ["fatal"], output
    assert REFUSAL in output and "K8S_AUTH_API_KEY, K8S_AUTH_HOST" in output, output
    assert SECRET not in output
    assert hubs["routed"].requests == [] and hubs["override"].requests == []
    assert not (tmp_path / "work/.state").exists()


def test_past_the_entry_check_collection_modules_still_refuse(tmp_path, hubs):
    """A play that skips every entry check (a direct call, or --start-at-task) meets the module's own refusal."""
    environ = ENVIRONMENTS["host-and-api-key"](_url(hubs["override"]))
    tasks = [
        {
            "name": "Judge detachment",
            "tomazb.acm_switchover.acm_managed_cluster_detachment": {
                "kubeconfig": "{{ acm_switchover_hubs.primary.kubeconfig }}",
                "context": "{{ acm_switchover_hubs.primary.context }}",
            },
            "ignore_errors": True,
        },
        {
            "name": "Guarded delete",
            "tomazb.acm_switchover.acm_uid_guarded_delete": {
                "kubeconfig": "{{ acm_switchover_hubs.primary.kubeconfig }}",
                "context": "{{ acm_switchover_hubs.primary.context }}",
                "api_version": "cluster.open-cluster-management.io/v1",
                "kind": "ManagedCluster",
                "resource_name": "managedclusters",
                "name": "spoke-a",
                "expected_uid": "uid-a",
            },
            "ignore_errors": True,
        },
    ]
    playbook = tmp_path / "direct-modules.yml"
    playbook.write_text(yaml.safe_dump([{"hosts": "localhost", "gather_facts": False, "tasks": tasks}]), "utf-8")

    output = _run(tmp_path, hubs, playbook, environ)

    assert _statuses(output, "Judge detachment") == ["fatal"], output
    assert _statuses(output, "Guarded delete") == ["fatal"], output
    assert output.count(REFUSAL) >= 2, output
    assert SECRET not in output
    assert hubs["routed"].requests == [] and hubs["override"].requests == []


def test_past_the_entry_check_an_upstream_kubernetes_core_task_follows_k8s_auth(tmp_path, hubs):
    """The known limit, pinned so the documentation stays true: past --start-at-task an upstream
    kubernetes.core task carries no check: with K8S_AUTH_HOST and K8S_AUTH_API_KEY it skips the
    kubeconfig and sends its request to the K8S_AUTH_HOST server."""
    environ = ENVIRONMENTS["host-and-api-key"](_url(hubs["override"]))
    checkpoint = tmp_path / "work/.state/switchover.json"
    checkpoint.parent.mkdir(parents=True)
    checkpoint.write_text(json.dumps({"operational_data": {"argocd_run_id": "run-669"}}), encoding="utf-8")

    output = _run(
        tmp_path,
        hubs,
        COLLECTION / "playbooks/argocd_resume.yml",
        environ,
        extra_args=("--start-at-task", "Resolve whether Argo CD resume checkpoint lookup is needed"),
    )

    assert CHECK_TASK not in _tasks(output), output
    assert _statuses(output, "Read primary kube-system namespace identity") == ["fatal"], output
    assert hubs["override"].requests, (hubs["override"].requests, hubs["routed"].requests)
    assert hubs["routed"].requests == [], (hubs["override"].requests, hubs["routed"].requests)
