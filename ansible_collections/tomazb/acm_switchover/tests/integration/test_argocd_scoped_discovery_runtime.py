"""Executable Argo CD discovery-result contract tests."""

from __future__ import annotations

import json
import socket
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from ansible_collections.tomazb.acm_switchover.tests.conftest import (
    COLLECTION_VERSION,
    internal_inventory,
    split_reserved_vars,
)
from ansible_collections.tomazb.acm_switchover.tests.integration.argocd_fake_api import (
    FakeArgoCDHub,
    application,
    write_kubeconfig,
)
from ansible_collections.tomazb.acm_switchover.tests.settings_payloads import with_complete_settings

_DISCOVERY_PLAYBOOK = "ansible_collections/tomazb/acm_switchover/tests/integration/playbooks/argocd_discovery_role.yml"
_DISCOVERY_FAILURE = "Argo CD discovery failed; verify controller access and input, then retry."
_APPLICATION_DISCOVERY = {"method": "GET", "path": "/apis/argoproj.io/v1alpha1"}
_APPLICATION_LIST = {"method": "GET", "path": "/apis/argoproj.io/v1alpha1/applications"}


def _run_unscoped_role(tmp_path, server, *, advisory, namespace=None):
    kubeconfig = tmp_path / "protected-discovery-kubeconfig"
    write_kubeconfig(kubeconfig, context="primary-hub", server=server)
    return _run_playbook(
        tmp_path,
        _DISCOVERY_PLAYBOOK,
        {
            "acm_switchover_hubs": {"primary": {"kubeconfig": str(kubeconfig), "context": "primary-hub"}},
            "acm_switchover_execution": {"mode": "execute"},
            "acm_switchover_argocd_mode_override": "discover" if advisory else "pause",
            "acm_switchover_argocd_advisory": advisory,
            **({"acm_switchover_argocd": {"namespace": namespace}} if namespace else {}),
        },
    )


@pytest.mark.parametrize("advisory", [False, True], ids=["strict", "advisory"])
@pytest.mark.parametrize(
    ("status", "reason"),
    [(503, "ServiceUnavailable"), (403, "Forbidden"), (404, "NotFound"), (200, None)],
    ids=["unavailable", "forbidden", "advertised-version-404", "malformed"],
)
def test_unscoped_application_discovery_error_fails_closed(tmp_path, advisory, status, reason):
    response = {"message": "seeded-secret-token"}
    if reason is not None:
        response.update({"apiVersion": "v1", "kind": "Status", "status": "Failure", "reason": reason, "code": status})
    hub = FakeArgoCDHub(
        cluster_uid="primary-uid",
        applications=[application("argocd", "acm-app", automated=True)],
        application_discovery_response=(status, response),
    )
    try:
        completed = _run_unscoped_role(tmp_path, hub.url, advisory=advisory)
        output = completed.stdout + completed.stderr

        assert {"method": "GET", "path": "/apis/argoproj.io/v1alpha1"} in hub.requests
        assert all(request["method"] == "GET" for request in hub.requests)
        assert not any(request["path"].endswith("/applications") for request in hub.requests)
        assert "protected-discovery-kubeconfig" not in output
        assert "seeded-secret-token" not in output
        if advisory:
            assert completed.returncode == 0, output
            assert "DISCOVERY_STATUS=error INSTALLED=False DISCOVERED=0 HAS_RUN_ID=False" in output
        else:
            assert completed.returncode == 2, output
            assert _DISCOVERY_FAILURE in output
        assert "Argo CD not detected" not in output
    finally:
        hub.close()


@pytest.mark.parametrize("advisory", [False, True], ids=["strict", "advisory"])
@pytest.mark.parametrize("group_version_available", [False, True], ids=["missing-version", "missing-kind"])
def test_unscoped_missing_application_api_is_absent(tmp_path, advisory, group_version_available):
    hub = FakeArgoCDHub(
        cluster_uid="primary-uid",
        applications=[],
        application_api_available=group_version_available,
        application_discovery_response=(
            (
                200,
                {
                    "kind": "APIResourceList",
                    "groupVersion": "argoproj.io/v1alpha1",
                    "resources": [{"name": "appprojects", "kind": "AppProject", "namespaced": True}],
                },
            )
            if group_version_available
            else None
        ),
    )
    try:
        completed = _run_unscoped_role(tmp_path, hub.url, advisory=advisory)
        output = completed.stdout + completed.stderr

        assert completed.returncode == 0, output
        assert "DISCOVERY_STATUS=absent INSTALLED=False DISCOVERED=0 HAS_RUN_ID=False" in output
        expected = [_APPLICATION_DISCOVERY]
        if not group_version_available:
            expected.append({"method": "GET", "path": "/apis"})
        assert hub.requests == expected
        assert "protected-discovery-kubeconfig" not in output
    finally:
        hub.close()


@pytest.mark.parametrize("advisory", [False, True], ids=["strict", "advisory"])
@pytest.mark.parametrize("namespace", [None, "team-gitops", "9-team"], ids=["empty", "populated", "digit-namespace"])
def test_unscoped_application_list_is_present(tmp_path, advisory, namespace):
    apps = [application(namespace, "acm-app.example", automated=False)] if namespace is not None else []
    hub = FakeArgoCDHub(cluster_uid="primary-uid", applications=apps)
    try:
        completed = _run_unscoped_role(tmp_path, hub.url, advisory=advisory)
        output = completed.stdout + completed.stderr

        assert completed.returncode == 0, output
        assert f"DISCOVERY_STATUS=ok INSTALLED=True DISCOVERED={len(apps)} HAS_RUN_ID={not advisory}" in output
        assert hub.requests.index(_APPLICATION_DISCOVERY) < hub.requests.index(_APPLICATION_LIST)
        assert all(request["method"] == "GET" for request in hub.requests)
    finally:
        hub.close()


@pytest.mark.parametrize("advisory", [False, True], ids=["strict", "advisory"])
@pytest.mark.parametrize("bad_identity", [{"namespace": "argocd"}, {"name": "app", "namespace": " "}])
def test_unscoped_application_list_rejects_malformed_member(tmp_path, advisory, bad_identity):
    valid = application("argocd", "acm-app", automated=True)
    malformed = {
        **application("argocd", "other-app", automated=True),
        "metadata": {**bad_identity, "annotations": {"fixture": "seeded-secret-token"}},
    }
    hub = FakeArgoCDHub(
        cluster_uid="primary-uid",
        applications=[valid],
        cluster_application_list_response=(
            200,
            {
                "apiVersion": "argoproj.io/v1alpha1",
                "kind": "ApplicationList",
                "metadata": {"resourceVersion": "1"},
                "items": [valid, malformed],
            },
        ),
    )
    try:
        completed = _run_unscoped_role(tmp_path, hub.url, advisory=advisory)
        output = completed.stdout + completed.stderr

        assert hub.requests[:2] == [_APPLICATION_DISCOVERY, _APPLICATION_LIST], output
        assert hub.writes == []
        assert "seeded-secret-token" not in output
        if advisory:
            assert completed.returncode == 0, output
            assert "DISCOVERY_STATUS=error INSTALLED=False DISCOVERED=0 HAS_RUN_ID=False" in output
        else:
            assert completed.returncode == 2, output
            assert _DISCOVERY_FAILURE in output
            assert "Generate run_id if not provided" not in output
    finally:
        hub.close()


def test_advisory_discovery_preserves_explicit_namespace(tmp_path):
    hub = FakeArgoCDHub(
        cluster_uid="primary-uid",
        applications=[
            application("argocd", "acm-app", automated=True),
            application("other", "acm-app", automated=True),
        ],
    )
    try:
        completed = _run_unscoped_role(tmp_path, hub.url, advisory=True, namespace="argocd")
        output = completed.stdout + completed.stderr

        assert completed.returncode == 0, output
        assert "DISCOVERY_STATUS=ok INSTALLED=True DISCOVERED=1 HAS_RUN_ID=False" in output
        assert hub.requests == [
            _APPLICATION_DISCOVERY,
            {
                "method": "GET",
                "path": "/apis/argoproj.io/v1alpha1/namespaces/argocd/applications",
            },
        ]
    finally:
        hub.close()


@pytest.mark.parametrize("advisory", [False, True], ids=["strict", "advisory"])
@pytest.mark.parametrize(
    "failure",
    [
        "authorization",
        "transport",
        "malformed",
        "list_400",
        "list_404",
        "list_missing_items",
    ],
)
def test_unscoped_discovery_errors_remain_sanitized(tmp_path, advisory, failure):
    protected_detail = "seeded-secret-token: could not find the requested resource"
    if failure == "transport":
        # A bound, non-listening loopback port fails the connection without a race
        # or reaching a real cluster.
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            server = f"http://127.0.0.1:{listener.getsockname()[1]}"
            completed = _run_unscoped_role(tmp_path, server, advisory=advisory)
    else:
        http_errors = {
            "authorization": (403, "Forbidden"),
            "list_400": (400, "BadRequest"),
            "list_404": (404, "NotFound"),
        }
        if failure in http_errors:
            status, reason = http_errors[failure]
            response = (
                status,
                {
                    "apiVersion": "v1",
                    "kind": "Status",
                    "status": "Failure",
                    "reason": reason,
                    "message": protected_detail,
                    "code": status,
                },
            )
        elif failure == "list_missing_items":
            response = (
                200,
                {
                    "apiVersion": "argoproj.io/v1alpha1",
                    "kind": "ApplicationList",
                    "metadata": {"resourceVersion": "1"},
                    "unexpected": protected_detail,
                },
            )
        else:
            response = (200, {"unexpected": protected_detail})
        hub = FakeArgoCDHub(
            cluster_uid="primary-uid",
            applications=[],
            cluster_application_list_response=response,
        )
        try:
            completed = _run_unscoped_role(tmp_path, hub.url, advisory=advisory)
            assert hub.requests.index(_APPLICATION_DISCOVERY) < hub.requests.index(_APPLICATION_LIST)
            assert all(request["method"] == "GET" for request in hub.requests)
        finally:
            hub.close()

    output = completed.stdout + completed.stderr
    assert "protected-discovery-kubeconfig" not in output
    assert "seeded-secret-token" not in output
    if advisory:
        assert completed.returncode == 0, output
        assert "DISCOVERY_STATUS=error INSTALLED=False DISCOVERED=0 HAS_RUN_ID=False" in output
    else:
        assert completed.returncode == 2, output
        assert _DISCOVERY_FAILURE in output
    assert "Argo CD not detected" not in output


@pytest.mark.parametrize(
    "overrides",
    [{"kind": "AppProject"}, {"namespaced": False}, {"namespaced": None}],
    ids=["wrong-kind", "cluster-scoped", "missing-scope"],
)
def test_unscoped_discovery_refuses_inconsistent_application_route(tmp_path, overrides):
    hub = FakeArgoCDHub(
        cluster_uid="primary-uid",
        applications=[],
        application_discovery_response=(
            200,
            {
                "kind": "APIResourceList",
                "groupVersion": "argoproj.io/v1alpha1",
                "resources": [
                    {
                        "name": "applications",
                        "kind": "Application",
                        "namespaced": True,
                        **overrides,
                    }
                ],
            },
        ),
    )
    try:
        completed = _run_unscoped_role(tmp_path, hub.url, advisory=False)
        output = completed.stdout + completed.stderr

        assert completed.returncode == 2, output
        assert _DISCOVERY_FAILURE in output
        assert hub.requests == [_APPLICATION_DISCOVERY]
    finally:
        hub.close()


def _present(namespace: str, *, resources: object | None = None, **extra) -> dict:
    result = {
        "changed": False,
        "failed": False,
        "skipped": False,
        "unreachable": False,
        "api_found": True,
        "resources": resources if resources is not None else [],
        "item": namespace,
    }
    result.update(extra)
    return result


def _absent(namespace: str, *, include_resources: bool = True, resources=None, **extra) -> dict:
    result = {
        "changed": False,
        "failed": False,
        "skipped": False,
        "unreachable": False,
        "api_found": False,
        "item": namespace,
    }
    if include_resources:
        result["resources"] = [] if resources is None else resources
    result.update(extra)
    return result


def _envelope(results: list[dict], **extra) -> dict:
    envelope = {
        "changed": False,
        "failed": False,
        "skipped": False,
        "unreachable": False,
        "results": results,
    }
    envelope.update(extra)
    return envelope


@pytest.mark.parametrize(
    ("query", "namespaces", "expected_status", "expected_count"),
    [
        (
            _envelope(
                [
                    _present("argocd", resources=[{"metadata": {"name": "one"}}]),
                    _present("team-gitops", resources=[{"metadata": {"name": "two"}}]),
                ]
            ),
            ["argocd", "team-gitops"],
            "ok",
            2,
        ),
        (
            _envelope(
                [
                    _present(
                        "argocd",
                        resources=[{"metadata": {"name": "one"}}],
                        documented_optional_metadata={"accepted": True},
                    )
                ],
                documented_optional_metadata={"accepted": True},
            ),
            ["argocd"],
            "ok",
            1,
        ),
        (
            _envelope([_absent("argocd"), _absent("team-gitops", include_resources=False)]),
            ["argocd", "team-gitops"],
            "absent",
            0,
        ),
        ({}, ["argocd"], "error", 0),
        ("not-a-mapping", ["argocd"], "error", 0),
        ({"results": "not-a-list"}, ["argocd"], "error", 0),
        (_envelope([]), ["argocd"], "error", 0),
        (_envelope([_present("argocd"), _present("team-gitops")]), ["argocd"], "error", 0),
        (_envelope([_present("wrong")]), ["argocd"], "error", 0),
        (_envelope([_present("argocd", failed=True)]), ["argocd"], "error", 0),
        (_envelope([_present("argocd", failed=True, msg="protected failure")]), ["argocd"], "error", 0),
        (_envelope([_present("argocd", skipped=True)]), ["argocd"], "error", 0),
        (_envelope([_present("argocd", unreachable=True)]), ["argocd"], "error", 0),
        (_envelope([{"item": "argocd", "api_found": True}]), ["argocd"], "error", 0),
        (_envelope([{"item": "argocd", "resources": []}]), ["argocd"], "error", 0),
        (_envelope([_present("argocd", resources={"not": "a-list"})]), ["argocd"], "error", 0),
        (_envelope([_present("argocd"), _absent("team-gitops")]), ["argocd", "team-gitops"], "error", 0),
        (_envelope([_present("argocd"), _present("team-gitops", failed=True)]), ["argocd", "team-gitops"], "error", 0),
        (_envelope([_absent("argocd", resources=[{"contradictory": True}])]), ["argocd"], "error", 0),
        (_envelope([_absent("argocd", resources={"contradictory": True})]), ["argocd"], "error", 0),
        (_envelope([_absent("argocd", failed=True)]), ["argocd"], "error", 0),
        (_envelope([_absent("argocd", api_found=1)]), ["argocd"], "error", 0),
        (_envelope([_present("argocd", api_found=1)]), ["argocd"], "error", 0),
        (_envelope([_present("argocd", failed=1)]), ["argocd"], "error", 0),
        (_envelope([_present("argocd")], failed=True), ["argocd"], "error", 0),
        (_envelope([_present("argocd")], skipped=True), ["argocd"], "error", 0),
        (_envelope([_present("argocd")], unreachable=True), ["argocd"], "error", 0),
    ],
    ids=[
        "multiple-present",
        "unknown-optional-fields-accepted",
        "all-absent",
        "missing-results",
        "top-level-not-mapping",
        "results-not-list",
        "too-few-results",
        "too-many-results",
        "namespace-position-mismatch",
        "failed-without-msg",
        "failed-with-msg",
        "skipped",
        "unreachable",
        "missing-resources",
        "missing-api-found",
        "resources-not-list",
        "mixed-present-absent",
        "mixed-present-failed",
        "absent-non-empty-resources",
        "absent-non-list-resources",
        "absent-failed",
        "absent-non-boolean-api-found",
        "present-non-boolean-api-found",
        "non-boolean-failure-flag",
        "top-level-failed",
        "top-level-skipped",
        "top-level-unreachable",
    ],
)
def test_scoped_result_contract_fails_closed(
    run_argocd_scoped_validation,
    query,
    namespaces,
    expected_status,
    expected_count,
):
    completed = run_argocd_scoped_validation(query=query, namespaces=namespaces)
    output = completed.stdout + completed.stderr

    assert completed.returncode == 0, output
    assert f"VALIDATION_STATUS={expected_status}" in output
    assert f"RESOURCE_COUNT={expected_count}" in output
    assert f"DOWNSTREAM_ALLOWED={expected_status == 'ok'}" in output
    assert "protected failure" not in output


@pytest.mark.parametrize("namespace", [None, "argocd"], ids=["whole-hub", "explicit-namespace"])
def test_failed_application_list_never_reaches_resume_and_stays_sanitized(tmp_path, namespace):
    """Resume with a known run_id must fail closed when discovery cannot see Applications (ADR-0001).

    A paused app with a matching marker exists, so exiting 0 would silently drop an unresolved
    resume obligation.
    """
    protected_detail = "seeded-secret-token /sensitive/kubeconfig"
    run_id = "expected-run"
    primary = FakeArgoCDHub(
        cluster_uid="primary-uid",
        applications=[
            application("argocd", "paused-app", automated=False, run_id=run_id),
        ],
        namespace_list_failures={"argocd": protected_detail},
        cluster_application_list_response=(500, {"kind": "Status", "code": 500, "message": protected_detail}),
    )
    secondary = FakeArgoCDHub(cluster_uid="secondary-uid", applications=[])
    try:
        hubs = _write_hub_inputs(tmp_path, primary, secondary)
        completed = _run_playbook(
            tmp_path,
            _DISCOVERY_PLAYBOOK,
            {
                "acm_switchover_hubs": hubs,
                "acm_switchover_execution": {"mode": "execute"},
                "acm_switchover_argocd": {
                    "mode": "resume",
                    "run_id": run_id,
                    **({"namespace": namespace} if namespace else {}),
                },
                "acm_switchover_argocd_advisory": True,
                "acm_switchover_argocd_discovery_namespaces": {"primary": ["argocd"]},
            },
        )
        output = completed.stdout + completed.stderr

        assert completed.returncode == 2, output
        assert protected_detail not in output
        assert "seeded-secret-token" not in output
        assert "/sensitive/kubeconfig" not in output
        assert primary.patches == []
        # The obligation gate aborts the play before the post-role debug
        # task, so the sanitized discovery status surfaces in its message.
        assert "Cannot verify Argo CD resume obligations" in output, output
        assert "reported status" in output and "'error'" in output, output
    finally:
        primary.close()
        secondary.close()


@pytest.mark.parametrize("action", ["pause", "resume"])
def test_a_failed_advisory_discovery_never_ends_a_pause_or_resume_as_done(tmp_path, action):
    """#517: a failed read proves no absence, also for a hub the saved namespace map does not name."""
    automated = action == "pause"
    primary = FakeArgoCDHub(
        cluster_uid="primary-uid",
        applications=[
            application("argocd", "acm-app", automated=automated, run_id=None if automated else "expected-run")
        ],
        cluster_application_list_response=(500, {"kind": "Status", "code": 500, "message": "unavailable"}),
    )
    secondary = FakeArgoCDHub(cluster_uid="secondary-uid", applications=[])
    try:
        completed = _run_playbook(
            tmp_path,
            _DISCOVERY_PLAYBOOK,
            {
                "acm_switchover_hubs": _write_hub_inputs(tmp_path, primary, secondary),
                "acm_switchover_execution": {"mode": "execute"},
                "acm_switchover_argocd": {"mode": action, "run_id": "expected-run"},
                "acm_switchover_argocd_advisory": True,
                "acm_switchover_argocd_discovery_namespaces": {"secondary": ["argocd"]},
            },
        )
        output = completed.stdout + completed.stderr
        assert completed.returncode == 2, output
        assert "Fail when this role entry's Argo CD discovery failed" in output
        assert output.count(_DISCOVERY_FAILURE) >= 1, output
        assert "ACM517" not in output
        assert primary.patches == []
    finally:
        primary.close()
        secondary.close()


def test_explicit_empty_namespace_fails_before_discovery_or_patch(tmp_path):
    primary = FakeArgoCDHub(
        cluster_uid="primary-uid",
        applications=[application("argocd", "must-not-patch", automated=True)],
    )
    secondary = FakeArgoCDHub(cluster_uid="secondary-uid", applications=[])
    try:
        hubs = _write_hub_inputs(tmp_path, primary, secondary)
        completed = _run_playbook(
            tmp_path,
            _DISCOVERY_PLAYBOOK,
            {
                "acm_switchover_hubs": hubs,
                "acm_switchover_execution": {"mode": "execute"},
                "acm_switchover_argocd": {
                    "mode": "pause",
                    "run_id": "expected-run",
                    "namespace": "",
                },
            },
        )
        output = completed.stdout + completed.stderr

        assert completed.returncode == 2, output
        assert "Explicit Argo CD discovery namespace must be a non-empty namespace name." in output
        assert primary.patches == []
    finally:
        primary.close()
        secondary.close()


def _repo_root() -> Path:
    return Path(__file__).resolve().parents[5]


def _ansible_environment(tmp_path: Path) -> dict[str, str]:
    from ansible_collections.tomazb.acm_switchover.tests.conftest import _ansible_env

    return _ansible_env(_repo_root(), tmp_path)


def _write_hub_inputs(tmp_path: Path, primary: FakeArgoCDHub, secondary: FakeArgoCDHub) -> dict:
    primary_kubeconfig = tmp_path / "primary.kubeconfig"
    secondary_kubeconfig = tmp_path / "secondary.kubeconfig"
    write_kubeconfig(primary_kubeconfig, context="primary-hub", server=primary.url)
    write_kubeconfig(secondary_kubeconfig, context="secondary-hub", server=secondary.url)
    return {
        "primary": {
            "kubeconfig": str(primary_kubeconfig),
            "context": "primary-hub",
            "cluster_uid": primary.cluster_uid,
        },
        "secondary": {
            "kubeconfig": str(secondary_kubeconfig),
            "context": "secondary-hub",
            "cluster_uid": secondary.cluster_uid,
        },
    }


def _run_playbook(
    tmp_path: Path,
    playbook: str,
    variables: dict,
    *,
    inventory: str = "ansible_collections/tomazb/acm_switchover/examples/inventory.yml",
    extra_args: tuple[str, ...] = (),
    reserved_as_extra_vars: bool = False,
) -> subprocess.CompletedProcess[str]:
    """Run ``playbook`` with public ``variables`` as extra vars and internal ones as host vars (#517).

    ``reserved_as_extra_vars`` sends the internal ones as extra vars too, to exercise their refusal.
    """
    internal, public = ({}, variables) if reserved_as_extra_vars else split_reserved_vars(variables)
    vars_file = tmp_path / f"{Path(playbook).stem}-vars.yml"
    # A supplied settings dictionary must carry every documented key (#630); an omitted one stays omitted.
    playbook_variables = with_complete_settings({**public, "ansible_python_interpreter": sys.executable})
    vars_file.write_text(yaml.safe_dump(playbook_variables, sort_keys=False), encoding="utf-8")
    return subprocess.run(
        [
            "ansible-playbook",
            playbook,
            "-i",
            inventory,
            "-e",
            f"@{vars_file}",
            *internal_inventory(tmp_path, internal),
            *extra_args,
        ],
        cwd=_repo_root(),
        capture_output=True,
        text=True,
        check=False,
        env=_ansible_environment(tmp_path),
        timeout=300,
    )


@pytest.fixture
def direct_argocd_hubs(tmp_path, monkeypatch):
    run_id = "direct-resume-run"
    primary = FakeArgoCDHub(
        cluster_uid="primary-uid",
        applications=[application("argocd", "primary-app", automated=False, run_id=run_id)],
    )
    secondary = FakeArgoCDHub(
        cluster_uid="secondary-uid",
        applications=[application("argocd", "secondary-app", automated=False, run_id=run_id)],
    )
    ambient = FakeArgoCDHub(
        cluster_uid="ambient-uid",
        applications=[application("argocd", "ambient-app", automated=False, run_id=run_id)],
    )
    try:
        hubs = _write_hub_inputs(tmp_path, primary, secondary)
        ambient_kubeconfig = tmp_path / "ambient.kubeconfig"
        write_kubeconfig(ambient_kubeconfig, context="secondary-hub", server=ambient.url)
        # The ambient kubeconfig is reachable through KUBECONFIG only. K8S_AUTH_KUBECONFIG is
        # refused before any request (#669); test_direct_argocd_refuses_k8s_auth_kubeconfig.
        monkeypatch.setenv("KUBECONFIG", str(ambient_kubeconfig))
        # Selecting only the right file would still take its default context to the wrong hub.
        default_kubeconfig = tmp_path / "default.kubeconfig"
        write_kubeconfig(default_kubeconfig, context="wrong-default", server=ambient.url)
        wrong_default = yaml.safe_load(default_kubeconfig.read_text(encoding="utf-8"))
        for hub in hubs.values():
            kubeconfig = Path(hub["kubeconfig"])
            config = yaml.safe_load(kubeconfig.read_text(encoding="utf-8"))
            for section in ("clusters", "contexts", "users"):
                config[section].extend(wrong_default[section])
            config["current-context"] = wrong_default["current-context"]
            kubeconfig.write_text(yaml.safe_dump(config), encoding="utf-8")
        playbook = tmp_path / "direct-argocd-manage.yml"
        playbook.write_text(
            "- hosts: localhost\n"
            "  connection: local\n"
            "  gather_facts: false\n"
            "  roles:\n"
            "    - tomazb.acm_switchover.argocd_manage\n",
            encoding="utf-8",
        )
        yield playbook, run_id, hubs, {"primary": primary, "secondary": secondary, "ambient": ambient}
    finally:
        primary.close()
        secondary.close()
        ambient.close()


@pytest.mark.parametrize(
    ("action", "hub", "connection", "diagnostic"),
    [
        ("resume", None, "valid", "set _argocd_discover_hub to primary or secondary in the include_role"),
        ("resume", "other", "valid", "set _argocd_discover_hub to primary or secondary in the include_role"),
        ("resume", "secondary", "kubeconfig", "requires a non-empty kubeconfig and context"),
        ("resume", "primary", "context", "requires a non-empty kubeconfig and context"),
        ("pause", None, "absent", "requires a non-empty kubeconfig and context"),
        ("pause", None, "blank", "requires a non-empty kubeconfig and context"),
        ("resume", "primary", "valid", None),
        ("resume", "secondary", "valid", None),
    ],
    ids=[
        "unnamed-resume",
        "invalid-hub",
        "missing-kubeconfig",
        "missing-context",
        "absent-hubs",
        "blank-context",
        "primary-resume",
        "secondary-resume",
    ],
)
def test_direct_argocd_manage_requires_named_connection(
    tmp_path, direct_argocd_hubs, action, hub, connection, diagnostic
):
    playbook, run_id, hubs, servers = direct_argocd_hubs
    variables = {
        "acm_switchover_execution": {"mode": "execute"},
        "acm_switchover_argocd": {"mode": action, "run_id": run_id},
    }
    if hub is not None:
        variables["_argocd_discover_hub"] = hub
    if connection in {"kubeconfig", "context"}:
        del hubs[hub][connection]
    if connection == "blank":
        hubs["primary"]["context"] = "  "
    if connection != "absent":
        variables["acm_switchover_hubs"] = hubs

    completed = _run_playbook(tmp_path, str(playbook), variables, inventory="localhost,")
    output = completed.stdout + completed.stderr
    if diagnostic is not None:
        assert completed.returncode != 0, output
        assert diagnostic in output, output
        assert all(server.requests == [] for server in servers.values())
        return

    assert completed.returncode == 0, output
    chosen = servers[hub]
    assert _APPLICATION_LIST in chosen.requests
    assert [(patch["namespace"], patch["name"]) for patch in chosen.patches] == [("argocd", f"{hub}-app")]
    assert "automated" in chosen.get_application("argocd", f"{hub}-app")["spec"]["syncPolicy"]
    assert all(server.requests == [] for name, server in servers.items() if name != hub)


def test_direct_argocd_resume_refuses_the_hub_selector_as_an_extra_var(tmp_path, direct_argocd_hubs):
    """#517: the direct-resume hub selector comes from the include_role task's vars only."""
    playbook, run_id, hubs, servers = direct_argocd_hubs
    completed = _run_playbook(
        tmp_path,
        str(playbook),
        {
            "acm_switchover_execution": {"mode": "execute"},
            "acm_switchover_argocd": {"mode": "resume", "run_id": run_id},
            "acm_switchover_hubs": hubs,
            "_argocd_discover_hub": "primary",
        },
        inventory="localhost,",
        reserved_as_extra_vars=True,
    )
    output = completed.stdout + completed.stderr

    assert completed.returncode != 0, output
    assert "ACM517_RESERVED_EXTRA_VARS" in output, output
    assert "_argocd_discover_hub" in output, output
    assert all(server.requests == [] for server in servers.values())


def test_standalone_resume_does_not_read_ambient_checkpoint_identity(tmp_path, direct_argocd_hubs):
    _playbook, run_id, hubs, servers = direct_argocd_hubs
    checkpoint_path = tmp_path / "standalone-identity-checkpoint.json"
    checkpoint_path.write_text(json.dumps(_checkpoint(run_id, hubs)), encoding="utf-8")
    del hubs["secondary"]["kubeconfig"]
    completed = _run_playbook(
        tmp_path,
        "ansible_collections/tomazb/acm_switchover/playbooks/argocd_resume.yml",
        {
            "ansible_connection": "local",
            "acm_switchover_hubs": hubs,
            "acm_switchover_execution": {
                "mode": "execute",
                "checkpoint": {"enabled": True, "backend": "file", "path": str(checkpoint_path)},
            },
        },
        inventory="localhost,",
    )
    output = completed.stdout + completed.stderr
    assert completed.returncode != 0, output
    assert "Unable to determine secondary hub cluster identity" in output, output
    assert {"method": "GET", "path": "/api/v1/namespaces/kube-system"} in servers["primary"].requests
    assert servers["primary"].writes == []
    assert servers["secondary"].requests == []
    assert servers["ambient"].requests == []


@pytest.mark.parametrize("entry", ["argocd_manage", "argocd_resume"])
def test_direct_argocd_refuses_k8s_auth_kubeconfig(tmp_path, direct_argocd_hubs, monkeypatch, entry):
    """#669: K8S_AUTH_KUBECONFIG would route kubernetes.core to the ambient hub; refused before any request."""
    _playbook, run_id, hubs, servers = direct_argocd_hubs
    monkeypatch.setenv("K8S_AUTH_KUBECONFIG", str(tmp_path / "ambient.kubeconfig"))
    execution: dict[str, object] = {"mode": "execute"}
    if entry == "argocd_manage":
        playbook = tmp_path / "direct-argocd-resume.yml"
        play = {
            "hosts": "localhost",
            "connection": "local",
            "gather_facts": False,
            "roles": [{"role": "tomazb.acm_switchover.argocd_manage", "vars": {"_argocd_discover_hub": "primary"}}],
        }
        playbook.write_text(yaml.safe_dump([play]), encoding="utf-8")
        target = str(playbook)
    else:
        checkpoint_path = tmp_path / "k8s-auth-checkpoint.json"
        checkpoint_path.write_text(json.dumps(_checkpoint(run_id, hubs)), encoding="utf-8")
        execution["checkpoint"] = {"enabled": True, "backend": "file", "path": str(checkpoint_path)}
        target = "ansible_collections/tomazb/acm_switchover/playbooks/argocd_resume.yml"

    completed = _run_playbook(
        tmp_path,
        target,
        {
            "ansible_connection": "local",
            "acm_switchover_hubs": hubs,
            "acm_switchover_execution": execution,
            "acm_switchover_argocd": {"mode": "resume", "run_id": run_id},
        },
        inventory="localhost,",
    )

    output = completed.stdout + completed.stderr
    assert completed.returncode != 0, output
    assert "Refusing before any Kubernetes request" in output, output
    assert "K8S_AUTH_KUBECONFIG" in output, output
    assert all(server.requests == [] for server in servers.values()), {
        name: server.requests for name, server in servers.items()
    }


PINNED_MCH = {"metadata": {"name": "multiclusterhub"}, "status": {"currentVersion": "2.14.3"}}


def _primary_prep_variables(
    hubs: dict,
    checkpoint_path: Path,
    *,
    fail_after_argocd_pause: bool = False,
) -> dict:
    variables: dict[str, object] = {
        "acm_switchover_hubs": hubs,
        "acm_switchover_operation": {
            "method": "passive",
            "activation_method": "patch",
            "restore_only": False,
            "old_hub_action": "secondary",
        },
        "acm_switchover_execution": {
            "mode": "execute",
            "run_id": "workflow-run",
            "checkpoint": {
                "enabled": True,
                "backend": "file",
                "path": str(checkpoint_path),
            },
        },
        "acm_switchover_features": {
            "argocd": {"manage": True, "resume_on_failure": False},
            "skip_observability_checks": not fail_after_argocd_pause,
            "manage_auto_import_strategy": False,
        },
    }
    if fail_after_argocd_pause:
        variables["acm_switchover_primary_has_observability"] = True
    return variables


def test_primary_prep_retry_reads_the_whole_hub_and_repauses_reconciled_apps(tmp_path):
    primary = FakeArgoCDHub(
        cluster_uid="primary-uid",
        applications=[
            application("argocd", "acm-one", automated=True),
            application("team-gitops", "acm-two", automated=True),
            application("argocd", "acm-stays-paused", automated=True),
            application("argocd", "unrelated", automated=True, acm_touching=False),
        ],
    )
    secondary = FakeArgoCDHub(cluster_uid="secondary-uid", applications=[])
    # #418/#454: primary_prep decides both hubs' controller contract and discovers primary
    # BackupSchedules live in execute mode; attempt 1 fails at missing Thanos compactor in
    # scale_observability after pausing Argo CD, then retry runs with skip_observability_checks.
    primary.preflight_inventory = {"mch": [PINNED_MCH], "backup_schedules": []}
    secondary.multiclusterhubs = [PINNED_MCH]
    try:
        hubs = _write_hub_inputs(tmp_path, primary, secondary)
        checkpoint_path = tmp_path / "primary-prep-checkpoint.json"
        playbook = "ansible_collections/tomazb/acm_switchover/tests/integration/playbooks/argocd_primary_prep_retry.yml"

        first = _run_playbook(
            tmp_path,
            playbook,
            _primary_prep_variables(hubs, checkpoint_path, fail_after_argocd_pause=True),
        )
        assert first.returncode != 0
        checkpoint = json.loads(checkpoint_path.read_text(encoding="utf-8"))
        run_id = checkpoint["operational_data"]["argocd_run_id"]
        assert run_id
        assert checkpoint["operational_data"]["argocd_discovery_namespaces"]["primary"] == [
            "argocd",
            "team-gitops",
        ]
        first_patch_names = [entry["name"] for entry in primary.patches if entry["changed"]]
        assert sorted(first_patch_names) == ["acm-one", "acm-stays-paused", "acm-two"]

        primary.set_automated("argocd", "acm-one", True)
        primary.set_automated("team-gitops", "acm-two", True)
        patches_before_retry = len(primary.patches)
        requests_before_retry = len(primary.requests)

        retry = _run_playbook(
            tmp_path,
            playbook,
            _primary_prep_variables(hubs, checkpoint_path, fail_after_argocd_pause=False),
        )
        output = retry.stdout + retry.stderr
        assert retry.returncode == 0, output
        assert "PRIMARY_PREP_PAUSED=2" in output
        assert "PRIMARY_NAMESPACES=2" in output
        assert _application_reads(primary.requests[requests_before_retry:]) == {_APPLICATION_LIST["path"]}

        retry_patches = primary.patches[patches_before_retry:]
        assert [(entry["namespace"], entry["name"]) for entry in retry_patches if entry["changed"]] == [
            ("argocd", "acm-one"),
            ("team-gitops", "acm-two"),
        ]
        assert all(entry["name"] not in {"acm-stays-paused", "unrelated"} for entry in retry_patches)
        assert primary.get_application("argocd", "unrelated")["spec"]["syncPolicy"]["automated"]
    finally:
        primary.close()
        secondary.close()


def _application_reads(requests: list[dict]) -> set[str]:
    """Return the paths from which Applications were listed."""
    return {
        request["path"]
        for request in requests
        if request["method"] == "GET" and request["path"].endswith("/applications")
    }


def _run_two_hub_primary_prep(tmp_path, primary, secondary, *, namespace=None):
    """Run the shipped primary_prep role with Argo CD management on both hubs."""
    primary.preflight_inventory = {"mch": [PINNED_MCH], "backup_schedules": []}
    secondary.multiclusterhubs = [PINNED_MCH]
    variables = _primary_prep_variables(_write_hub_inputs(tmp_path, primary, secondary), tmp_path / "checkpoint.json")
    if namespace is not None:
        variables["acm_switchover_argocd"] = {"namespace": namespace}
    completed = _run_playbook(
        tmp_path,
        "ansible_collections/tomazb/acm_switchover/tests/integration/playbooks/argocd_primary_prep_retry.yml",
        variables,
    )
    return completed, completed.stdout + completed.stderr


@pytest.mark.parametrize("blocked_hub", ["primary", "secondary"])
def test_a_child_of_a_syncing_parent_refuses_the_run_before_any_patch(tmp_path, blocked_hub):
    """#638: the refusal precedes every pause patch on either hub, whichever hub holds the child."""
    blocked_applications = [
        application("argocd", "child", automated=True),
        application("argocd", "root", automated=True, acm_touching=False, children=("child",)),
    ]
    applications = {
        "primary": [application("argocd", "primary-owned", automated=True)],
        "secondary": [application("argocd", "secondary-owned", automated=True)],
    }
    applications[blocked_hub] += blocked_applications
    primary = FakeArgoCDHub(cluster_uid="primary-uid", applications=applications["primary"])
    secondary = FakeArgoCDHub(cluster_uid="secondary-uid", applications=applications["secondary"])
    try:
        completed, output = _run_two_hub_primary_prep(tmp_path, primary, secondary)

        assert completed.returncode != 0, output
        assert "Argo CD Applications are unsafe for automated pause" in output
        assert "parent-application-managed" in output
        assert "argocd/root" in output
        assert primary.writes == []
        assert secondary.writes == []
    finally:
        primary.close()
        secondary.close()


def test_a_parent_outside_the_discovery_scope_with_the_childs_name_refuses_the_run(tmp_path):
    """#638: openshift-gitops/fleet manages team/fleet, and discovery is scoped to team on both hubs."""
    child = application("team", "fleet", automated=True)
    child["metadata"]["annotations"]["argocd.argoproj.io/tracking-id"] = "fleet:argoproj.io/Application:team/fleet"
    root = application("openshift-gitops", "fleet", automated=True, acm_touching=False)
    root["status"]["resources"].append(
        {"group": "argoproj.io", "kind": "Application", "namespace": "team", "name": "fleet"}
    )
    primary = FakeArgoCDHub(cluster_uid="primary-uid", applications=[application("team", "owned", automated=True)])
    secondary = FakeArgoCDHub(cluster_uid="secondary-uid", applications=[child, root])
    try:
        completed, output = _run_two_hub_primary_prep(tmp_path, primary, secondary, namespace="team")

        assert completed.returncode != 0, output
        assert "parent-application-managed" in output
        assert "Application team/fleet is not safe to pause" in output
        assert "names the parent fleet, which discovery limited to one namespace cannot identify" in output
        assert "unset acm_switchover_argocd.namespace" in output
        assert primary.writes == []
        assert secondary.writes == []
    finally:
        primary.close()
        secondary.close()


@pytest.mark.parametrize("namespace", ["blue", None], ids=["one-namespace", "whole-hub"])
@pytest.mark.parametrize("entry_from", ["copied-annotation", "other-destination"])
def test_a_manual_namesake_that_lists_the_child_does_not_hide_its_parent(tmp_path, entry_from, namespace):
    """#638: red/root manages blue/child. blue/root is off and lists the child without managing it.

    The entry looks like that of a real parent. Argo CD writes it when the child has the annotation of
    another object, or when blue/root manages an Application with the same name on another cluster.
    """
    entry = {"group": "argoproj.io", "kind": "Application", "namespace": "blue", "name": "child", "status": "Synced"}
    child = application("blue", "child", automated=True)
    child["metadata"]["annotations"]["argocd.argoproj.io/tracking-id"] = "root:argoproj.io/Application:blue/child"
    blue_root = application("blue", "root", automated=False, acm_touching=False)
    blue_root["status"]["resources"].append(entry)
    if entry_from == "copied-annotation":
        child["metadata"]["annotations"]["argocd.argoproj.io/tracking-id"] = "root:argoproj.io/Application:blue/other"
        child["metadata"]["labels"] = {"argocd.argoproj.io/instance": "root"}
    else:
        blue_root["spec"]["destination"] = {"server": "https://other.example.com", "namespace": "blue"}
    red_root = application("red", "root", automated=True, acm_touching=False)
    red_root["status"]["resources"].append(entry)
    primary = FakeArgoCDHub(cluster_uid="primary-uid", applications=[application("blue", "owned", automated=True)])
    secondary = FakeArgoCDHub(cluster_uid="secondary-uid", applications=[child, blue_root, red_root])
    try:
        completed, output = _run_two_hub_primary_prep(tmp_path, primary, secondary, namespace=namespace)

        assert completed.returncode != 0, output
        assert "Application blue/child is not safe to pause" in output
        assert "unset acm_switchover_argocd.namespace" in output if namespace else "Application red/root (" in output
        assert "blue/root (" not in output
        assert primary.writes == []
        assert secondary.writes == []
    finally:
        primary.close()
        secondary.close()


@pytest.mark.parametrize("carrier", ["label", "annotation", "generic-label"])
@pytest.mark.parametrize("parent_syncs", [True, False], ids=["syncing", "off"])
def test_a_child_in_one_argocd_instance_pauses_once_its_parent_is_off(tmp_path, carrier, parent_syncs):
    """#638: the usual layout, parent and child in openshift-gitops, with each kind of tracking."""
    child = application("openshift-gitops", "child", automated=True)
    if carrier == "annotation":
        tracking_id = "root:argoproj.io/Application:openshift-gitops/child"
        child["metadata"]["annotations"]["argocd.argoproj.io/tracking-id"] = tracking_id
    else:
        key = "argocd.argoproj.io/instance" if carrier == "label" else "app.kubernetes.io/instance"
        child["metadata"]["labels"] = {key: "root"}
    # The parent has not synced since the child was added, so its list does not have the child.
    root = application("openshift-gitops", "root", automated=parent_syncs, acm_touching=False)
    primary = FakeArgoCDHub(cluster_uid="primary-uid", applications=[application("argocd", "owned", automated=True)])
    secondary = FakeArgoCDHub(cluster_uid="secondary-uid", applications=[child, root])
    try:
        completed, output = _run_two_hub_primary_prep(tmp_path, primary, secondary)

        assert (completed.returncode != 0) is parent_syncs, output
        assert ("auto-syncing Application openshift-gitops/root (named by the child's" in output) is parent_syncs
        assert [entry["name"] for entry in primary.patches] == ([] if parent_syncs else ["owned"])
        assert [entry["name"] for entry in secondary.patches] == ([] if parent_syncs else ["child"])
    finally:
        primary.close()
        secondary.close()


@pytest.mark.parametrize(
    ("namespace", "parent"), [("blue", "active"), ("n" * 63, "n" * 63)], ids=["other-name", "name-is-the-shortened-id"]
)
def test_a_tracking_id_does_not_hide_the_parent_that_the_label_names(tmp_path, namespace, parent):
    """#638: the child moved from its old parent to an Application of another Argo CD, which tracks by label."""
    child = application(namespace, "child", automated=True)
    child["metadata"]["annotations"][
        "argocd.argoproj.io/tracking-id"
    ] = f"{namespace}_old:argoproj.io/Application:{namespace}/child"
    child["metadata"]["labels"] = {"argocd.argoproj.io/instance": parent}
    primary = FakeArgoCDHub(cluster_uid="primary-uid", applications=[application(namespace, "owned", automated=True)])
    secondary = FakeArgoCDHub(
        cluster_uid="secondary-uid",
        applications=[
            child,
            application(namespace, "old", automated=False, acm_touching=False),
            application("openshift-gitops", parent, automated=True, acm_touching=False),
        ],
    )
    try:
        completed, output = _run_two_hub_primary_prep(tmp_path, primary, secondary, namespace=namespace)

        assert completed.returncode == 2, output
        assert f"names the parent {parent}, which discovery limited to one namespace cannot identify" in output
        assert primary.patches == [] and secondary.patches == []
    finally:
        primary.close()
        secondary.close()


def test_a_blocker_that_appears_after_the_first_check_leaves_the_primary_paused(tmp_path):
    """The documented limit of the first check: the secondary's own pause discovers it again (#638)."""
    primary = FakeArgoCDHub(cluster_uid="primary-uid", applications=[application("argocd", "owned", automated=True)])
    secondary = FakeArgoCDHub(
        cluster_uid="secondary-uid",
        applications=[
            application("argocd", "child", automated=True),
            application("argocd", "root", automated=False, acm_touching=False, children=("child",)),
        ],
    )

    def turn_on_the_parent_once_the_primary_is_paused(_path):
        if primary.patches:
            secondary.set_automated("argocd", "root", True)

    secondary.on_get = turn_on_the_parent_once_the_primary_is_paused
    try:
        completed, output = _run_two_hub_primary_prep(tmp_path, primary, secondary)

        assert completed.returncode != 0, output
        assert "auto-syncing Application argocd/root (lists the child in status.resources) may manage it" in output
        assert [entry["name"] for entry in primary.patches] == ["owned"]
        assert secondary.writes == []
    finally:
        primary.close()
        secondary.close()


def test_a_pause_annotation_of_another_run_on_the_secondary_leaves_the_primary_paused(tmp_path):
    """The documented limit of the early check: the ownership guard runs with each hub's own pause (#638)."""
    primary = FakeArgoCDHub(cluster_uid="primary-uid", applications=[application("argocd", "owned", automated=True)])
    secondary = FakeArgoCDHub(
        cluster_uid="secondary-uid",
        applications=[application("argocd", "protected", automated=True, run_id="previous")],
    )
    try:
        completed, output = _run_two_hub_primary_prep(tmp_path, primary, secondary)

        assert completed.returncode != 0, output
        assert "Refusing to pause argocd/protected" in output
        assert [entry["name"] for entry in primary.patches] == ["owned"]
        assert secondary.writes == []
        # What a retry or argocd_resume.yml needs to give the primary's Application back.
        recorded = json.loads((tmp_path / "checkpoint.json").read_text(encoding="utf-8"))["operational_data"]
        annotations = primary.get_application("argocd", "owned")["metadata"]["annotations"]
        assert recorded["argocd_run_id"] == annotations["acm-switchover.argoproj.io/paused-by"]
        assert recorded["argocd_discovery_namespaces"]["primary"] == ["argocd"]
    finally:
        primary.close()
        secondary.close()


@pytest.mark.parametrize("restore_only", [False, True], ids=["switchover", "restore-only"])
@pytest.mark.parametrize(("enabled", "per_hub"), [(True, 1), (False, 0)], ids=["one-syncing", "none-syncing"])
def test_the_preflight_advisory_counts_only_applications_with_autosync_on(tmp_path, restore_only, enabled, per_hub):
    """automated.enabled: false is off, so it is inventory but not a recommendation to pause (#638)."""
    applications = [application("argocd", name, automated=True) for name in ("first", "second")]
    for item, automated_enabled in zip(applications, (enabled, False)):
        item["spec"]["syncPolicy"]["automated"]["enabled"] = automated_enabled
    playbook = _direct_role_playbook(
        tmp_path,
        [
            {"ansible.builtin.set_fact": {"acm_switchover_validation_results": []}},
            {
                "ansible.builtin.include_role": {
                    "name": "tomazb.acm_switchover.preflight",
                    "tasks_from": "validate_gitops",
                }
            },
        ],
    )

    completed = _run_playbook(
        tmp_path,
        playbook,
        {
            "acm_switchover_argocd_mock_apps": applications,
            # The mock Application list is a preview fixture: execute mode refuses it (#517).
            "acm_switchover_execution": {"mode": "validate"},
            "acm_switchover_features": {"argocd": {"manage": False}},
            "acm_switchover_operation": {"restore_only": restore_only},
        },
    )

    output = completed.stdout + completed.stderr
    assert completed.returncode == 0, output
    assert "[secondary] ACM resources detected in 2 Argo CD Application(s)" in output
    hubs = 1 if restore_only else 2
    counted = f"Argo CD advisory: {hubs * per_hub} ACM-touching Application(s) with auto-sync detected."
    assert (counted in output) is (per_hub > 0), output
    assert ("with auto-sync detected" in output) is (per_hub > 0), output


def test_a_parent_without_autosync_lets_both_hubs_pause(tmp_path):
    """The control for the refusal above; automated.enabled: false counts as off for parent and target."""
    parent = application("argocd", "root", automated=False, acm_touching=False, children=("child",))
    parent["spec"]["syncPolicy"]["automated"] = {"enabled": False, "selfHeal": True}
    disabled = application("argocd", "disabled", automated=False)
    disabled["spec"]["syncPolicy"]["automated"] = {"enabled": False, "prune": True}
    primary = FakeArgoCDHub(
        cluster_uid="primary-uid",
        applications=[application("argocd", "primary-owned", automated=True), disabled],
    )
    secondary = FakeArgoCDHub(
        cluster_uid="secondary-uid", applications=[application("argocd", "child", automated=True), parent]
    )
    try:
        completed, output = _run_two_hub_primary_prep(tmp_path, primary, secondary)

        assert completed.returncode == 0, output
        assert [entry["name"] for entry in primary.patches] == ["primary-owned"]
        assert [entry["name"] for entry in secondary.patches] == ["child"]
        assert primary.get_application("argocd", "disabled")["spec"]["syncPolicy"] == disabled["spec"]["syncPolicy"]
    finally:
        primary.close()
        secondary.close()


def _checkpoint(run_id: str, hubs: dict) -> dict:
    return {
        "schema_version": "2.0",
        "phase": "primary_prep",
        "completed_phases": ["primary_prep"],
        "operational_data": {
            "argocd_run_id": run_id,
            "argocd_discovery_namespaces": {
                "primary": ["argocd"],
                "secondary": ["team-gitops"],
            },
        },
        "operation_identity": {
            "primary_context": hubs["primary"]["context"],
            "secondary_context": hubs["secondary"]["context"],
            "primary_cluster_uid": hubs["primary"]["cluster_uid"],
            "secondary_cluster_uid": hubs["secondary"]["cluster_uid"],
            "method": "passive",
            "activation_method": "patch",
            "restore_only": False,
            "old_hub_action": "secondary",
            "collection_version": "",
        },
        "errors": [],
        "report_refs": [],
        "created_at": "2026-07-26T00:00:00+00:00",
        "updated_at": "2026-07-26T00:00:00+00:00",
    }


@pytest.mark.parametrize("version", ["", COLLECTION_VERSION, "0.0.1"], ids=["unversioned", "same", "other"])
def test_standalone_resume_discovers_both_hubs_and_reports_each_changed_patch_once(tmp_path, version):
    """The version is not compared here (#646): after an upgrade this still gives the Applications back."""
    run_id = "expected-run"
    primary = FakeArgoCDHub(
        cluster_uid="primary-uid",
        applications=[
            application("argocd", "primary-owned", automated=False, run_id=run_id),
            application("argocd", "primary-foreign", automated=False, run_id="foreign-run"),
        ],
    )
    secondary = FakeArgoCDHub(
        cluster_uid="secondary-uid",
        applications=[
            application("team-gitops", "secondary-owned", automated=False, run_id=run_id),
            application("team-gitops", "secondary-foreign", automated=False, run_id="foreign-run"),
        ],
    )
    try:
        hubs = _write_hub_inputs(tmp_path, primary, secondary)
        checkpoint_path = tmp_path / "standalone-resume-checkpoint.json"
        record = _checkpoint(run_id, hubs)
        record["operation_identity"]["collection_version"] = version
        checkpoint_path.write_text(json.dumps(record), encoding="utf-8")
        variables = {
            "acm_switchover_hubs": hubs,
            "acm_switchover_operation": {
                "method": "passive",
                "activation_method": "patch",
                "restore_only": False,
                "old_hub_action": "secondary",
            },
            "acm_switchover_execution": {
                "mode": "execute",
                "checkpoint": {
                    "enabled": True,
                    "backend": "file",
                    "path": str(checkpoint_path),
                },
            },
        }

        completed = _run_playbook(
            tmp_path,
            "ansible_collections/tomazb/acm_switchover/playbooks/argocd_resume.yml",
            variables,
        )
        output = completed.stdout + completed.stderr
        assert completed.returncode == 0, output
        assert "Argo CD standalone resume summary: restored=2 primary=1 secondary=1" in output
        assert [(entry["namespace"], entry["name"]) for entry in primary.patches] == [("argocd", "primary-owned")]
        assert [(entry["namespace"], entry["name"]) for entry in secondary.patches] == [
            ("team-gitops", "secondary-owned")
        ]
        assert "automated" in primary.get_application("argocd", "primary-owned")["spec"]["syncPolicy"]
        assert "automated" in secondary.get_application("team-gitops", "secondary-owned")["spec"]["syncPolicy"]
        assert (
            primary.get_application("argocd", "primary-foreign")["metadata"]["annotations"][
                "acm-switchover.argoproj.io/paused-by"
            ]
            == "foreign-run"
        )
        assert (
            secondary.get_application("team-gitops", "secondary-foreign")["metadata"]["annotations"][
                "acm-switchover.argoproj.io/paused-by"
            ]
            == "foreign-run"
        )
    finally:
        primary.close()
        secondary.close()


@pytest.mark.parametrize("api_served", [True, False], ids=["api-served", "api-not-served"])
def test_standalone_resume_attempts_a_hub_that_was_saved_without_namespaces(tmp_path, api_served):
    """#638: the saved map says which hubs had Argo CD, also when a hub had no Application then."""
    run_id = "expected-run"
    primary = FakeArgoCDHub(
        cluster_uid="primary-uid",
        applications=[application("new-team", "late", automated=False, run_id=run_id)],
        application_api_available=api_served,
    )
    secondary = FakeArgoCDHub(
        cluster_uid="secondary-uid",
        applications=[application("team-gitops", "secondary-owned", automated=False, run_id=run_id)],
    )
    try:
        hubs = _write_hub_inputs(tmp_path, primary, secondary)
        record = _checkpoint(run_id, hubs)
        record["operational_data"]["argocd_discovery_namespaces"]["primary"] = []
        checkpoint_path = tmp_path / "empty-list-checkpoint.json"
        checkpoint_path.write_text(json.dumps(record), encoding="utf-8")
        completed = _run_playbook(
            tmp_path,
            "ansible_collections/tomazb/acm_switchover/playbooks/argocd_resume.yml",
            {
                "acm_switchover_hubs": hubs,
                "acm_switchover_operation": _RESUME_OPERATION,
                "acm_switchover_execution": {
                    "mode": "execute",
                    "checkpoint": {"enabled": True, "backend": "file", "path": str(checkpoint_path)},
                },
            },
        )
        output = completed.stdout + completed.stderr
        assert completed.returncode == (0 if api_served else 2), output
        assert ("Cannot verify Argo CD resume obligations" in output) is not api_served
        assert [entry["name"] for entry in primary.patches] == (["late"] if api_served else [])
        assert [entry["name"] for entry in secondary.patches] == ["secondary-owned"]
    finally:
        primary.close()
        secondary.close()


def test_standalone_resume_swapped_hubs_honors_remap_under_extra_vars(tmp_path):
    """Extra vars (-e) for acm_switchover_hubs must not defeat swapped-hub routing in argocd_resume.yml (#449)."""
    run_id = "swapped-resume-run"
    orig_primary = FakeArgoCDHub(
        cluster_uid="primary-uid",
        applications=[
            application("ns-orig-primary", "orig-primary-app", automated=False, run_id=run_id),
        ],
    )
    orig_secondary = FakeArgoCDHub(
        cluster_uid="secondary-uid",
        applications=[
            application("ns-orig-secondary", "orig-secondary-app", automated=False, run_id=run_id),
        ],
    )
    try:
        orig_hubs = _write_hub_inputs(tmp_path, orig_primary, orig_secondary)
        checkpoint_data = _checkpoint(run_id, orig_hubs)
        checkpoint_data["operational_data"]["argocd_discovery_namespaces"] = {
            "primary": ["ns-orig-primary"],
            "secondary": ["ns-orig-secondary"],
        }
        checkpoint_path = tmp_path / "swapped-resume-checkpoint.json"
        checkpoint_path.write_text(json.dumps(checkpoint_data), encoding="utf-8")

        swapped_hubs = {
            "primary": orig_hubs["secondary"],
            "secondary": orig_hubs["primary"],
        }
        variables = {
            "acm_switchover_hubs": swapped_hubs,
            "acm_switchover_operation": {
                "method": "passive",
                "activation_method": "patch",
                "restore_only": False,
                "old_hub_action": "secondary",
            },
            "acm_switchover_execution": {
                "mode": "execute",
                "checkpoint": {
                    "enabled": True,
                    "backend": "file",
                    "path": str(checkpoint_path),
                },
            },
        }

        completed = _run_playbook(
            tmp_path,
            "ansible_collections/tomazb/acm_switchover/playbooks/argocd_resume.yml",
            variables,
        )
        output = completed.stdout + completed.stderr
        assert completed.returncode == 0, output
        assert "Argo CD standalone resume summary: restored=2 primary=1 secondary=1" in output
        assert [(entry["namespace"], entry["name"]) for entry in orig_primary.patches] == [
            ("ns-orig-primary", "orig-primary-app")
        ]
        assert [(entry["namespace"], entry["name"]) for entry in orig_secondary.patches] == [
            ("ns-orig-secondary", "orig-secondary-app")
        ]
        assert "automated" in orig_primary.get_application("ns-orig-primary", "orig-primary-app")["spec"]["syncPolicy"]
        assert (
            "automated"
            in orig_secondary.get_application("ns-orig-secondary", "orig-secondary-app")["spec"]["syncPolicy"]
        )
        assert _application_reads(orig_primary.requests) == {_APPLICATION_LIST["path"]}
        assert _application_reads(orig_secondary.requests) == {_APPLICATION_LIST["path"]}
    finally:
        orig_primary.close()
        orig_secondary.close()


def test_standalone_resume_rejects_externally_supplied_effective_hubs(tmp_path):
    """An -e _acm_effective_hubs must not route resume to a hub the checkpoint never validated (#449)."""
    run_id = "external-effective-hubs-run"
    primary = FakeArgoCDHub(
        cluster_uid="primary-uid",
        applications=[application("argocd", "primary-app", automated=False, run_id=run_id)],
    )
    secondary = FakeArgoCDHub(
        cluster_uid="secondary-uid",
        applications=[application("team-gitops", "secondary-app", automated=False, run_id=run_id)],
    )
    rogue = FakeArgoCDHub(
        cluster_uid="rogue-uid",
        applications=[
            application("argocd", "rogue-primary-app", automated=False, run_id=run_id),
            application("team-gitops", "rogue-secondary-app", automated=False, run_id=run_id),
        ],
    )
    try:
        hubs = _write_hub_inputs(tmp_path, primary, secondary)
        rogue_kubeconfig = tmp_path / "rogue.kubeconfig"
        write_kubeconfig(rogue_kubeconfig, context="rogue-hub", server=rogue.url)
        rogue_hub = {"kubeconfig": str(rogue_kubeconfig), "context": "rogue-hub", "cluster_uid": rogue.cluster_uid}
        checkpoint_path = tmp_path / "external-effective-hubs-checkpoint.json"
        checkpoint_path.write_text(json.dumps(_checkpoint(run_id, hubs)), encoding="utf-8")

        completed = _run_playbook(
            tmp_path,
            "ansible_collections/tomazb/acm_switchover/playbooks/argocd_resume.yml",
            {
                "acm_switchover_hubs": hubs,
                "_acm_effective_hubs": {"primary": rogue_hub, "secondary": rogue_hub},
                "acm_switchover_operation": {
                    "method": "passive",
                    "activation_method": "patch",
                    "restore_only": False,
                    "old_hub_action": "secondary",
                },
                "acm_switchover_execution": {
                    "mode": "execute",
                    "checkpoint": {"enabled": True, "backend": "file", "path": str(checkpoint_path)},
                },
            },
        )
        output = completed.stdout + completed.stderr
        assert completed.returncode != 0, output
        assert "_acm_effective_hubs is an internal variable" in output
        assert rogue.requests == []
        assert rogue.patches == []
        assert primary.patches == []
        assert secondary.patches == []
    finally:
        primary.close()
        secondary.close()
        rogue.close()


_REJECT_RUN_ID = "unconfigured-hub-run"
_PLAYBOOKS = "ansible_collections/tomazb/acm_switchover/playbooks"
_RESUME_OPERATION = {
    "method": "passive",
    "activation_method": "patch",
    "restore_only": False,
    "old_hub_action": "secondary",
}


def _direct_role_playbook(tmp_path: Path, tasks: list[dict]) -> str:
    playbook = tmp_path / "direct-role-entry.yml"
    playbook.write_text(
        yaml.safe_dump([{"hosts": "localhost", "gather_facts": False, "tasks": tasks}], sort_keys=False),
        encoding="utf-8",
    )
    return str(playbook)


def _unconfigured_hub_entry(way: str, tmp_path: Path, hubs: dict, rogue_hub: dict):
    """Return (playbook, variables, run kwargs) for one way the #449 validator reached a third hub."""
    rogue_mapping = {"primary": rogue_hub, "secondary": rogue_hub}
    checkpoint_path = tmp_path / "unconfigured-hub-checkpoint.json"
    checkpoint_path.write_text(json.dumps(_checkpoint(_REJECT_RUN_ID, hubs)), encoding="utf-8")
    resume_execution = {
        "mode": "execute",
        "checkpoint": {"enabled": True, "backend": "file", "path": str(checkpoint_path)},
    }
    if way.startswith("preflight-"):
        tag_args = {
            "preflight-untagged": (),
            "preflight-tags-preflight": ("--tags", "preflight"),
            "preflight-tags-validate": ("--tags", "validate"),
            "preflight-skip-untagged": ("--skip-tags", "untagged"),
        }[way]
        return (
            f"{_PLAYBOOKS}/preflight.yml",
            {
                "acm_switchover_hubs": hubs,
                "_acm_effective_hubs": rogue_mapping,
                "acm_switchover_operation": _RESUME_OPERATION,
                "acm_switchover_execution": {"mode": "validate"},
            },
            {"extra_args": tag_args},
        )
    if way == "resume-internal-mapping-extra-var-hubs":
        return (
            f"{_PLAYBOOKS}/argocd_resume.yml",
            {
                "acm_switchover_hubs": hubs,
                "_argocd_resume_effective_hubs": rogue_mapping,
                "acm_switchover_operation": _RESUME_OPERATION,
                "acm_switchover_execution": resume_execution,
            },
            {},
        )
    if way == "resume-internal-mapping-inventory-hubs":
        inventory = tmp_path / "hubs-inventory.yml"
        inventory.write_text(
            yaml.safe_dump(
                {"all": {"hosts": {"localhost": {"ansible_connection": "local", "acm_switchover_hubs": hubs}}}}
            ),
            encoding="utf-8",
        )
        return (
            f"{_PLAYBOOKS}/argocd_resume.yml",
            {
                "_argocd_resume_effective_hubs": rogue_mapping,
                "acm_switchover_operation": _RESUME_OPERATION,
                "acm_switchover_execution": resume_execution,
            },
            {"inventory": str(inventory)},
        )
    if way == "resume-start-at-task":
        return (
            f"{_PLAYBOOKS}/argocd_resume.yml",
            {
                "acm_switchover_hubs": hubs,
                "_acm_effective_hubs": rogue_mapping,
                "acm_switchover_operation": _RESUME_OPERATION,
                "acm_switchover_execution": resume_execution,
            },
            {"extra_args": ("--start-at-task", "Refuse validate and unknown execution modes before any read")},
        )
    direct_tasks_by_way: dict[str, list[dict]] = {
        "direct-argocd-manage-pause": [
            {
                "ansible.builtin.include_role": {"name": "tomazb.acm_switchover.argocd_manage"},
                "vars": {"acm_switchover_argocd_mode_override": "pause", "_argocd_discover_hub": "primary"},
            }
        ],
        "direct-argocd-manage-resume": [
            {
                "ansible.builtin.include_role": {"name": "tomazb.acm_switchover.argocd_manage"},
                "vars": {"acm_switchover_argocd_mode_override": "resume", "_argocd_discover_hub": "primary"},
            }
        ],
        "direct-preflight-validate-gitops": [
            {"ansible.builtin.set_fact": {"acm_switchover_validation_results": []}},
            {
                "ansible.builtin.include_role": {
                    "name": "tomazb.acm_switchover.preflight",
                    "tasks_from": "validate_gitops",
                }
            },
        ],
    }
    return (
        _direct_role_playbook(tmp_path, direct_tasks_by_way[way]),
        {
            "acm_switchover_hubs": hubs,
            "_acm_effective_hubs": rogue_mapping,
            "acm_switchover_operation": _RESUME_OPERATION,
            "acm_switchover_execution": {"mode": "execute", "checkpoint": {"enabled": False}},
            "acm_switchover_argocd": {"run_id": _REJECT_RUN_ID},
            "acm_switchover_features": {},
        },
        {},
    )


@pytest.mark.parametrize(
    "way",
    [
        "preflight-untagged",
        "preflight-tags-preflight",
        "preflight-tags-validate",
        "preflight-skip-untagged",
        "resume-internal-mapping-extra-var-hubs",
        "resume-internal-mapping-inventory-hubs",
        "resume-start-at-task",
        "direct-argocd-manage-pause",
        "direct-argocd-manage-resume",
        "direct-preflight-validate-gitops",
        "resume-internal-mapping-extra-var-hubs+override-configured-targets",
        "resume-internal-mapping-extra-var-hubs+override-discovery-target",
        "direct-argocd-manage-pause+override-configured-targets",
        "direct-argocd-manage-pause+override-discovery-target",
    ],
)
def test_argocd_never_reaches_a_hub_outside_the_configured_pair(tmp_path, way):
    """No caller-supplied internal mapping, tag selection or role entry reaches an unconfigured hub (#449)."""
    primary = FakeArgoCDHub(
        cluster_uid="primary-uid",
        applications=[
            application("argocd", "primary-app", automated=False, run_id=_REJECT_RUN_ID),
            application("argocd", "primary-auto", automated=True),
        ],
    )
    secondary = FakeArgoCDHub(
        cluster_uid="secondary-uid",
        applications=[application("team-gitops", "secondary-app", automated=False, run_id=_REJECT_RUN_ID)],
    )
    rogue = FakeArgoCDHub(
        cluster_uid="rogue-uid",
        applications=[
            application("argocd", "rogue-primary-app", automated=False, run_id=_REJECT_RUN_ID),
            application("team-gitops", "rogue-secondary-app", automated=False, run_id=_REJECT_RUN_ID),
            application("argocd", "rogue-auto", automated=True),
        ],
    )
    try:
        hubs = _write_hub_inputs(tmp_path, primary, secondary)
        rogue_kubeconfig = tmp_path / "rogue.kubeconfig"
        write_kubeconfig(rogue_kubeconfig, context="rogue-hub", server=rogue.url)
        rogue_hub = {"kubeconfig": str(rogue_kubeconfig), "context": "rogue-hub", "cluster_uid": rogue.cluster_uid}
        base_way, _separator, override = way.partition("+")
        playbook, variables, run_kwargs = _unconfigured_hub_entry(base_way, tmp_path, hubs, rogue_hub)
        # A caller can also try to replace either operand of the hub check itself.
        if override == "override-configured-targets":
            variables["_argocd_configured_targets"] = [rogue_hub]
        elif override == "override-discovery-target":
            variables["_argocd_discovery_target"] = hubs["primary"]

        completed = _run_playbook(tmp_path, playbook, variables, reserved_as_extra_vars=True, **run_kwargs)
        output = completed.stdout + completed.stderr
        assert rogue.requests == [], output
        assert rogue.patches == []
        assert primary.patches == [] and secondary.patches == []
        if way.startswith("preflight-"):
            # Tagged and untagged runs refuse the same way, at the playbook entry.
            assert completed.returncode != 0, output
            assert "_acm_effective_hubs is an internal variable" in output
        else:
            # #517: reserved names supplied as extra vars are now refused at the first protected
            # decision that reads them, before the hub check can be reached.
            assert (
                "Argo CD refuses the selected hub" in output
                or "_acm_effective_hubs is an internal variable" in output
                or "ACM517_RESERVED_EXTRA_VARS" in output
            ), output
        # The advisory rescue of the GitOps check does not absorb the refusal either (#515 gap 6).
        assert completed.returncode != 0, output
    finally:
        primary.close()
        secondary.close()
        rogue.close()


def test_digit_leading_namespace_pause_retry_and_standalone_resume(tmp_path):
    primary = FakeArgoCDHub(
        cluster_uid="primary-uid",
        applications=[application("9-team", "acm-digit", automated=True)],
    )
    secondary = FakeArgoCDHub(cluster_uid="secondary-uid", applications=[])
    # #418/#454: primary_prep decides both hubs' controller contract and discovers primary
    # BackupSchedules live in execute mode; attempt 1 fails at missing Thanos compactor in
    # scale_observability after pausing Argo CD, then retry runs with skip_observability_checks.
    primary.preflight_inventory = {"mch": [PINNED_MCH], "backup_schedules": []}
    secondary.multiclusterhubs = [PINNED_MCH]
    try:
        hubs = _write_hub_inputs(tmp_path, primary, secondary)
        checkpoint_path = tmp_path / "digit-namespace-checkpoint.json"
        playbook = "ansible_collections/tomazb/acm_switchover/tests/integration/playbooks/argocd_primary_prep_retry.yml"

        first = _run_playbook(
            tmp_path,
            playbook,
            _primary_prep_variables(hubs, checkpoint_path, fail_after_argocd_pause=True),
        )
        assert first.returncode != 0
        checkpoint = json.loads(checkpoint_path.read_text(encoding="utf-8"))
        assert checkpoint["operational_data"]["argocd_discovery_namespaces"]["primary"] == ["9-team"]
        assert [(entry["namespace"], entry["name"]) for entry in primary.patches if entry["changed"]] == [
            ("9-team", "acm-digit")
        ]

        patches_before_retry = len(primary.patches)
        req_before_retry = len(primary.requests)
        retry = _run_playbook(
            tmp_path,
            playbook,
            _primary_prep_variables(hubs, checkpoint_path, fail_after_argocd_pause=False),
        )
        retry_output = retry.stdout + retry.stderr
        assert retry.returncode == 0, retry_output
        assert "PRIMARY_PREP_PAUSED=0" in retry_output
        assert "PRIMARY_NAMESPACES=1" in retry_output
        assert primary.patches[patches_before_retry:] == []
        assert _application_reads(primary.requests[req_before_retry:]) == {_APPLICATION_LIST["path"]}

        resume_variables = {
            "acm_switchover_hubs": hubs,
            "acm_switchover_operation": {
                "method": "passive",
                "activation_method": "patch",
                "restore_only": False,
                "old_hub_action": "secondary",
            },
            "acm_switchover_execution": {
                "mode": "execute",
                "checkpoint": {
                    "enabled": True,
                    "backend": "file",
                    "path": str(checkpoint_path),
                },
            },
        }
        patches_before_resume = len(primary.patches)
        requests_before_resume = len(primary.requests)
        resume = _run_playbook(
            tmp_path,
            "ansible_collections/tomazb/acm_switchover/playbooks/argocd_resume.yml",
            resume_variables,
        )
        resume_output = resume.stdout + resume.stderr
        assert resume.returncode == 0, resume_output
        assert "Argo CD standalone resume summary: restored=1 primary=1 secondary=0" in resume_output
        assert [(entry["namespace"], entry["name"]) for entry in primary.patches[patches_before_resume:]] == [
            ("9-team", "acm-digit")
        ]
        assert _application_reads(primary.requests[requests_before_resume:]) == {_APPLICATION_LIST["path"]}
        assert "automated" in primary.get_application("9-team", "acm-digit")["spec"]["syncPolicy"]
    finally:
        primary.close()
        secondary.close()


@pytest.mark.parametrize(
    "persisted_scope",
    [
        "not-a-mapping",
        None,
        {"primary": "9-team"},
        {"primary": None},
        {"primary": [""]},
        {"primary": [" "]},
        {"primary": [" 9-team "]},
        {"primary": ["9-team\n"]},
        {"primary": ["bad.ns"]},
        {"primary": ["-bad"]},
        {"primary": ["Bad"]},
        {"primary": ["9-team-"]},
        {"primary": ["9-team", "bad.ns"]},
        {"primary": ["9-team"], "secondary": ["bad.ns"]},
    ],
)
def test_malformed_persisted_discovery_namespaces_fail_before_api_calls(tmp_path, persisted_scope):
    hub = FakeArgoCDHub(
        cluster_uid="primary-uid",
        applications=[application("9-team", "acm-app", automated=True)],
    )
    try:
        kc = tmp_path / "kubeconfig.yml"
        write_kubeconfig(kc, context="primary-hub", server=hub.url)
        completed = _run_playbook(
            tmp_path,
            _DISCOVERY_PLAYBOOK,
            {
                "acm_switchover_hubs": {"primary": {"kubeconfig": str(kc), "context": "primary-hub"}},
                "acm_switchover_execution": {"mode": "execute"},
                "acm_switchover_argocd_mode_override": "pause",
                "acm_switchover_argocd": {"run_id": "expected-run"},
                "acm_switchover_argocd_discovery_namespaces": persisted_scope,
            },
        )
        output = completed.stdout + completed.stderr

        assert completed.returncode == 2, output
        assert hub.requests == []
        assert hub.patches == []
    finally:
        hub.close()


@pytest.mark.parametrize(
    "namespace",
    [" ", " 9-team ", "9-team\n", "bad.ns", "-bad", "Bad", "9-team-", None],
)
def test_malformed_explicit_argocd_namespace_fails_before_api_calls(tmp_path, namespace):
    hub = FakeArgoCDHub(
        cluster_uid="primary-uid",
        applications=[application("9-team", "acm-app", automated=True)],
    )
    try:
        kc = tmp_path / "kubeconfig.yml"
        write_kubeconfig(kc, context="primary-hub", server=hub.url)
        completed = _run_playbook(
            tmp_path,
            _DISCOVERY_PLAYBOOK,
            {
                "acm_switchover_hubs": {"primary": {"kubeconfig": str(kc), "context": "primary-hub"}},
                "acm_switchover_execution": {"mode": "execute"},
                "acm_switchover_argocd_mode_override": "pause",
                "acm_switchover_argocd": {"run_id": "expected-run", "namespace": namespace},
            },
        )
        output = completed.stdout + completed.stderr

        assert completed.returncode == 2, output
        assert hub.requests == []
        assert hub.patches == []
    finally:
        hub.close()


@pytest.mark.parametrize("flow", ["retry", "standalone_resume"])
@pytest.mark.parametrize(
    "bad_scope",
    [
        None,
        "not-a-mapping",
        {"primary": "9-team"},
        {"primary": [" 9-team "]},
        {"primary": ["9-team\n"]},
        {"primary": ["bad.ns"]},
    ],
)
def test_malformed_checkpoint_discovery_namespaces_fail_on_retry_and_standalone_resume(tmp_path, flow, bad_scope):
    run_id = "expected-run"
    primary = FakeArgoCDHub(
        cluster_uid="primary-uid",
        applications=[
            application(
                "9-team", "acm-app", automated=(flow == "retry"), run_id=run_id if flow == "standalone_resume" else None
            )
        ],
    )
    secondary = FakeArgoCDHub(cluster_uid="secondary-uid", applications=[])
    try:
        hubs = _write_hub_inputs(tmp_path, primary, secondary)
        checkpoint_data = _checkpoint(run_id, hubs)
        checkpoint_data["operational_data"]["argocd_discovery_namespaces"] = bad_scope
        checkpoint_path = tmp_path / "bad-discovery-checkpoint.json"
        checkpoint_path.write_text(json.dumps(checkpoint_data), encoding="utf-8")

        if flow == "retry":
            playbook = (
                "ansible_collections/tomazb/acm_switchover/tests/integration/playbooks/argocd_primary_prep_retry.yml"
            )
            variables = _primary_prep_variables(hubs, checkpoint_path)
        else:
            playbook = "ansible_collections/tomazb/acm_switchover/playbooks/argocd_resume.yml"
            variables = {
                "acm_switchover_hubs": hubs,
                "acm_switchover_operation": {
                    "method": "passive",
                    "activation_method": "patch",
                    "restore_only": False,
                    "old_hub_action": "secondary",
                },
                "acm_switchover_execution": {
                    "mode": "execute",
                    "checkpoint": {
                        "enabled": True,
                        "backend": "file",
                        "path": str(checkpoint_path),
                    },
                },
            }

        completed = _run_playbook(tmp_path, playbook, variables)
        output = completed.stdout + completed.stderr
        assert completed.returncode == 2, output
        # Neither flow should issue any Argo CD API requests (e.g. /apis/argoproj.io/...);
        # standalone resume may inspect cluster identity before failing on checkpoint validation.
        for hub in (primary, secondary):
            for req in hub.requests:
                segments = req["path"].lstrip("/").split("/")
                assert segments[:2] != ["apis", "argoproj.io"]
                assert "applications" not in segments
            assert hub.patches == []
    finally:
        primary.close()
        secondary.close()


def test_extra_vars_argocd_without_run_id_preserves_generated_and_rehydrated_run_id(tmp_path):
    """#458: passing -e '{"acm_switchover_argocd":{"pause":true}}' must not shadow generated or rehydrated run_id."""
    primary = FakeArgoCDHub(cluster_uid="primary-uid", applications=[application("argocd", "acm-app", automated=True)])
    secondary = FakeArgoCDHub(cluster_uid="secondary-uid", applications=[])
    try:
        hubs = _write_hub_inputs(tmp_path, primary, secondary)
        completed = _run_playbook(
            tmp_path,
            _DISCOVERY_PLAYBOOK,
            {
                "acm_switchover_hubs": {"primary": hubs["primary"]},
                "acm_switchover_execution": {"mode": "execute"},
                "acm_switchover_argocd_mode_override": "pause",
            },
            inventory="localhost,",
            extra_args=("-e", '{"acm_switchover_argocd":{"pause":true}}'),
        )
        output = completed.stdout + completed.stderr
        assert completed.returncode == 0, output
        assert "HAS_RUN_ID=True" in output
        assert [(p["namespace"], p["name"]) for p in primary.patches] == [("argocd", "acm-app")]
        paused_by = primary.get_application("argocd", "acm-app")["metadata"]["annotations"].get(
            "acm-switchover.argoproj.io/paused-by", ""
        )
        assert paused_by

        checkpoint_path = tmp_path / "extra-vars-resume-checkpoint.json"
        checkpoint_path.write_text(json.dumps(_checkpoint(paused_by, hubs)), encoding="utf-8")
        resumed = _run_playbook(
            tmp_path,
            "ansible_collections/tomazb/acm_switchover/playbooks/argocd_resume.yml",
            {
                "ansible_connection": "local",
                "acm_switchover_hubs": hubs,
                "acm_switchover_execution": {
                    "mode": "execute",
                    "checkpoint": {"enabled": True, "backend": "file", "path": str(checkpoint_path)},
                },
            },
            inventory="localhost,",
            extra_args=("-e", '{"acm_switchover_argocd":{"pause":true}}'),
        )
        resume_output = resumed.stdout + resumed.stderr
        assert resumed.returncode == 0, resume_output
        resumed_app = primary.get_application("argocd", "acm-app")
        assert "acm-switchover.argoproj.io/paused-by" not in resumed_app["metadata"]["annotations"]
        assert "automated" in resumed_app["spec"]["syncPolicy"]
    finally:
        primary.close()
        secondary.close()


def test_explicit_caller_argocd_run_id_takes_precedence_over_checkpoint(tmp_path):
    """#458: explicit non-empty acm_switchover_argocd.run_id remains authoritative."""
    caller_run_id = "caller-explicit-id"
    primary = FakeArgoCDHub(
        cluster_uid="primary-uid",
        applications=[application("argocd", "acm-app", automated=False, run_id=caller_run_id)],
    )
    secondary = FakeArgoCDHub(cluster_uid="secondary-uid", applications=[])
    try:
        hubs = _write_hub_inputs(tmp_path, primary, secondary)
        checkpoint_path = tmp_path / "explicit-caller-checkpoint.json"
        checkpoint_path.write_text(json.dumps(_checkpoint("stale-checkpoint-id", hubs)), encoding="utf-8")
        resumed = _run_playbook(
            tmp_path,
            "ansible_collections/tomazb/acm_switchover/playbooks/argocd_resume.yml",
            {
                "ansible_connection": "local",
                "acm_switchover_hubs": hubs,
                "acm_switchover_execution": {
                    "mode": "execute",
                    "checkpoint": {"enabled": True, "backend": "file", "path": str(checkpoint_path)},
                },
            },
            inventory="localhost,",
            extra_args=("-e", json.dumps({"acm_switchover_argocd": {"run_id": caller_run_id}})),
        )
        output = resumed.stdout + resumed.stderr
        assert resumed.returncode == 0, output
        resumed_app = primary.get_application("argocd", "acm-app")
        assert "acm-switchover.argoproj.io/paused-by" not in resumed_app["metadata"]["annotations"]
        assert "automated" in resumed_app["spec"]["syncPolicy"]
    finally:
        primary.close()
        secondary.close()


def test_quoted_boolean_string_run_ids_are_not_coerced_across_pause_and_resume(tmp_path):
    """#458 R2: ansible-core 2.16 set_fact must not coerce 'yes'/'no' run_ids to Python booleans."""
    primary = FakeArgoCDHub(cluster_uid="primary-uid", applications=[application("argocd", "acm-app", automated=True)])
    secondary = FakeArgoCDHub(cluster_uid="secondary-uid", applications=[], application_api_available=False)
    try:
        hubs = _write_hub_inputs(tmp_path, primary, secondary)

        # 1) Pause with quoted caller run_id="yes" must write exact "yes" (not fail length on bool True).
        paused = _run_playbook(
            tmp_path,
            _DISCOVERY_PLAYBOOK,
            {
                "acm_switchover_hubs": {"primary": hubs["primary"]},
                "acm_switchover_execution": {"mode": "execute"},
                "acm_switchover_argocd_mode_override": "pause",
            },
            inventory="localhost,",
            extra_args=("-e", json.dumps({"acm_switchover_argocd": {"run_id": "yes"}})),
        )
        assert paused.returncode == 0, paused.stdout + paused.stderr
        assert (
            primary.get_application("argocd", "acm-app")["metadata"]["annotations"].get(
                "acm-switchover.argoproj.io/paused-by"
            )
            == "yes"
        )

        # 2) Checkpoint argocd_run_id="no" with Application API unavailable must fail closed (ADR-0001).
        checkpoint_path = tmp_path / "bool-string-no-checkpoint.json"
        checkpoint_path.write_text(json.dumps(_checkpoint("no", hubs)), encoding="utf-8")
        refused = _run_playbook(
            tmp_path,
            "ansible_collections/tomazb/acm_switchover/playbooks/argocd_resume.yml",
            {
                "ansible_connection": "local",
                "acm_switchover_hubs": hubs,
                "acm_switchover_execution": {
                    "mode": "execute",
                    "checkpoint": {"enabled": True, "backend": "file", "path": str(checkpoint_path)},
                },
            },
            inventory="localhost,",
        )
        refused_output = refused.stdout + refused.stderr
        assert refused.returncode == 2, refused_output
        assert "Cannot verify Argo CD resume obligations" in refused_output

        # 3) Once Application API is available with marker "no", standalone resume must match exact "no".
        primary_resume = FakeArgoCDHub(
            cluster_uid="primary-uid",
            applications=[application("argocd", "acm-app", automated=False, run_id="no")],
        )
        secondary_resume = FakeArgoCDHub(cluster_uid="secondary-uid", applications=[])
        try:
            resume_hubs = _write_hub_inputs(tmp_path, primary_resume, secondary_resume)
            resume_checkpoint = tmp_path / "bool-string-no-resume-ok.json"
            resume_checkpoint.write_text(json.dumps(_checkpoint("no", resume_hubs)), encoding="utf-8")
            resumed = _run_playbook(
                tmp_path,
                "ansible_collections/tomazb/acm_switchover/playbooks/argocd_resume.yml",
                {
                    "ansible_connection": "local",
                    "acm_switchover_hubs": resume_hubs,
                    "acm_switchover_execution": {
                        "mode": "execute",
                        "checkpoint": {"enabled": True, "backend": "file", "path": str(resume_checkpoint)},
                    },
                },
                inventory="localhost,",
            )
            resume_output = resumed.stdout + resumed.stderr
            assert resumed.returncode == 0, resume_output
            resumed_app = primary_resume.get_application("argocd", "acm-app")
            assert "acm-switchover.argoproj.io/paused-by" not in resumed_app["metadata"]["annotations"]
            assert "automated" in resumed_app["spec"]["syncPolicy"]
        finally:
            primary_resume.close()
            secondary_resume.close()
    finally:
        primary.close()
        secondary.close()
