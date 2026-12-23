# SPDX-License-Identifier: MIT
"""#742 at runtime: an inherited ``ignore_errors`` or ``ignore_unreachable`` is refused at the entry.

Under an inherited ``ignore_errors: true`` a failed ``fail`` or ``assert`` is ignored and no
``rescue`` runs, so a role continues with the write it has just refused. Under an inherited
``ignore_unreachable: true`` a read that did not reach its host counts as a success that found
nothing. Every case runs real ``ansible-playbook`` against local recording servers. The caller
forms run against one small role that starts with the shipped entry check and has a refusal, or an
unreachable read, in front of its writes; the entries run the shipped roles and playbooks.
"""

from __future__ import annotations

from collections.abc import Callable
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

REFUSAL = "Refusing before any Kubernetes request: "
KEYWORDS = ("ignore_errors", "ignore_unreachable")
CHECK = {"name": CHECK_TASK, "tomazb.acm_switchover.acm_k8s_auth_env_check": {}, "ignore_errors": False}
WRITE_TASK = "Write what the role has just refused"
CALLER_RESCUE = "Handle the failed role"
AFTER_ROLE = "Continue after the role"
# What stops the small role on its own, when the caller's keyword does not reach it.
OWN_STOP = {"ignore_errors": "ROLE_REFUSED_THE_WRITE", "ignore_unreachable": "UNREACHABLE!"}
# The local connection, except that the module named in ACM_TEST_UNREACHABLE does not get through.
CONNECTION = """
import os

from ansible.errors import AnsibleConnectionFailure
from ansible.plugins.connection.local import Connection as Local

DOCUMENTATION = "{name: one_unreachable, short_description: test connection, description: [test], options: {}}"


class Connection(Local):
    transport = "one_unreachable"

    def exec_command(self, cmd, *args, **kwargs):
        if f"AnsiballZ_{os.environ['ACM_TEST_UNREACHABLE']}.py" in cmd:
            raise AnsibleConnectionFailure("synthetic connection failure")
        return super().exec_command(cmd, *args, **kwargs)
"""


@pytest.fixture
def hubs():
    with recording_hubs() as servers:
        yield servers


def _write_yaml(path: Path, document) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")


def _run_unreachable(tmp_path: Path, hubs, playbook: Path, module: str) -> _Output:
    """Run ``playbook`` over a connection on which ``module`` does not get through."""
    plugins = tmp_path / "connection_plugins"
    plugins.mkdir()
    (plugins / "one_unreachable.py").write_text(CONNECTION, encoding="utf-8")
    environ = {"ANSIBLE_CONNECTION_PLUGINS": str(plugins), "ACM_TEST_UNREACHABLE": module}
    return _run(tmp_path, hubs, playbook, environ, extra_args=("-c", "one_unreachable"))


def _guarded_role(tmp_path: Path, hubs, keyword: str) -> None:
    """``guarded``: the shipped entry check, what ``keyword`` would ignore, then the writes it protects."""
    work = tmp_path / "work"
    refusal = {
        "name": "Refuse the write",
        "block": [{"name": "Refuse", "ansible.builtin.fail": {"msg": "the write is unsafe"}}],
        "rescue": [{"name": "Record the refusal", "ansible.builtin.fail": {"msg": "ROLE_REFUSED_THE_WRITE"}}],
    }
    read = {"name": "Read", "ansible.builtin.command": "echo found", "register": "guarded_read"}
    stop = {"ignore_errors": refusal, "ignore_unreachable": read}[keyword]
    files = [
        {
            "name": f"Create {name}",
            "ansible.builtin.file": {"path": str(work / name), "state": "directory", "mode": "0700"},
        }
        for name in (".state", "artifacts")
    ]
    write = {"name": WRITE_TASK, "ansible.builtin.uri": {"url": _url(hubs["routed"]), "method": "POST"}}
    write["when"] = "guarded_read.stdout | default('') == ''"  # the read found nothing to protect
    _write_yaml(tmp_path / "roles/guarded/tasks/main.yml", [CHECK, stop, *files, write])
    # Roles of the caller that reach it: a nested include, and two forms of a role dependency.
    _write_yaml(tmp_path / "roles/nesting/tasks/main.yml", [{"ansible.builtin.include_role": {"name": "guarded"}}])
    _write_yaml(tmp_path / "roles/depending/meta/main.yml", {"dependencies": ["guarded"]})
    _write_yaml(
        tmp_path / "roles/depending_ignored/meta/main.yml",
        {"dependencies": [{"role": "guarded", keyword: True}]},
    )


def _include(name: str = "guarded") -> dict:
    return {"ansible.builtin.include_role": {"name": name}}


# Callers whose keyword reaches the role's tasks.
REFUSED_CALLERS: dict[str, Callable[[str], dict]] = {
    "play": lambda key: {key: True, "roles": ["guarded"]},
    "play-through-include-role": lambda key: {key: True, "tasks": [_include()]},
    "play-through-a-nested-include-role": lambda key: {key: True, "tasks": [_include("nesting")]},
    "block": lambda key: {"tasks": [{"block": [_include()], key: True}]},
    "import-role": lambda key: {"tasks": [{"ansible.builtin.import_role": {"name": "guarded"}, key: True}]},
    "roles-entry": lambda key: {"roles": [{"role": "guarded", key: True}]},
    "include-role-apply": lambda key: {
        "tasks": [{"ansible.builtin.include_role": {"name": "guarded", "apply": {key: True}}}]
    },
    "role-that-depends-on-it": lambda key: {"roles": [{"role": "depending", key: True}]},
    "dependency-entry": lambda key: {"roles": ["depending_ignored"]},
    "template-on-the-play": lambda key: {"vars": {"ignored": True}, key: "{{ ignored }}", "roles": ["guarded"]},
    "template-on-a-block": lambda key: {
        "vars": {"ignored": "yes"},
        "tasks": [{"block": [_include()], key: "{{ ignored }}"}],
    },
}
# Callers whose keyword cannot be resolved to true or false.
UNRESOLVED_CALLERS: dict[str, Callable[[str], dict]] = {
    "undefined": lambda key: {key: "{{ never_defined }}", "roles": ["guarded"]},
    "omitted": lambda key: {key: "{{ omit }}", "roles": ["guarded"]},
}
# Callers that leave the role's own failures in force.
ALLOWED_CALLERS: dict[str, Callable[[str], dict]] = {
    "not-set": lambda key: {"roles": ["guarded"]},
    "null-on-the-play": lambda key: {key: None, "roles": ["guarded"]},
    "false-on-the-play": lambda key: {key: False, "roles": ["guarded"]},
    "false-template-on-the-play": lambda key: {"vars": {"ignored": "no"}, key: "{{ ignored }}", "roles": ["guarded"]},
    "false-block-in-a-true-play": lambda key: {key: True, "tasks": [{"block": [_include()], key: False}]},
    "include-role-keyword": lambda key: {"tasks": [{**_include(), key: True}]},
}


def _caller(tmp_path: Path, hubs, play: dict, keyword: str = "ignore_errors") -> Path:
    _guarded_role(tmp_path, hubs, keyword)
    path = tmp_path / "caller.yml"
    _write_yaml(path, [{"hosts": "localhost", "gather_facts": False, **play}])
    return path


def _assert_stopped_at_the_check(output: _Output, tmp_path: Path, hubs) -> None:
    assert output.rc != 0, output
    assert _statuses(output, CHECK_TASK) == ["fatal"], output
    assert _tasks(output)[-1] == CHECK_TASK, output
    assert "ignored=0" in output, output
    assert "Traceback" not in output, output
    assert hubs["routed"].requests == [], hubs["routed"].requests
    assert hubs["override"].requests == [], hubs["override"].requests
    _assert_nothing_written(tmp_path)


def _assert_refused(output: _Output, tmp_path: Path, hubs, keyword: str = "ignore_errors") -> None:
    _assert_stopped_at_the_check(output, tmp_path, hubs)
    assert f"{REFUSAL}{keyword} is true here" in output, output


@pytest.mark.parametrize("keyword", KEYWORDS)
@pytest.mark.parametrize("caller", REFUSED_CALLERS)
def test_a_caller_whose_keyword_reaches_the_role_is_refused(tmp_path, hubs, caller, keyword):
    playbook = _caller(tmp_path, hubs, REFUSED_CALLERS[caller](keyword), keyword)

    _assert_refused(_run_unreachable(tmp_path, hubs, playbook, "command"), tmp_path, hubs, keyword)


@pytest.mark.parametrize("keyword", KEYWORDS)
@pytest.mark.parametrize("caller", UNRESOLVED_CALLERS)
def test_a_caller_whose_keyword_cannot_be_resolved_stops_at_the_check(tmp_path, hubs, caller, keyword):
    """The check's own task sets only ``ignore_errors``, so core can reject the other keyword first."""
    playbook = _caller(tmp_path, hubs, UNRESOLVED_CALLERS[caller](keyword), keyword)

    output = _run_unreachable(tmp_path, hubs, playbook, "command")

    _assert_stopped_at_the_check(output, tmp_path, hubs)
    assert f"{REFUSAL}{keyword}, inherited" in output or keyword == "ignore_unreachable", output


@pytest.mark.parametrize(
    ("caller", "keyword"),
    [
        (caller, keyword)
        for keyword in KEYWORDS
        for caller in ALLOWED_CALLERS
        # Ansible itself rejects ignore_unreachable on include_role.
        if (caller, keyword) != ("include-role-keyword", "ignore_unreachable")
    ],
)
def test_a_caller_whose_keyword_does_not_reach_the_role_leaves_the_roles_own_stop(tmp_path, hubs, caller, keyword):
    """The role then stops on its own, also with ``ignore_errors`` on ``include_role`` itself."""
    play = ALLOWED_CALLERS[caller](keyword)
    play["post_tasks"] = [{"name": AFTER_ROLE, "ansible.builtin.debug": {"msg": "continued"}}]

    output = _run_unreachable(tmp_path, hubs, _caller(tmp_path, hubs, play, keyword), "command")

    assert _statuses(output, CHECK_TASK) == ["ok"], output
    assert REFUSAL not in output, output
    assert output.rc != 0 and OWN_STOP[keyword] in output, output
    assert WRITE_TASK not in _tasks(output) and AFTER_ROLE not in _tasks(output), output
    assert hubs["routed"].requests == []
    _assert_nothing_written(tmp_path)


def test_the_check_is_not_passed_over_when_its_own_module_would_be_unreachable(tmp_path, hubs):
    """The refusal comes before the dispatch, so there is no unreachable result to ignore."""
    playbook = _caller(tmp_path, hubs, {"ignore_unreachable": True, "roles": ["guarded"]}, "ignore_unreachable")

    output = _run_unreachable(tmp_path, hubs, playbook, "acm_k8s_auth_env_check")

    _assert_refused(output, tmp_path, hubs, "ignore_unreachable")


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


# --- The protected entries: the inventory of the K8S_AUTH_* tests. The check decides both keywords in one
# function, so one of them shows that an entry is covered. ---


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


# --- Together with a reserved extra var (#517). ---


@pytest.mark.parametrize("entry", ["finalization", "switchover"])
@pytest.mark.parametrize("ignored", [True, False], ids=["ignored", "not-ignored"])
def test_the_ignore_keyword_is_refused_first_and_then_the_reserved_name(tmp_path, hubs, entry, ignored):
    """Under ``ignore_errors: true`` the refusal of a reserved name would be ignored as well, so the entry
    check decides first. Without the keyword the reserved name is refused, still before any request."""
    if entry == "switchover":
        document = yaml.safe_load((COLLECTION / "playbooks/switchover.yml").read_text(encoding="utf-8"))
        document[0].update({"ignore_errors": True} if ignored else {})
        playbook = tmp_path / "switchover.yml"
        _write_yaml(playbook, document)
    else:
        playbook = _role_playbook(tmp_path, entry, play_extra={"ignore_errors": True} if ignored else {})

    output = _run(tmp_path, hubs, playbook, {}, extra_args=("-e", "_acm_forged=1"))

    if ignored:
        _assert_refused(output, tmp_path, hubs)
        assert "ACM517_" not in output, output
        return
    assert output.rc != 0, output
    assert _statuses(output, CHECK_TASK)[0] == "ok", output
    assert REFUSAL not in output, output
    assert "Refusing reserved internal names supplied as extra vars: _acm_forged." in output, output
    assert "ignored=0" in output, output
    assert hubs["routed"].requests == [] and hubs["override"].requests == []


# --- The shipped playbooks: their own best-effort recovery gets past the check. ---


@pytest.mark.parametrize(
    ("playbook", "hub"), [("switchover", "secondary"), ("switchover", "primary"), ("restore_only", "secondary")]
)
def test_the_shipped_recovery_includes_get_past_the_check(tmp_path, hubs, playbook, hub):
    """The recovery goes on by a rescue, never by an ignore keyword (#517)."""
    name = f"Resume Argo CD on the {hub} hub after failure as best effort"
    task = _shipped_task(f"playbooks/{playbook}.yml", name, block=True)
    assert task["rescue"] and "ignore_errors" not in str(task)
    block = {"block": [{"name": "Fail the phase", "ansible.builtin.fail": {"msg": "failed"}}], "rescue": [task]}
    variables = _variables(tmp_path, hubs)
    variables["acm_switchover_features"]["argocd"].update(manage=True, resume_on_failure=True)
    variables.update(acm_switchover_argocd={"mode": "resume", "run_id": "run-742"})
    internal = {"_acm_rescue_under_journal": False, "_acm_switchover_failure": "failed"}
    path = tmp_path / "recovery.yml"
    _write_yaml(path, [{"hosts": "localhost", "gather_facts": False, "vars": internal, "tasks": [block]}])

    output = _run(tmp_path, hubs, path, {}, variables=variables)

    assert _statuses(output, CHECK_TASK) == ["ok"], output
    assert REFUSAL not in output, output
    assert hubs["routed"].requests, output
