# SPDX-License-Identifier: MIT
"""#742 at runtime: a caller's inherited ``ignore_errors: true`` is refused before any Kubernetes call.

Under an inherited ``ignore_errors: true`` a failed ``fail`` or ``assert`` is ignored and no
``rescue`` runs, so a role continues with the write it has just refused. Every case runs real
``ansible-playbook`` against local recording servers. The caller forms run against one small role
that starts with the shipped entry check and has a refusal in front of its writes; the entries run
the shipped roles and playbooks.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from ansible_collections.tomazb.acm_switchover.tests.integration.test_k8s_auth_env_refusal_runtime import (
    CHECK_TASK,
    COLLECTION,
    PLAYBOOKS,
    ROLES,
    TASKS_FROM_ENTRIES,
    _assert_nothing_written,
    _Output,
    _role_playbook,
    _run,
    _statuses,
    _tasks,
    _url,
    _variables,
    recording_hubs,
)
from ansible_collections.tomazb.acm_switchover.tests.integration.test_k8s_auth_env_round2_runtime import _shipped_task

REFUSAL = "Refusing before any Kubernetes request: ignore_errors"
CHECK = {"name": CHECK_TASK, "tomazb.acm_switchover.acm_k8s_auth_env_check": {}, "ignore_errors": False}
WRITE_TASK = "Write what the role has just refused"
CALLER_RESCUE = "Handle the failed role"
AFTER_ROLE = "Continue after the role"


@pytest.fixture
def hubs():
    with recording_hubs() as servers:
        yield servers


def _write_yaml(path: Path, document) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")


def _guarded_role(tmp_path: Path, hubs) -> None:
    """``guarded``: the shipped entry check, a refusal recorded in a rescue, then the writes it protects."""
    work = tmp_path / "work"
    refusal = {
        "name": "Refuse the write",
        "block": [{"name": "Refuse", "ansible.builtin.fail": {"msg": "the write is unsafe"}}],
        "rescue": [{"name": "Record the refusal", "ansible.builtin.fail": {"msg": "ROLE_REFUSED_THE_WRITE"}}],
    }
    files = [
        {
            "name": f"Create {name}",
            "ansible.builtin.file": {"path": str(work / name), "state": "directory", "mode": "0700"},
        }
        for name in (".state", "artifacts")
    ]
    write = {"name": WRITE_TASK, "ansible.builtin.uri": {"url": _url(hubs["routed"]), "method": "POST"}}
    _write_yaml(tmp_path / "roles/guarded/tasks/main.yml", [CHECK, refusal, *files, write])
    # Roles of the caller that reach it: a nested include, and two forms of a role dependency.
    _write_yaml(tmp_path / "roles/nesting/tasks/main.yml", [{"ansible.builtin.include_role": {"name": "guarded"}}])
    _write_yaml(tmp_path / "roles/depending/meta/main.yml", {"dependencies": ["guarded"]})
    _write_yaml(
        tmp_path / "roles/depending_ignored/meta/main.yml",
        {"dependencies": [{"role": "guarded", "ignore_errors": True}]},
    )


def _include(name: str = "guarded", **keywords) -> dict:
    return {"ansible.builtin.include_role": {"name": name}, **keywords}


FALSE_BLOCK = {"block": [_include()], "ignore_errors": False}
# Callers whose keyword reaches the role's tasks (or cannot be shown not to).
REFUSED_CALLERS: dict[str, dict] = {
    "play": {"ignore_errors": True, "roles": ["guarded"]},
    "play-through-include-role": {"ignore_errors": True, "tasks": [_include()]},
    "play-through-a-nested-include-role": {"ignore_errors": True, "tasks": [_include("nesting")]},
    "block": {"tasks": [{"block": [_include()], "ignore_errors": True}]},
    "import-role": {"tasks": [{"ansible.builtin.import_role": {"name": "guarded"}, "ignore_errors": True}]},
    "roles-entry": {"roles": [{"role": "guarded", "ignore_errors": True}]},
    "include-role-apply": {
        "tasks": [{"ansible.builtin.include_role": {"name": "guarded", "apply": {"ignore_errors": True}}}]
    },
    "role-that-depends-on-it": {"roles": [{"role": "depending", "ignore_errors": True}]},
    "dependency-entry": {"roles": ["depending_ignored"]},
    "template-on-the-play": {"vars": {"ignored": True}, "ignore_errors": "{{ ignored }}", "roles": ["guarded"]},
    "template-on-a-block": {
        "vars": {"ignored": "yes"},
        "tasks": [{"block": [_include()], "ignore_errors": "{{ ignored }}"}],
    },
    "template-that-is-undefined": {"ignore_errors": "{{ never_defined }}", "roles": ["guarded"]},
    "template-that-is-omitted": {"ignore_errors": "{{ omit }}", "roles": ["guarded"]},
}
# Callers that leave the role's own failures in force.
ALLOWED_CALLERS: dict[str, dict] = {
    "not-set": {"roles": ["guarded"]},
    "null-on-the-play": {"ignore_errors": None, "roles": ["guarded"]},
    "false-on-the-play": {"ignore_errors": False, "roles": ["guarded"]},
    "false-template-on-the-play": {"vars": {"ignored": "no"}, "ignore_errors": "{{ ignored }}", "roles": ["guarded"]},
    "false-block-in-a-true-play": {"ignore_errors": True, "tasks": [FALSE_BLOCK]},
    "include-role-keyword": {"tasks": [_include(ignore_errors=True)]},
}


def _caller(tmp_path: Path, hubs, play: dict) -> Path:
    _guarded_role(tmp_path, hubs)
    path = tmp_path / "caller.yml"
    _write_yaml(path, [{"hosts": "localhost", "gather_facts": False, **play}])
    return path


def _assert_refused(output: _Output, tmp_path: Path, hubs) -> None:
    assert output.rc != 0, output
    assert _statuses(output, CHECK_TASK) == ["fatal"], output
    assert _tasks(output)[-1] == CHECK_TASK, output
    assert REFUSAL in output, output
    assert "ignored=0" in output, output
    assert "Traceback" not in output, output
    assert hubs["routed"].requests == [], hubs["routed"].requests
    assert hubs["override"].requests == [], hubs["override"].requests
    _assert_nothing_written(tmp_path)


@pytest.mark.parametrize("caller", REFUSED_CALLERS)
def test_a_caller_whose_ignore_errors_reaches_the_role_is_refused(tmp_path, hubs, caller):
    output = _run(tmp_path, hubs, _caller(tmp_path, hubs, REFUSED_CALLERS[caller]), {})

    _assert_refused(output, tmp_path, hubs)


@pytest.mark.parametrize("caller", ALLOWED_CALLERS)
def test_a_caller_whose_ignore_errors_does_not_reach_the_role_gets_the_roles_own_refusal(tmp_path, hubs, caller):
    """The role's own refusal then stops the run, also with the keyword on ``include_role`` itself."""
    playbook = _caller(tmp_path, hubs, ALLOWED_CALLERS[caller])
    document = yaml.safe_load(playbook.read_text(encoding="utf-8"))
    document[0]["post_tasks"] = [{"name": AFTER_ROLE, "ansible.builtin.debug": {"msg": "continued"}}]
    _write_yaml(playbook, document)

    output = _run(tmp_path, hubs, playbook, {})

    assert _statuses(output, CHECK_TASK) == ["ok"], output
    assert REFUSAL not in output, output
    assert output.rc != 0 and "ROLE_REFUSED_THE_WRITE" in output, output
    assert WRITE_TASK not in _tasks(output) and AFTER_ROLE not in _tasks(output), output
    assert hubs["routed"].requests == []
    _assert_nothing_written(tmp_path)


@pytest.mark.parametrize("form", ["include_role", "import_role"])
def test_a_block_with_a_rescue_handles_a_failed_role_as_the_refusal_advises(tmp_path, hubs, form):
    block = {
        "block": [{f"ansible.builtin.{form}": {"name": "guarded"}}],
        "rescue": [{"name": CALLER_RESCUE, "ansible.builtin.debug": {"msg": "handled"}}],
    }
    after = {"name": AFTER_ROLE, "ansible.builtin.debug": {"msg": "continued"}}

    output = _run(tmp_path, hubs, _caller(tmp_path, hubs, {"tasks": [block, after]}), {})

    assert output.rc == 0, output
    assert _statuses(output, CHECK_TASK) == ["ok"], output
    assert _tasks(output)[-2:] == [CALLER_RESCUE, AFTER_ROLE], output
    assert hubs["routed"].requests == []
    _assert_nothing_written(tmp_path)


# --- The protected entries: the inventory of the K8S_AUTH_* tests. ---


@pytest.mark.parametrize("role", ROLES)
def test_every_direct_role_entry_refuses_an_inherited_ignore_errors(tmp_path, hubs, role):
    output = _run(tmp_path, hubs, _role_playbook(tmp_path, role, play_extra={"ignore_errors": True}), {})

    _assert_refused(output, tmp_path, hubs)


@pytest.mark.parametrize(("role", "tasks_from"), TASKS_FROM_ENTRIES)
def test_every_documented_tasks_from_entry_refuses_an_inherited_ignore_errors(tmp_path, hubs, role, tasks_from):
    playbook = _role_playbook(tmp_path, role, play_extra={"ignore_errors": True}, tasks_from=tasks_from)

    output = _run(tmp_path, hubs, playbook, {}, extra_args=("--check",))

    _assert_refused(output, tmp_path, hubs)


@pytest.mark.parametrize("playbook", PLAYBOOKS)
def test_every_playbook_with_ignore_errors_added_to_its_play_is_refused(tmp_path, hubs, playbook):
    """A caller's own copy of a shipped playbook, with the keyword added to the play."""
    document = yaml.safe_load((COLLECTION / f"playbooks/{playbook}.yml").read_text(encoding="utf-8"))
    document[0]["ignore_errors"] = True
    copy = tmp_path / f"{playbook}.yml"
    _write_yaml(copy, document)

    output = _run(tmp_path, hubs, copy, {})

    _assert_refused(output, tmp_path, hubs)


# --- The shipped playbooks: their own ignore_errors never reaches a role. ---


@pytest.mark.parametrize(
    ("playbook", "hub"), [("switchover", "secondary"), ("switchover", "primary"), ("restore_only", "secondary")]
)
def test_the_shipped_recovery_includes_get_past_the_check(tmp_path, hubs, playbook, hub):
    task = _shipped_task(f"playbooks/{playbook}.yml", f"Attempt Argo CD resume on {hub} hub after failure")
    assert task["ignore_errors"] is True
    block = {"block": [{"name": "Fail the phase", "ansible.builtin.fail": {"msg": "failed"}}], "rescue": [task]}
    variables = _variables(tmp_path, hubs)
    variables["acm_switchover_features"]["argocd"].update(manage=True, resume_on_failure=True)
    variables.update(_acm_rescue_under_journal=False, acm_switchover_argocd={"mode": "resume", "run_id": "run-742"})
    path = tmp_path / "recovery.yml"
    _write_yaml(path, [{"hosts": "localhost", "gather_facts": False, "tasks": [block]}])

    output = _run(tmp_path, hubs, path, {}, variables=variables)

    assert _statuses(output, CHECK_TASK) == ["ok"], output
    assert REFUSAL not in output, output
    assert hubs["routed"].requests, output
