"""#599: post_activation waits, within one limit, for the two Observability workloads to exist.

The shipped role runs from a checkpoint that resumes at post_activation, against a fake destination
hub on which observatorium-api and thanos-compact appear at a chosen read, or never. The sleep shim
records every retry delay Ansible asks for and does not wait it.
"""

from __future__ import annotations

import copy
import json
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
import yaml

from ansible_collections.tomazb.acm_switchover.tests.conftest import _ansible_env, split_reserved_vars
from ansible_collections.tomazb.acm_switchover.tests.integration.argocd_fake_api import write_kubeconfig
from ansible_collections.tomazb.acm_switchover.tests.integration.migration_fake_api import (
    FakeMigrationHub,
    _merge,
    _resource,
)
from ansible_collections.tomazb.acm_switchover.tests.settings_payloads import with_complete_settings

NAMESPACE = "open-cluster-management-observability"
API = f"/apis/apps/v1/namespaces/{NAMESPACE}/deployments/observability-observatorium-api"
COMPACT = f"/apis/apps/v1/namespaces/{NAMESPACE}/statefulsets/observability-thanos-compact"
PODS = f"/api/v1/namespaces/{NAMESPACE}/pods"
NEVER = 10**6
RETRIES, DELAY = 60, 10
REASONS = {400: "BadRequest", 403: "Forbidden", 404: "NotFound"}


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[5]


class ObservabilityHub(FakeMigrationHub):
    """A destination hub whose Observability workloads exist from their n-th GET on."""

    def __init__(self, *, api_at: int = 1, compact_at: int = 1, api_replicas: int = 2, compact_replicas: int = 1):
        self.appears_at = {API: api_at, COMPACT: compact_at}
        self.workload_reads = {API: 0, COMPACT: 0}
        # (path, n) -> HTTP status answered to the n-th GET of that workload.
        self.read_failures: dict[tuple[str, int], int] = {}
        # Set on the Deployment one pass before thanos-compact appears, as an operator reconciling meanwhile.
        self.api_replicas_during_the_wait: int | None = None
        # Workloads whose replicas never become ready, and n-th GETs answered with a changed object.
        self.never_ready: set[str] = set()
        self.ready_only_after_restart = False
        self.replies: dict[tuple[str, int], Any] = {}
        self.workload_patches: list[tuple[str, dict]] = []
        self.workloads = {
            API: self._workload("Deployment", "observability-observatorium-api", api_replicas),
            COMPACT: self._workload("StatefulSet", "observability-thanos-compact", compact_replicas),
        }
        super().__init__(cluster_uid="uid-secondary", managed_clusters=["cluster-a"], advertise_apps_v1=True)

    @staticmethod
    def _workload(kind: str, name: str, replicas: int) -> dict:
        workload = {
            "apiVersion": "apps/v1",
            "kind": kind,
            "metadata": {"name": name, "namespace": NAMESPACE, "generation": 1, "resourceVersion": "7"},
            "spec": {"replicas": replicas, "template": {"metadata": {}}},
        }
        ObservabilityHub._converge(workload)
        return workload

    @staticmethod
    def _converge(workload: dict) -> None:
        """The status a controller reports once every replica runs the current template."""
        replicas = workload["spec"]["replicas"]
        workload["status"] = {
            "observedGeneration": workload["metadata"]["generation"],
            **{key: replicas for key in ("replicas", "updatedReplicas", "availableReplicas", "readyReplicas")},
        }

    @property
    def pod_reads(self) -> int:
        return sum(request["path"] == PODS for request in self.requests)

    def exists(self, path: str) -> bool:
        return self.workload_reads[path] >= self.appears_at[path]

    def _discovery(self) -> dict:
        payload = super()._discovery()
        payload["/api/v1"]["resources"].append(_resource("pods", "Pod"))
        return payload

    def _read_workload(self, path: str) -> tuple[dict | None, int]:
        self.workload_reads[path] += 1
        number = self.workload_reads[path]
        failure = self.read_failures.get((path, number))
        if failure is not None:
            return None, failure
        if path == COMPACT and number == self.appears_at[path] - 1 and self.api_replicas_during_the_wait is not None:
            self.workloads[API]["spec"]["replicas"] = self.api_replicas_during_the_wait
            self._converge(self.workloads[API])
        if not self.exists(path):
            return None, 404
        workload = copy.deepcopy(self.workloads[path])
        if (
            self.ready_only_after_restart
            and path == API
            and "annotations" not in workload["spec"]["template"]["metadata"]
        ):
            workload["status"]["readyReplicas"] = 0
        if path in self.never_ready:
            workload["status"]["readyReplicas"] = 0
        self.replies.get((path, number), lambda _workload: None)(workload)
        return workload, 200

    def _patch_workload(self, path: str, body: dict) -> dict:
        self.workload_patches.append((path, body))
        workload = self.workloads[path]
        _merge(workload, body)
        workload["metadata"]["generation"] += 1
        workload["metadata"]["resourceVersion"] = self.next_rv()
        self._converge(workload)
        return copy.deepcopy(workload)

    def _handler(self):
        hub = self
        base: Any = super()._handler()

        class Handler(base):
            def do_GET(self):
                path = self._path()
                if path in hub.workloads:
                    hub._record("GET", path)
                    with hub._lock:
                        workload, status = hub._read_workload(path)
                    if workload is None:
                        self._status(status, REASONS.get(status, "InternalError"))
                    else:
                        self._json(workload)
                elif path == PODS:
                    hub._record("GET", path)
                    pod = {
                        "apiVersion": "v1",
                        "kind": "Pod",
                        "metadata": {"name": "observability-pod", "namespace": NAMESPACE},
                        "status": {"phase": "Running", "conditions": [{"type": "Ready", "status": "True"}]},
                    }
                    self._json(
                        {"apiVersion": "v1", "kind": "PodList", "metadata": {"resourceVersion": "9"}, "items": [pod]}
                    )
                else:
                    super().do_GET()

            def do_PATCH(self):
                path = self._path()
                if path not in hub.workloads:
                    super().do_PATCH()
                    return
                hub._record("PATCH", path)
                body = self._body() or {}
                if "dryRun=All" in self.path:  # what kubernetes.core sends in check mode
                    preview = copy.deepcopy(hub.workloads[path])
                    _merge(preview, body)
                    self._json(preview)
                    return
                with hub._lock:
                    missing = [name for name in hub.workloads if not hub.exists(name)]
                    if missing:
                        hub.workload_patches.append((path, body))
                        self._status(404, "NotFound")
                        return
                    self._json(hub._patch_workload(path, body))

        return Handler


@dataclass
class Run:
    completed: subprocess.CompletedProcess
    delays: list[float]
    checkpoint: dict
    published: dict

    @property
    def output(self) -> str:
        return self.completed.stdout + self.completed.stderr

    @property
    def flat_output(self) -> str:
        return " ".join(self.output.split())


def _seed_checkpoint(path: Path) -> None:
    vectors = _repo_root() / "tests" / "fixtures" / "r4_04_migration_evidence_vectors.json"
    cases = json.loads(vectors.read_text(encoding="utf-8"))["cases"]
    journal = next(case for case in cases if case["id"] == "post-activation-journal-completed")["input"]["journal"]
    path.write_text(
        json.dumps(
            {
                "schema_version": "2.0",
                "phase": "activation",
                "phase_status": "pass",
                "completed_phases": ["preflight", "primary_prep", "activation"],
                "operational_data": {
                    "expected_managed_cluster_names": ["cluster-a"],
                    "expected_managed_cluster_count": 1,
                    "primary_has_observability": False,
                    "secondary_has_observability": True,
                    "migration_backups": journal,
                },
                "operation_identity": {
                    "primary_context": "primary-hub",
                    "secondary_context": "secondary-hub",
                    "primary_cluster_uid": "uid-primary",
                    "secondary_cluster_uid": "uid-secondary",
                    "method": "passive",
                    "activation_method": "patch",
                    "restore_only": False,
                    "old_hub_action": "secondary",
                    "collection_version": "",
                },
                "errors": [],
                "report_refs": [],
            }
        ),
        encoding="utf-8",
    )


def _sleep_shim(tmp_path: Path, delays: Path) -> Path:
    """Record each requested retry delay and return at once."""
    shim = tmp_path / "sleep-shim"
    shim.mkdir(exist_ok=True)
    (shim / "sitecustomize.py").write_text(
        "\n".join(
            [
                "import ast",
                "import time",
                "for _legacy_name in ('Str', 'Num', 'Bytes', 'NameConstant', 'Ellipsis'):",
                "    if not hasattr(ast, _legacy_name):",
                "        setattr(ast, _legacy_name, ast.Constant)",
                "_original_sleep = time.sleep",
                "def _recorded_sleep(seconds):",
                "    if float(seconds) >= 1:",
                f"        with open({str(delays)!r}, 'a', encoding='utf-8') as stream:",
                "            stream.write(f'{float(seconds)}\\n')",
                "    return _original_sleep(min(float(seconds), 0.001))",
                "time.sleep = _recorded_sleep",
                "",
            ]
        ),
        encoding="utf-8",
    )
    return shim


@pytest.fixture
def run_post_activation(tmp_path):
    """Run the role; a second call in one test resumes from the checkpoint the first one left."""
    primary = FakeMigrationHub(cluster_uid="uid-primary")
    checkpoint = tmp_path / "checkpoint.json"
    _seed_checkpoint(checkpoint)

    def _run(hub, *, mode: str = "execute", check: bool = False, skip: bool = False) -> Run:
        hubs = {}
        for name, fake in (("primary", primary), ("secondary", hub)):
            kubeconfig = tmp_path / f"{name}.kubeconfig"
            write_kubeconfig(kubeconfig, context=f"{name}-hub", server=fake.url, token="fixture-token")
            hubs[name] = {"context": f"{name}-hub", "kubeconfig": str(kubeconfig)}
        variables = with_complete_settings(
            {
                "acm_switchover_hubs": hubs,
                "acm_switchover_operation": {
                    "restore_only": False,
                    "method": "passive",
                    "activation_method": "patch",
                    "old_hub_action": "secondary",
                },
                "acm_switchover_execution": {
                    "mode": mode,
                    "report_dir": str(tmp_path / "artifacts"),
                    "checkpoint": {"enabled": True, "backend": "file", "path": str(checkpoint)},
                },
                "acm_switchover_features": {
                    "manage_auto_import_strategy": False,
                    "skip_rbac_validation": True,
                    "skip_observability_checks": skip,
                    "argocd": {"manage": False},
                },
                "_acm_mc_reconcile_pause_seconds": 0,
                "_acm_mc_readiness_poll_delays": [0],
            }
        )
        vars_file = tmp_path / "vars.yml"
        # #517: internal knobs reach the role as play vars.
        play_vars, extra_vars = split_reserved_vars(variables)
        vars_file.write_text(yaml.safe_dump(extra_vars, sort_keys=False), encoding="utf-8")
        published = tmp_path / "published.json"
        role = {"name": "tomazb.acm_switchover.post_activation"}
        tasks = [
            {
                "name": "Run post_activation and keep what it published, also when it fails",
                "block": [{"name": "Run post_activation", "ansible.builtin.include_role": role}],
                "always": [
                    {
                        "name": "Keep the published results",
                        "ansible.builtin.copy": {
                            "dest": str(published),
                            "content": "{{ {'result': acm_switchover_observability_check_result | default(none), "
                            "'alias': acm_observability_check_result | default(none)} | to_json }}",
                            "mode": "0600",
                        },
                        "check_mode": False,
                    }
                ],
            },
            {"name": "Report the phase", "ansible.builtin.debug": {"msg": "POST_ACTIVATION=ok"}},
        ]
        play = {
            "hosts": "localhost",
            "connection": "local",
            "gather_facts": False,
            "vars": play_vars,
            "tasks": tasks,
        }
        playbook = tmp_path / "post_activation.yml"
        playbook.write_text(yaml.safe_dump([play], sort_keys=False), encoding="utf-8")
        delays = tmp_path / "delays.txt"
        delays.write_text("", encoding="utf-8")
        env = _ansible_env(_repo_root(), tmp_path)
        env["PYTHONPATH"] = f"{_sleep_shim(tmp_path, delays)}:{env['PYTHONPATH']}"
        command = ["ansible-playbook", str(playbook), "-i", "localhost,", "-e", f"@{vars_file}"]
        completed = subprocess.run(
            command + (["--check"] if check else []),
            cwd=_repo_root(),
            capture_output=True,
            text=True,
            check=False,
            env=env,
            timeout=300,
        )
        return Run(
            completed,
            [float(line) for line in delays.read_text(encoding="utf-8").split()],
            json.loads(checkpoint.read_text(encoding="utf-8")),
            json.loads(published.read_text(encoding="utf-8")),
        )

    yield _run
    primary.close()


@pytest.fixture
def make_hub():
    hubs = []

    def _make(**kwargs) -> ObservabilityHub:
        hubs.append(ObservabilityHub(**kwargs))
        return hubs[-1]

    yield _make
    for hub in hubs:
        hub.close()


def _scaled(hub: ObservabilityHub) -> list[tuple[str, int]]:
    return [(path, body["spec"]["replicas"]) for path, body in hub.workload_patches if "replicas" in body["spec"]]


def _restarts(hub: ObservabilityHub) -> int:
    return sum("template" in body["spec"] for _path, body in hub.workload_patches)


def _assert_passed(run: Run) -> None:
    assert run.completed.returncode == 0, run.output
    assert "POST_ACTIVATION=ok" in run.output


def _assert_missing(run: Run, hub: ObservabilityHub, missing: str) -> None:
    assert run.completed.returncode != 0, run.output
    assert f"Observability verification failed. Missing workloads={missing}; unhealthy pods=;" in run.flat_output
    assert hub.workload_patches == [], "nothing may be scaled or restarted while a workload is missing"
    assert hub.pod_reads == 0, "the Pod wait must not run while a workload is missing"
    assert "post_activation" not in run.checkpoint["completed_phases"]


def test_present_workloads_are_read_and_nothing_waits(run_post_activation, make_hub):
    hub = make_hub()
    run = run_post_activation(hub)

    _assert_passed(run)
    assert run.delays == []
    assert hub.workload_reads[COMPACT] == 2, "once for the scaling and once for the readiness"
    assert _scaled(hub) == []
    assert _restarts(hub) == 1
    assert run.published["alias"] == run.published["result"]
    assert run.published["result"]["status"] == "pass"
    assert run.published["result"]["failures"]["not_ready_workloads"] == []


def test_workloads_that_appear_during_the_wait_are_scaled_from_the_read_that_found_them(run_post_activation, make_hub):
    """The operator creates both at 0 replicas, observatorium-api first."""
    hub = make_hub(api_at=3, compact_at=4, api_replicas=0, compact_replicas=0)
    run = run_post_activation(hub)

    _assert_passed(run)
    assert run.delays == [DELAY] * 3, "each pass reads both, so the later one decides"
    assert _scaled(hub) == [(API, 2), (COMPACT, 1)]
    assert _restarts(hub) == 1
    assert hub.pod_reads == 1


def test_a_deployment_reconciled_while_thanos_compact_is_awaited_is_not_scaled_from_the_old_read(
    run_post_activation, make_hub
):
    hub = make_hub(compact_at=3, api_replicas=0)
    hub.api_replicas_during_the_wait = 3
    run = run_post_activation(hub)

    _assert_passed(run)
    assert _scaled(hub) == []
    assert hub.workloads[API]["spec"]["replicas"] == 3


def _gone_from(path: str, first: int, last: int = RETRIES + 1) -> dict[tuple[str, int], int]:
    return {(path, number): 404 for number in range(first, last + 1)}


def test_a_workload_that_disappears_and_comes_back_within_the_limit_passes(run_post_activation, make_hub):
    """thanos-compact appears while observatorium-api is gone: one pass must find both."""
    hub = make_hub(compact_at=2)
    hub.read_failures = _gone_from(API, 2, 4)
    run = run_post_activation(hub)

    _assert_passed(run)
    assert run.delays == [DELAY] * 4
    assert hub.workload_reads[COMPACT] == 5 + 1
    assert _restarts(hub) == 1


@pytest.mark.parametrize(
    ("appears", "gone", "missing"),
    [
        ({"api_at": NEVER, "compact_at": NEVER}, {}, "observatorium-api, thanos-compact"),
        ({"api_at": NEVER, "compact_at": 1}, {}, "observatorium-api"),
        ({"api_at": 21, "compact_at": NEVER}, {}, "thanos-compact"),
        # The last pass decides, not the read that once found observatorium-api.
        ({"api_at": 1, "compact_at": 21}, _gone_from(API, 21), "observatorium-api"),
        ({"api_at": 1, "compact_at": NEVER}, _gone_from(API, 21), "observatorium-api, thanos-compact"),
    ],
    ids=[
        "none-appears",
        "observatorium-api-never-appears",
        "thanos-compact-never-appears",
        "observatorium-api-gone-when-thanos-compact-appears",
        "observatorium-api-gone-and-thanos-compact-never-appears",
    ],
)
def test_the_shared_limit_passes_and_every_missing_workload_is_named(
    run_post_activation, make_hub, appears, gone, missing
):
    hub = make_hub(**appears)
    hub.read_failures = gone
    run = run_post_activation(hub)

    _assert_missing(run, hub, missing)
    assert hub.workload_reads == {API: RETRIES + 1, COMPACT: RETRIES + 1}
    assert run.delays == [DELAY] * RETRIES


def _assert_unreadable(run: Run, hub: ObservabilityHub, unreadable: str) -> None:
    assert run.completed.returncode != 0, run.output
    assert f"could not read {unreadable} in {NAMESPACE} on the secondary hub" in run.flat_output
    assert "Missing workloads=" not in run.output, "a failed read is not a missing workload"
    assert hub.workload_patches == []
    assert hub.pod_reads == 0
    assert "post_activation" not in run.checkpoint["completed_phases"]


@pytest.mark.parametrize(
    ("path", "number", "status", "unreadable"),
    [
        (API, 1, 400, "observatorium-api"),
        (API, 3, 400, "observatorium-api"),
        (COMPACT, 3, 400, "thanos-compact"),
        (API, 3, 500, "observatorium-api"),
        (COMPACT, 3, 403, "thanos-compact"),
    ],
)
def test_a_read_error_ends_the_wait_at_once_and_is_not_reported_missing(
    run_post_activation, make_hub, path, number, status, unreadable
):
    """The other workload is still missing in that pass, so only the error can end the wait."""
    hub = make_hub(api_at=NEVER, compact_at=NEVER)
    hub.read_failures[(path, number)] = status
    run = run_post_activation(hub)

    _assert_unreadable(run, hub, unreadable)
    assert hub.workload_reads == {API: number, COMPACT: number}
    assert run.delays == [DELAY] * (number - 1)


def test_failed_apps_v1_discovery_ends_the_wait_at_once_and_is_not_reported_missing(run_post_activation, make_hub):
    hub = make_hub()
    hub.failures[("GET", "/apis/apps/v1")] = 503
    run = run_post_activation(hub)

    _assert_unreadable(run, hub, "observatorium-api, thanos-compact")
    assert hub.workload_reads == {API: 0, COMPACT: 0}
    assert run.delays == []


def _set(field: str, value: Any):
    def change(workload: dict) -> None:
        section, _separator, key = field.rpartition(".")
        (workload[section] if section else workload)[key] = value

    return change


def _drop_replicas(workload: dict) -> None:
    del workload["spec"]["replicas"]


INVALID_REPLIES = {
    "another-name": _set("metadata.name", "other"),
    "another-namespace": _set("metadata.namespace", "other"),
    "another-group": _set("apiVersion", "other.io/v1"),
    "another-version": _set("apiVersion", "apps/v1beta1"),
    "another-kind": _set("kind", "DaemonSet"),
    "replicas-missing": _drop_replicas,
    "replicas-null": _set("spec.replicas", None),
    "replicas-text": _set("spec.replicas", "bogus"),
    "replicas-boolean": _set("spec.replicas", False),
    "replicas-negative": _set("spec.replicas", -1),
}


@pytest.mark.parametrize(
    ("path", "reply"),
    [(path, reply) for reply in INVALID_REPLIES for path in (API, COMPACT)],
    ids=[f"{reply}-{name}" for reply in INVALID_REPLIES for name in ("api", "compact")],
)
def test_an_invalid_reply_is_a_failed_read_and_authorizes_nothing(run_post_activation, make_hub, path, reply):
    """The next read is valid, so only a stop at the invalid one keeps the hub unchanged."""
    hub = make_hub(api_replicas=0, compact_replicas=0)
    hub.replies[(path, 1)] = INVALID_REPLIES[reply]
    run = run_post_activation(hub)

    _assert_unreadable(run, hub, "observatorium-api" if path == API else "thanos-compact")
    assert hub.workload_reads == {API: 1, COMPACT: 1}
    assert run.delays == []


@pytest.mark.parametrize(("path", "label"), [(API, "observatorium-api"), (COMPACT, "thanos-compact")])
def test_a_workload_without_ready_replicas_fails_although_every_listed_pod_is_healthy(
    run_post_activation, make_hub, path, label
):
    """A StatefulSet that has not created its Pod shows nothing unhealthy in the Pod list."""
    hub = make_hub()
    hub.never_ready = {path}
    run = run_post_activation(hub)

    assert run.completed.returncode != 0, run.output
    assert f"unhealthy pods=; workloads not ready={label};" in run.flat_output
    assert run.delays == [DELAY] * RETRIES
    assert "post_activation" not in run.checkpoint["completed_phases"]
    for published in (run.published["result"], run.published["alias"]):
        assert published["status"] == "failed"
        assert published["failures"] == {
            "missing_workloads": [],
            "not_ready_workloads": [label],
            "unhealthy_pods": [],
            "observatorium_rollout_ready": path != API,
            "observability_pods_ready": True,
        }


def test_a_scaled_and_broken_observatorium_api_reaches_the_restart_in_the_first_attempt(run_post_activation, make_hub):
    """The CLI twin has the same name in tests/test_post_activation.py."""
    hub = make_hub(api_replicas=0)
    hub.ready_only_after_restart = True
    run = run_post_activation(hub)

    _assert_passed(run)
    assert _scaled(hub) == [(API, 2)]
    assert _restarts(hub) == 1
    assert run.delays == []


def test_a_readiness_read_that_never_becomes_usable_fails_before_the_pods_are_read(run_post_activation, make_hub):
    hub = make_hub()
    hub.replies = {(COMPACT, number): _set("spec.replicas", None) for number in range(2, RETRIES + 3)}
    run = run_post_activation(hub)

    assert run.completed.returncode != 0, run.output
    assert "could not read whether thanos-compact in" in run.flat_output
    assert run.delays == [DELAY] * RETRIES
    assert hub.pod_reads == 0


def test_check_mode_previews_the_scale_up_without_waiting_or_failing(run_post_activation, make_hub):
    hub = make_hub(api_replicas=0, compact_replicas=0)
    run = run_post_activation(hub, check=True)

    _assert_passed(run)
    assert hub.workload_patches == []
    assert run.delays == []


def test_check_mode_names_a_workload_that_is_not_ready_without_waiting(run_post_activation, make_hub):
    """Only a workload at 0 replicas is excused: check mode cannot scale it."""
    hub = make_hub()
    hub.never_ready = {COMPACT}
    run = run_post_activation(hub, check=True)

    assert run.completed.returncode != 0, run.output
    assert "workloads not ready=thanos-compact;" in run.flat_output
    assert hub.workload_patches == []
    assert run.delays == []


def test_a_resume_after_the_limit_waits_again_and_passes(run_post_activation, make_hub):
    first = make_hub(api_at=NEVER, compact_at=NEVER)
    _assert_missing(run_post_activation(first), first, "observatorium-api, thanos-compact")

    hub = make_hub(api_at=2, compact_at=2)
    run = run_post_activation(hub)

    _assert_passed(run)
    assert run.delays == [DELAY]
    assert "post_activation" in run.checkpoint["completed_phases"]


def test_check_mode_reads_once_and_never_waits(run_post_activation, make_hub):
    hub = make_hub(api_at=NEVER, compact_at=NEVER)
    run = run_post_activation(hub, check=True)

    _assert_missing(run, hub, "observatorium-api, thanos-compact")
    assert hub.workload_reads == {API: 1, COMPACT: 1}
    assert run.delays == []


@pytest.mark.parametrize(
    "options", [{"mode": "validate"}, {"mode": "dry_run"}, {"skip": True}], ids=["validate", "dry-run", "skip-flag"]
)
def test_previews_and_the_skip_flag_never_read_or_wait(run_post_activation, make_hub, options):
    hub = make_hub(api_at=NEVER, compact_at=NEVER)
    run = run_post_activation(hub, **options)

    _assert_passed(run)
    assert hub.workload_reads == {API: 0, COMPACT: 0}
    assert run.delays == []
