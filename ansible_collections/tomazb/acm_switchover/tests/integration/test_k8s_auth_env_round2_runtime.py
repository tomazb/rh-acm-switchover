# SPDX-License-Identifier: MIT
"""#669 round 2: K8S_AUTH_* supplied through the ``environment`` keyword, inherited error
handling, verbose module commands, and reports after a late refusal.

Every case runs the shipped tasks with real ``ansible-playbook`` against local recording
servers, with synthetic credentials only. A refusal sends no request to any server, writes no
checkpoint and never prints the synthetic secret, not even under ``-vvv``.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from ansible_collections.tomazb.acm_switchover.tests.integration.argocd_fake_api import FakeArgoCDHub
from ansible_collections.tomazb.acm_switchover.tests.integration.test_k8s_auth_env_refusal_runtime import (
    CHECK_TASK,
    COLLECTION,
    REFUSAL,
    SECRET,
    _assert_refused,
    _Output,
    _run,
    _statuses,
    _tasks,
    _url,
    _variables,
    recording_hubs,
)

BARRIER_TASK = "Enter checkpointed phase"
STANDALONE_TASK = "Enter the standalone decommission checkpoint phase"
PROOF_TASK = "Prove the checkpoint-bound identity of both hubs before the failure-rescue writes"
LATE_START = "Assess completed Backup continuity before workflow entry"
REPORTS = {"switchover": "switchover-report.json", "restore_only": "restore-only-report.json"}


@pytest.fixture
def hubs():
    with recording_hubs() as servers:
        yield servers


def _shipped_task(relative: str, name: str) -> dict:
    """The shipped task called ``name`` in ``relative``, searched through blocks, rescues and always."""

    def walk(tasks):
        for task in tasks or []:
            if task.get("name") == name and "block" not in task:
                yield task
            for section in ("block", "rescue", "always"):
                yield from walk(task.get(section))

    document = yaml.safe_load((COLLECTION / relative).read_text(encoding="utf-8"))
    tasks = (
        document[0].get("tasks", []) + document[0].get("pre_tasks", [])
        if relative.startswith("playbooks/")
        else document
    )
    (task,) = list(walk(tasks))
    return dict(task)


def _playbook(tmp_path: Path, play: dict) -> Path:
    path = tmp_path / "round2.yml"
    path.write_text(yaml.safe_dump([{"hosts": "localhost", "gather_facts": False, **play}]), encoding="utf-8")
    return path


def _keyword_environment(server_url: str) -> dict:
    return {"K8S_AUTH_HOST": server_url, "K8S_AUTH_API_KEY": SECRET}


def _assert_refused_at(output: _Output, task: str, tmp_path: Path, *servers) -> None:
    assert output.rc != 0, output
    assert _statuses(output, task)[-1:] == ["fatal"], output
    assert REFUSAL in output, output
    assert "K8S_AUTH_API_KEY, K8S_AUTH_HOST" in output, output
    assert SECRET not in output
    for server in servers:
        assert server.requests == [], server.requests
    assert not (tmp_path / "work/.state").exists(), "a checkpoint was written"


# --- High 1: the checkpoint action sees the keyword environment of its nested read. ---


def test_a_standalone_checkpoint_call_with_a_task_environment_binds_no_other_hub(tmp_path, hubs):
    """Astra's repro: without the refusal this saved the override hub's UID for the routed context."""
    wrong_hub = FakeArgoCDHub(cluster_uid="fixture-wrong-uid", applications=[])
    try:
        task = {**_shipped_task("playbooks/decommission.yml", STANDALONE_TASK)}
        task["environment"] = _keyword_environment(wrong_hub.url)

        output = _run(tmp_path, hubs, _playbook(tmp_path, {"tasks": [task]}), {})

        _assert_refused_at(output, STANDALONE_TASK, tmp_path, hubs["routed"], hubs["override"])
        assert wrong_hub.requests == [], wrong_hub.requests
    finally:
        wrong_hub.close()


def test_the_identity_barrier_refuses_a_play_environment_in_check_mode(tmp_path, hubs):
    task = _shipped_task("roles/preflight/tasks/identity_barrier.yml", BARRIER_TASK)
    play = {"environment": _keyword_environment(_url(hubs["override"])), "tasks": [task]}

    output = _run(tmp_path, hubs, _playbook(tmp_path, play), {}, extra_args=("--check",))

    _assert_refused_at(output, BARRIER_TASK, tmp_path, hubs["routed"], hubs["override"])


def test_the_rescue_identity_proof_refuses_a_block_environment(tmp_path, hubs):
    proof = _shipped_task("playbooks/switchover.yml", PROOF_TASK)
    assert proof["check_mode"] is True
    block = {
        "name": "A failed phase and its rescue",
        "environment": _keyword_environment(_url(hubs["override"])),
        "block": [{"name": "Fail the phase", "ansible.builtin.fail": {"msg": "phase failed"}}],
        "rescue": [proof],
    }
    play = {"vars": {"_acm_switchover_failure": "phase failed"}, "tasks": [block]}

    output = _run(tmp_path, hubs, _playbook(tmp_path, play), {})

    _assert_refused_at(output, PROOF_TASK, tmp_path, hubs["routed"], hubs["override"])


def test_starting_at_the_barrier_of_an_imported_role_with_a_role_environment_refuses(tmp_path, hubs):
    task = {
        "name": "Import the preflight identity barrier",
        "ansible.builtin.import_role": {"name": "tomazb.acm_switchover.preflight", "tasks_from": "identity_barrier"},
        "environment": _keyword_environment(_url(hubs["override"])),
    }

    output = _run(
        tmp_path, hubs, _playbook(tmp_path, {"tasks": [task]}), {}, extra_args=("--start-at-task", BARRIER_TASK)
    )

    assert CHECK_TASK not in _tasks(output), output
    _assert_refused_at(output, BARRIER_TASK, tmp_path, hubs["routed"], hubs["override"])


# --- High 2: a caller's ignore_errors does not carry the role past its guard. ---


def test_an_inherited_ignore_errors_does_not_pass_the_guard_of_a_direct_role(tmp_path, hubs):
    role = {
        "role": "tomazb.acm_switchover.argocd_manage",
        "ignore_errors": True,
        "vars": {"_argocd_discover_hub": "primary", "acm_switchover_argocd": {"mode": "pause", "namespace": "example"}},
    }
    environ = _keyword_environment(_url(hubs["override"]))

    output = _run(tmp_path, hubs, _playbook(tmp_path, {"roles": [role]}), environ)

    _assert_refused(output, tmp_path, hubs, list(environ))
    assert "ignored=0" in output, output


# --- High 3: no verbose module command carries a keyword-supplied credential. ---


def test_a_static_role_environment_never_reaches_a_verbose_module_command(tmp_path, hubs):
    role = {"role": "tomazb.acm_switchover.preflight", "environment": _keyword_environment(_url(hubs["override"]))}

    output = _run(
        tmp_path, hubs, _playbook(tmp_path, {"roles": [role]}), {}, extra_args=("-vvv", "--skip-tags", "always")
    )

    assert SECRET not in output
    assert "EXEC" not in output.split(f"TASK [tomazb.acm_switchover.preflight : {CHECK_TASK}]")[0], output
    _assert_refused(output, tmp_path, hubs, ["K8S_AUTH_API_KEY", "K8S_AUTH_HOST"])


def test_a_play_environment_never_reaches_a_verbose_module_command_in_check_mode(tmp_path, hubs):
    task = {"name": CHECK_TASK, "tomazb.acm_switchover.acm_k8s_auth_env_check": {}}
    play = {"environment": _keyword_environment(_url(hubs["override"])), "tasks": [task]}

    output = _run(tmp_path, hubs, _playbook(tmp_path, play), {}, extra_args=("-vvv", "--check"))

    assert SECRET not in output
    _assert_refused(output, tmp_path, hubs, ["K8S_AUTH_API_KEY", "K8S_AUTH_HOST"])


@pytest.mark.parametrize("playbook", sorted(REPORTS))
def test_a_shipped_playbook_refuses_process_k8s_auth_under_vvv_without_printing_it(tmp_path, hubs, playbook):
    environ = _keyword_environment(_url(hubs["override"]))

    output = _run(tmp_path, hubs, COLLECTION / f"playbooks/{playbook}.yml", environ, extra_args=("-vvv",))

    assert SECRET not in output
    _assert_refused(output, tmp_path, hubs, list(environ))


# --- Medium 4: a late refusal leaves an earlier report as it was. ---


def _seed_report(tmp_path: Path, playbook: str) -> tuple[Path, bytes]:
    report = tmp_path / "work/artifacts" / REPORTS[playbook]
    report.parent.mkdir(parents=True)
    content = b'{"earlier": "evidence"}\n'
    report.write_bytes(content)
    return report, content


@pytest.mark.parametrize("playbook", sorted(REPORTS))
def test_a_late_refusal_leaves_the_earlier_report_unchanged(tmp_path, hubs, playbook):
    report, content = _seed_report(tmp_path, playbook)
    environ = _keyword_environment(_url(hubs["override"]))

    output = _run(
        tmp_path, hubs, COLLECTION / f"playbooks/{playbook}.yml", environ, extra_args=("--start-at-task", LATE_START)
    )

    assert output.rc != 0, output
    assert REFUSAL in output and "K8S_AUTH_API_KEY, K8S_AUTH_HOST" in output, output
    assert SECRET not in output
    assert hubs["routed"].requests == [] and hubs["override"].requests == []
    assert not (tmp_path / "work/.state").exists(), "a checkpoint was written"
    assert report.read_bytes() == content, "the refused run replaced the earlier report"


@pytest.mark.parametrize("playbook", sorted(REPORTS))
def test_an_ordinary_late_failure_still_writes_its_report(tmp_path, hubs, playbook):
    """Control: without K8S_AUTH_* the same late start fails in its own way and still reports."""
    report, content = _seed_report(tmp_path, playbook)

    output = _run(
        tmp_path, hubs, COLLECTION / f"playbooks/{playbook}.yml", {}, extra_args=("--start-at-task", LATE_START)
    )

    assert output.rc != 0, output
    assert REFUSAL not in output, output
    assert report.read_bytes() != content, output
    assert yaml.safe_load(report.read_text(encoding="utf-8"))["schema_version"] == "1.0"


# --- Medium 4, role sections: the decommission always block and the preflight rescue. ---

DECOMMISSION_LATE_START = "Judge whether the ManagedClusters this decommission would delete are detached"
PREFLIGHT_LATE_START = "Record whether full preflight validation should run"


def _late_role_run(tmp_path: Path, hubs, role_section: str, environ: dict) -> tuple[_Output, Path, bytes]:
    """Start a caller's play past the role's entry check, over an earlier report or summary."""
    variables = _variables(tmp_path, hubs)
    if role_section == "decommission":
        report = tmp_path / "work/artifacts/decommission-summary.json"
        variables["summary_path"] = str(report)
        task = {"ansible.builtin.import_role": {"name": "tomazb.acm_switchover.decommission"}}
        start = DECOMMISSION_LATE_START
    else:
        report = tmp_path / "work/artifacts/preflight-report.json"
        variables["acm_switchover_preflight_summary"] = {"passed": True, "critical_failures": 0, "warning_failures": 0}
        variables["acm_switchover_validation_results"] = []
        task = {
            "ansible.builtin.import_role": {"name": "tomazb.acm_switchover.preflight", "tasks_from": "post_identity"}
        }
        start = PREFLIGHT_LATE_START
    report.parent.mkdir(parents=True)
    content = b'{"earlier": "evidence"}\n'
    report.write_bytes(content)
    output = _run(
        tmp_path,
        hubs,
        _playbook(tmp_path, {"tasks": [task]}),
        environ,
        extra_args=("--start-at-task", start),
        variables=variables,
    )
    return output, report, content


@pytest.mark.parametrize("role_section", ["decommission", "preflight"])
def test_a_late_refusal_inside_a_role_leaves_the_earlier_report_unchanged(tmp_path, hubs, role_section):
    output, report, content = _late_role_run(tmp_path, hubs, role_section, _keyword_environment(_url(hubs["override"])))

    assert output.rc != 0, output
    assert REFUSAL in output and "K8S_AUTH_API_KEY, K8S_AUTH_HOST" in output, output
    assert SECRET not in output
    if role_section == "decommission":
        # Every Kubernetes task of the decommission substeps refuses on its own.
        assert hubs["override"].requests == []
    # A caller entering preflight through tasks_from post_identity, a task file that is not a
    # documented entry, reaches a direct kubernetes.core read with the override: the documented
    # --start-at-task and tasks_from limit. The rescue still writes no report after it.
    assert not (tmp_path / "work/.state").exists(), "a checkpoint was written"
    assert report.read_bytes() == content, "the refused run replaced the earlier report"


@pytest.mark.parametrize("role_section", ["decommission", "preflight"])
def test_an_ordinary_late_failure_inside_a_role_still_writes_its_report(tmp_path, hubs, role_section):
    """Control: without K8S_AUTH_* the same late start fails in its own way and still reports."""
    output, report, content = _late_role_run(tmp_path, hubs, role_section, {})

    assert output.rc != 0, output
    assert REFUSAL not in output, output
    assert report.read_bytes() != content, output
