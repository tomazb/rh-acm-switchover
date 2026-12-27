"""Runtime tests for fail-closed compactor drain verification."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import yaml

from ansible_collections.tomazb.acm_switchover.tests.conftest import _ansible_env
from ansible_collections.tomazb.acm_switchover.tests.integration.argocd_fake_api import (
    write_kubeconfig,
)
from ansible_collections.tomazb.acm_switchover.tests.integration.r3_02_fake_api import (
    SENTINEL,
    FakeR302API,
    status_payload,
)

VERIFICATION_FAILURE = "Unable to verify Thanos compactor pod termination after scale-down; verify API access and retry"
POD_PATH = "/api/v1/namespaces/open-cluster-management-observability/pods"
STATEFULSET_PATH = "/apis/apps/v1/namespaces/open-cluster-management-observability/statefulsets/thanos-compactor"


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[5]


def _sleep_shim(tmp_path: Path, *, virtual_clock: bool = False) -> Path:
    """Shrink every sleep. With ``virtual_clock`` the monotonic clock still advances by the full
    delay, so a module that waits for N seconds makes the reads it would make in N seconds."""
    clock_lines = (
        [
            "_original_monotonic = time.monotonic",
            "_slept = [0.0]",
            "def _virtual_sleep(seconds):",
            "    _slept[0] += float(seconds)",
            "    return _r3_02_sleep(seconds)",
            "time.sleep = _virtual_sleep",
            "time.monotonic = lambda: _original_monotonic() + _slept[0]",
        ]
        if virtual_clock
        else []
    )
    shim_dir = tmp_path / "sleep-shim"
    shim_dir.mkdir()
    (shim_dir / "sitecustomize.py").write_text(
        "\n".join(
            [
                "import ast",
                "import time",
                "for _legacy_name in ('Str', 'Num', 'Bytes', 'NameConstant', 'Ellipsis'):",
                "    if not hasattr(ast, _legacy_name):",
                "        setattr(ast, _legacy_name, ast.Constant)",
                "_original_sleep = time.sleep",
                "def _r3_02_sleep(seconds):",
                "    return _original_sleep(min(float(seconds), 0.001))",
                "time.sleep = _r3_02_sleep",
                *clock_lines,
                "",
            ]
        ),
        encoding="utf-8",
    )
    return shim_dir


def _run_role(
    tmp_path: Path,
    api: FakeR302API,
    *,
    virtual_clock: bool = False,
) -> tuple[subprocess.CompletedProcess[str], list[dict[str, str]]]:
    repo_root = _repo_root()
    kubeconfig = tmp_path / "r3-02-primary.kubeconfig"
    write_kubeconfig(
        kubeconfig,
        context="r3-02-primary",
        server=api.url,
        token="fixture-token",
    )
    vars_file = tmp_path / "r3-02-primary-vars.yml"
    vars_file.write_text(
        yaml.safe_dump({"r3_02_kubeconfig": str(kubeconfig)}, sort_keys=False),
        encoding="utf-8",
    )
    sleep_shim = _sleep_shim(tmp_path, virtual_clock=virtual_clock)
    env = _ansible_env(repo_root, tmp_path)
    env["PYTHONPATH"] = f"{sleep_shim}:{env['PYTHONPATH']}"
    completed = subprocess.run(
        [
            "ansible-playbook",
            "ansible_collections/tomazb/acm_switchover/tests/integration/playbooks/run_r3_02_primary_prep.yml",
            "-i",
            "localhost,",
            "-e",
            f"@{vars_file}",
        ],
        cwd=repo_root,
        capture_output=True,
        text=True,
        check=False,
        env=env,
        timeout=60,
    )
    return completed, api.requests


def _output(completed: subprocess.CompletedProcess[str]) -> str:
    return completed.stdout + completed.stderr


def _assert_no_mutation_after_verification(
    requests: list[dict[str, str]],
    *,
    require_pod_read: bool = True,
) -> None:
    pod_read_indexes = [
        index for index, request in enumerate(requests) if request["method"] == "GET" and request["path"] == POD_PATH
    ]
    write_indexes = [
        index for index, request in enumerate(requests) if request["method"] in {"POST", "PUT", "PATCH", "DELETE"}
    ]
    assert write_indexes, "fixture must prove scale mutation happened before verification"
    if require_pod_read:
        assert pod_read_indexes, requests
    if pod_read_indexes:
        assert max(write_indexes) < min(pod_read_indexes), requests
    assert all(
        request["method"] == "PATCH" and request["path"].endswith("/statefulsets/thanos-compactor/scale")
        for request in (requests[index] for index in write_indexes)
    ), requests


def _assert_verification_refusal(
    completed: subprocess.CompletedProcess[str],
    requests: list[dict[str, str]],
    *,
    require_pod_read: bool = True,
) -> None:
    output = _output(completed)
    assert completed.returncode != 0, output
    assert VERIFICATION_FAILURE in output
    assert SENTINEL not in output
    _assert_no_mutation_after_verification(
        requests,
        require_pod_read=require_pod_read,
    )


def test_verified_empty_compactor_list_succeeds(tmp_path):
    api = FakeR302API()
    try:
        completed, requests = _run_role(tmp_path, api)
    finally:
        api.close()

    output = _output(completed)
    assert completed.returncode == 0, output
    assert "R302_COMPACTOR_VERIFICATION=ok" in output
    assert "RESOURCE_VERSION=1" in output
    assert any(request["path"] == POD_PATH for request in requests)


def _scaled_statefulset_reads(requests: list[dict[str, str]]) -> int:
    scaled_at = next(index for index, request in enumerate(requests) if request["method"] == "PATCH")
    return sum(
        request["method"] == "GET" and request["path"] == STATEFULSET_PATH for request in requests[scaled_at + 1 :]
    )


def test_compactor_that_terminates_slowly_is_awaited(tmp_path):
    """#651: a compactor Pod that needs 60 s to stop is no failure. k8s_scale reads every 5 s."""
    api = FakeR302API(compactor_terminating_reads=12)
    try:
        completed, requests = _run_role(tmp_path, api, virtual_clock=True)
    finally:
        api.close()

    output = _output(completed)
    assert completed.returncode == 0, output
    assert "R302_COMPACTOR_VERIFICATION=ok" in output
    assert _scaled_statefulset_reads(requests) == 13, requests


def test_compactor_that_never_terminates_fails_after_300_seconds(tmp_path):
    """#651: the wait stays bounded, at OBSERVABILITY_TERMINATE_TIMEOUT (300 s) of the Python CLI."""
    api = FakeR302API(compactor_terminating_reads=10_000)
    try:
        completed, requests = _run_role(tmp_path, api, virtual_clock=True)
    finally:
        api.close()

    output = _output(completed)
    assert completed.returncode != 0, output
    assert "Resource scaling timed out" in output
    # One read after the PATCH, then one at the start of the wait and one every 5 s until 300 s.
    assert 60 <= _scaled_statefulset_reads(requests) <= 62
    assert not any(request["path"] == POD_PATH for request in requests)


def test_persistent_nonempty_compactor_list_fails_with_count(tmp_path):
    api = FakeR302API(
        pod_list_body={
            "apiVersion": "v1",
            "kind": "PodList",
            "metadata": {"resourceVersion": "1"},
            "items": [
                {
                    "apiVersion": "v1",
                    "kind": "Pod",
                    "metadata": {
                        "name": "thanos-compactor-0",
                        "namespace": "open-cluster-management-observability",
                    },
                }
            ],
        }
    )
    try:
        completed, requests = _run_role(tmp_path, api)
    finally:
        api.close()

    output = _output(completed)
    assert completed.returncode != 0, output
    assert re.search(
        r"Thanos compactor still has\s+1\s+pod\(s\) running after scale-down",
        output,
    )
    assert sum(request["path"] == POD_PATH for request in requests) >= 30
    _assert_no_mutation_after_verification(requests)


def test_bad_request_compactor_read_fails_closed(tmp_path):
    api = FakeR302API(
        pod_list_status=400,
        pod_list_body=status_payload(400),
    )
    try:
        completed, requests = _run_role(tmp_path, api)
    finally:
        api.close()

    _assert_verification_refusal(completed, requests)


def test_forbidden_compactor_read_fails_closed_and_sanitized(tmp_path):
    api = FakeR302API(
        pod_list_status=403,
        pod_list_body=status_payload(403, message=f"token={SENTINEL}"),
    )
    try:
        completed, requests = _run_role(tmp_path, api)
    finally:
        api.close()

    _assert_verification_refusal(completed, requests)


def test_transport_compactor_read_fails_closed(tmp_path):
    api = FakeR302API(close_after_scale=True)
    try:
        completed, requests = _run_role(tmp_path, api)
    finally:
        api.close()

    _assert_verification_refusal(
        completed,
        requests,
        require_pod_read=False,
    )


def test_malformed_compactor_read_fails_closed(tmp_path):
    api = FakeR302API(
        pod_list_body={
            "apiVersion": "v1",
            "kind": "PodList",
            "items": "not-a-list",
        }
    )
    try:
        completed, requests = _run_role(tmp_path, api)
    finally:
        api.close()

    _assert_verification_refusal(completed, requests)
