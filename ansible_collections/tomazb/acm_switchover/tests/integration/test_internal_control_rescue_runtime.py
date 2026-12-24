# SPDX-License-Identifier: MIT
"""#517: no reserved input and no policy refusal reaches an Argo CD recovery writer.

The shipped playbooks run against a fake API on each hub. A refusal is shown by the task that
raised it, the requests both hubs logged and the bytes of the checkpoint.
"""

from __future__ import annotations

import json
import os
from typing import Any

import pytest
import yaml

from ansible_collections.tomazb.acm_switchover.tests.integration.argocd_fake_api import FakeArgoCDHub, application
from ansible_collections.tomazb.acm_switchover.tests.integration.test_argocd_scoped_discovery_runtime import (
    _PLAYBOOKS,
    _REJECT_RUN_ID,
    _RESUME_OPERATION,
)
from ansible_collections.tomazb.acm_switchover.tests.integration.test_argocd_scoped_discovery_runtime import (
    _checkpoint as _resume_checkpoint,
)
from ansible_collections.tomazb.acm_switchover.tests.integration.test_argocd_scoped_discovery_runtime import (
    _direct_role_playbook,
    _repo_root,
    _run_playbook,
    _write_hub_inputs,
)
from ansible_collections.tomazb.acm_switchover.tests.integration.test_journal_rescue_runtime import (
    _checkpoint,
    _journal,
    _marker,
    _output,
    _paused,
    _restore_only_checkpoint,
    _running,
    _variables,
    _writes,
)

RESERVED = "ACM517_RESERVED_EXTRA_VARS"
CONFIRMATION = "ACM517_DECOMMISSION_CONFIRMATION"
PROOF = "ACM517_INTERNAL_PROOF"


def _refusing_task(output, code):
    """The task whose failure first carried ``code``."""
    banner = output.rindex("TASK [", 0, output.index(code))
    return output[banner:].split("]", 1)[0].rsplit(" : ", 1)[-1]


def _names(patches):
    return [patch["name"] for patch in patches]


# --- a policy refusal inside a phase is not a phase failure ---------------------------------------


def _playbook_failing_in_activation(tmp_path, name, failure):
    """The shipped playbook with ``failure`` as its activation step, after a checkpoint snapshot."""
    plays = yaml.safe_load((_repo_root() / _PLAYBOOKS / name).read_text(encoding="utf-8"))
    replaced = []

    def walk(tasks):
        for index, task in enumerate(tasks):
            if task.get("name") == "Run activation":
                snapshot = {
                    "name": "Keep the checkpoint as the failing step found it",
                    "ansible.builtin.copy": {
                        "src": "{{ acm_switchover_execution.checkpoint.path }}",
                        "dest": str(tmp_path / "at-failure.json"),
                        "mode": "0600",
                    },
                }
                tasks[index : index + 1] = [snapshot, {"name": "Fail in activation", **failure}]
                replaced.append(index)
                return
            for section in ("block", "rescue", "always"):
                walk(task.get(section) or [])

    for play in plays:
        walk(play.get("tasks") or [])
    assert len(replaced) == 1
    path = tmp_path / name
    path.write_text(yaml.safe_dump(plays, sort_keys=False), encoding="utf-8")
    return os.path.relpath(path, _repo_root() / _PLAYBOOKS)


_FAILURES = {
    "ordinary": {"ansible.builtin.fail": {"msg": "an ordinary activation failure"}},
    # The action's own refusal: no reserved name is left for the rescue's admission to find.
    "confirmation": {"tomazb.acm_switchover.acm_decommission_confirm": {}},
    "proof": {
        "ansible.builtin.include_role": {"name": "tomazb.acm_switchover.argocd_manage", "tasks_from": "resume"},
        "vars": {"_argocd_discover_hub": "secondary"},
    },
}


@pytest.mark.parametrize("failure", sorted(_FAILURES))
@pytest.mark.parametrize("journaled", [False, True], ids=["journal-free", "journaled"])
@pytest.mark.parametrize("restore_only", [False, True], ids=["switchover", "restore-only"])
def test_a_policy_refusal_reaches_no_recovery_writer(
    run_distinct_hub_playbook, tmp_path, restore_only, journaled, failure
):
    record = (_restore_only_checkpoint if restore_only else _checkpoint)(
        **({"migration_backups": _journal()} if journaled else {})
    )
    # Past the restore-only pause of a journal-free run, so the only later writers are the rescue's.
    record["completed_phases"] = ["preflight", "primary_prep"]
    name = "restore_only.yml" if restore_only else "switchover.yml"
    run = run_distinct_hub_playbook(
        restore_only=restore_only,
        primary_applications=[] if restore_only else [_paused("primary-owned")],
        secondary_applications=[_paused("secondary-owned")],
        checkpoint_record=record,
        variables=_variables(),
        playbook=_playbook_failing_in_activation(tmp_path, name, _FAILURES[failure]),
    )
    output = _output(run)
    at_failure = (tmp_path / "at-failure.json").read_bytes()

    assert run.completed.returncode != 0, output
    if failure == "ordinary":
        # The control: the rescue runs. Without a journal it resumes, and a switchover rewinds; with
        # one it reaches the journal rescue, which resumes nothing for want of a recorded marker.
        assert "an ordinary activation failure" in output
        assert _names(run.secondary_patches) == ([] if journaled else ["secondary-owned"]), output
        assert _names(run.primary_patches) == ([] if journaled or restore_only else ["primary-owned"])
        assert ("Argo CD resume-on-failure refused" in output) is journaled
        rewound = "primary_prep" not in run.checkpoint["completed_phases"]
        assert rewound is (not restore_only and not journaled)
        return
    assert _writes(run.primary_requests) == [] and _writes(run.secondary_requests) == []
    assert run.checkpoint_after == at_failure
    assert {"confirmation": CONFIRMATION, "proof": PROOF}[failure] in output
    assert "Argo CD resume-on-failure refused" not in output
    assert "Prove the checkpoint-bound identity" not in output.split("TASK [Fail in activation", 1)[-1]
    assert "argocd_repause_required" not in run.checkpoint["operational_data"]


@pytest.mark.parametrize("restore_only", [False, True], ids=["switchover", "restore-only"])
def test_a_failed_secondary_resume_ends_neither_the_rescue_nor_the_original_failure(
    run_distinct_hub_playbook, tmp_path, restore_only
):
    """#744: an ordinary resume failure is best effort. The primary is still resumed, the checkpoint
    is still rewound, and the run ends with the failure that started the rescue."""
    record = (_restore_only_checkpoint if restore_only else _checkpoint)()
    record["completed_phases"] = ["preflight", "primary_prep"]
    run = run_distinct_hub_playbook(
        restore_only=restore_only,
        primary_applications=[] if restore_only else [_paused("primary-owned")],
        secondary_applications=[_paused("secondary-owned")],
        secondary_patch_failure_status=500,
        checkpoint_record=record,
        variables=_variables(),
        playbook=_playbook_failing_in_activation(
            tmp_path, "restore_only.yml" if restore_only else "switchover.yml", _FAILURES["ordinary"]
        ),
    )
    output = _output(run)

    assert run.completed.returncode != 0, output
    assert any(request["method"] == "PATCH" for request in run.secondary_requests), output
    assert _names(run.secondary_patches) == []
    assert _names(run.primary_patches) == ([] if restore_only else ["primary-owned"]), output
    if not restore_only:
        assert "primary_prep" not in run.checkpoint["completed_phases"]
    last_failure = output.rsplit("TASK [Re-raise original", 1)
    assert len(last_failure) == 2 and "an ordinary activation failure" in last_failure[1], output


# --- the restore-only rescue keeps to its own hub --------------------------------------------------

_ROUTINGS: dict[str, dict[str, Any]] = {
    "forged-verdict": {},
    "hub-selector": {"_argocd_discover_hub": "primary"},
    "effective-hubs": {"_acm_effective_hubs": "primary-twice"},
    "journal-routing": {
        "_acm_rescue_under_journal": True,
        "_argocd_rescue_hubs": ["primary"],
        "_acm_repause_marker_durable": True,
        "_argocd_rescue_checkpoint": {
            "facts": {"migration_journal_present": True, "argocd_repause_required": "activation"}
        },
    },
}


def _restore_only_rescue(run_distinct_hub_playbook, tmp_path, *, with_primary, reserved, env=None):
    record = _restore_only_checkpoint()
    # The ordinary phase failure that enters the rescue.
    del record["operational_data"]["primary_has_observability"]
    variables = {**_variables(), **reserved}
    if with_primary:
        primary = {"context": "primary-hub", "kubeconfig": str(tmp_path / "primary.kubeconfig")}
        variables["acm_switchover_hubs"] = {"primary": primary}
        if variables.get("_acm_effective_hubs") == "primary-twice":
            variables["_acm_effective_hubs"] = {"primary": primary, "secondary": primary}
    return run_distinct_hub_playbook(
        restore_only=True,
        primary_applications=[_paused("primary-owned")],
        secondary_applications=[_paused("secondary-owned")],
        checkpoint_record=record,
        variables=variables,
        env_update=env,
    )


def test_a_restore_only_rescue_resumes_its_own_hub(run_distinct_hub_playbook, tmp_path):
    """The control: the same failure without a reserved input resumes the secondary hub alone."""
    run = _restore_only_rescue(run_distinct_hub_playbook, tmp_path, with_primary=False, reserved={})
    output = _output(run)
    assert run.completed.returncode != 0, output
    assert "ACM517_" not in output
    assert _names(run.secondary_patches)[-1] == "secondary-owned", output
    assert "automated" in run.secondary_patches[-1]["body"]["spec"]["syncPolicy"]
    assert run.primary_requests == []


@pytest.mark.parametrize("routing", sorted(_ROUTINGS))
def test_no_supplied_routing_turns_the_restore_only_rescue_to_the_primary(run_distinct_hub_playbook, tmp_path, routing):
    run = _restore_only_rescue(
        run_distinct_hub_playbook,
        tmp_path,
        with_primary=True,
        # It hides that a restore-only run must not configure a primary hub.
        reserved={"acm_switchover_preflight_summary": {"passed": True}, **_ROUTINGS[routing]},
        env={"ANSIBLE_SKIP_TAGS": "always", "ANSIBLE_RUN_TAGS": "untagged"} if routing == "effective-hubs" else None,
    )
    output = _output(run)

    assert run.completed.returncode != 0, output
    assert _writes(run.primary_requests) == [] and _writes(run.secondary_requests) == []
    assert RESERVED in output
    for name in _ROUTINGS[routing]:
        assert name in output
    assert run.checkpoint_after == run.checkpoint_before


def test_a_disabled_checkpoint_does_not_let_a_supplied_flag_skip_the_rescue_proof(run_distinct_hub_playbook):
    run = run_distinct_hub_playbook(
        primary_applications=[_paused("primary-owned")],
        secondary_applications=[_paused("secondary-owned")],
        checkpoint_enabled=False,
        variables={**_variables(), "_acm_identity_barrier_requires_checkpoint": False},
    )
    output = _output(run)

    assert run.completed.returncode != 0, output
    assert _writes(run.primary_requests) == [] and _writes(run.secondary_requests) == []
    assert RESERVED in output and "_acm_identity_barrier_requires_checkpoint" in output


# --- standalone resume, direct entries and the advisory check -------------------------------------


@pytest.fixture
def two_paused_hubs(tmp_path):
    primary = FakeArgoCDHub(
        cluster_uid="primary-uid",
        applications=[application("argocd", "primary-app", automated=False, run_id=_REJECT_RUN_ID)],
    )
    secondary = FakeArgoCDHub(
        cluster_uid="secondary-uid",
        applications=[application("team-gitops", "secondary-app", automated=False, run_id=_REJECT_RUN_ID)],
    )
    try:
        yield _write_hub_inputs(tmp_path, primary, secondary), {"primary": primary, "secondary": secondary}
    finally:
        primary.close()
        secondary.close()


def _resume_variables(tmp_path, hubs):
    checkpoint = tmp_path / "resume-checkpoint.json"
    checkpoint.write_text(json.dumps(_resume_checkpoint(_REJECT_RUN_ID, hubs)), encoding="utf-8")
    return {
        "acm_switchover_hubs": hubs,
        "acm_switchover_operation": _RESUME_OPERATION,
        "acm_switchover_execution": {
            "mode": "execute",
            "checkpoint": {"enabled": True, "backend": "file", "path": str(checkpoint)},
        },
    }


@pytest.mark.parametrize("supplied", ["hub-selector", "swapped", "primary-twice", "switching-template"])
def test_a_standalone_resume_refuses_supplied_routing(tmp_path, two_paused_hubs, supplied):
    """#515 gaps 1 and 4, and gap 3 in its internal form: refused before any Argo CD request."""
    hubs, servers = two_paused_hubs
    primary, secondary = hubs["primary"], hubs["secondary"]
    cases: dict[str, dict[str, Any]] = {
        "hub-selector": {"_argocd_discover_hub": "primary"},
        "swapped": {"_argocd_resume_effective_hubs": {"primary": secondary, "secondary": primary}},
        "primary-twice": {"_argocd_resume_effective_hubs": {"primary": primary, "secondary": primary}},
        "switching-template": {
            "_argocd_resume_effective_hubs": (
                "{{ {'primary': acm_switchover_hubs.primary, 'secondary': acm_switchover_hubs"
                "[_argocd_resume_identity_validation is defined and 'primary' or 'secondary']} }}"
            )
        },
    }
    reserved = cases[supplied]
    completed = _run_playbook(
        tmp_path,
        f"{_PLAYBOOKS}/argocd_resume.yml",
        {**_resume_variables(tmp_path, hubs), **reserved},
        reserved_as_extra_vars=True,
    )
    output = completed.stdout + completed.stderr

    assert completed.returncode != 0, output
    assert next(iter(reserved)) in output
    for server in servers.values():
        assert not [request for request in server.requests if request["path"].startswith("/apis/argoproj.io")], output


def test_two_standalone_resumes_in_one_run_still_work(tmp_path, two_paused_hubs):
    """The control: what the first play publishes for itself is not a supplied value in the second."""
    hubs, servers = two_paused_hubs
    playbook = tmp_path / "twice.yml"
    resume = {"ansible.builtin.import_playbook": str(_repo_root() / _PLAYBOOKS / "argocd_resume.yml")}
    playbook.write_text(yaml.safe_dump([resume, dict(resume)]), encoding="utf-8")
    completed = _run_playbook(tmp_path, str(playbook), _resume_variables(tmp_path, hubs))
    output = completed.stdout + completed.stderr

    assert completed.returncode == 0, output
    assert {hub: _names(server.patches) for hub, server in servers.items()} == {
        "primary": ["primary-app"],
        "secondary": ["secondary-app"],
    }
    assert output.count("Argo CD standalone resume summary") == 2


@pytest.mark.parametrize("operation", ["pause", "resume"])
@pytest.mark.parametrize("native_check", [False, True], ids=["execute", "check"])
def test_a_pause_or_resume_file_entered_alone_changes_nothing(tmp_path, two_paused_hubs, operation, native_check):
    """#515 gap 5: facts a play prepares are not this role entry's own discovery of the hub."""
    hubs, servers = two_paused_hubs
    found = application("argocd", "primary-app", automated=operation == "pause", run_id=_REJECT_RUN_ID)
    prepared = {
        "acm_switchover_argocd_installed": True,
        "acm_switchover_argocd_acm_apps": [{**found, "autosync_enabled": operation == "pause"}],
        "acm_switchover_argocd_all_apps": [found],
        "acm_switchover_argocd_discovery_status": {"status": "ok"},
    }
    playbook = _direct_role_playbook(
        tmp_path,
        [
            {"ansible.builtin.set_fact": prepared},
            {
                "ansible.builtin.include_role": {
                    "name": "tomazb.acm_switchover.argocd_manage",
                    "tasks_from": operation,
                },
                "vars": {"_argocd_discover_hub": "primary"},
            },
        ],
    )
    completed = _run_playbook(
        tmp_path,
        playbook,
        {
            "acm_switchover_hubs": hubs,
            "acm_switchover_execution": {"mode": "execute"},
            "acm_switchover_argocd": {"run_id": _REJECT_RUN_ID},
        },
        extra_args=("--check",) if native_check else (),
    )
    output = completed.stdout + completed.stderr

    assert completed.returncode != 0, output
    assert PROOF in output
    assert _refusing_task(output, PROOF) == "Require this role entry's own Argo CD discovery of the hub", output
    assert all(server.requests == [] for server in servers.values())


def test_preflight_does_not_pass_over_a_supplied_hub_mapping_when_its_entry_check_is_skipped(tmp_path, two_paused_hubs):
    """#515 gap 6: the advisory Argo CD check absorbs an API failure, not a refusal."""
    hubs, servers = two_paused_hubs
    completed = _run_playbook(
        tmp_path,
        f"{_PLAYBOOKS}/preflight.yml",
        {
            "acm_switchover_hubs": hubs,
            "_acm_effective_hubs": {hub: {**hubs[hub], "context": "elsewhere"} for hub in hubs},
            "acm_switchover_operation": _RESUME_OPERATION,
            "acm_switchover_execution": {"mode": "validate"},
        },
        extra_args=("--skip-tags", "always"),
        reserved_as_extra_vars=True,
    )
    output = completed.stdout + completed.stderr

    assert completed.returncode != 0, output
    assert "Unable to complete Argo CD check; continuing" not in output, output
    assert RESERVED in output and "_acm_effective_hubs" in output
    assert all(server.patches == [] for server in servers.values())


@pytest.mark.parametrize("name", ["_acm_secondary_observability_workloads", "_acm_secondary_observability_readiness"])
def test_post_activation_refuses_supplied_observability_evidence_before_its_first_request(
    tmp_path, two_paused_hubs, name
):
    """#599: with the checkpoint disabled, the role's own first decision is what refuses it."""
    hubs, servers = two_paused_hubs
    playbook = _direct_role_playbook(
        tmp_path, [{"ansible.builtin.include_role": {"name": "tomazb.acm_switchover.post_activation"}}]
    )
    completed = _run_playbook(
        tmp_path,
        playbook,
        {
            "acm_switchover_hubs": hubs,
            "acm_switchover_operation": _RESUME_OPERATION,
            "acm_switchover_execution": {"mode": "execute", "checkpoint": {"enabled": False}},
            name: {"read_status": "ok", "missing": [], "replicas": {"observatorium-api": 1, "thanos-compact": 1}},
        },
        reserved_as_extra_vars=True,
    )
    output = completed.stdout + completed.stderr

    assert completed.returncode != 0, output
    assert RESERVED in output and name in output
    assert _refusing_task(output, RESERVED) == "Enter checkpointed phase", output
    assert all(server.requests == [] for server in servers.values())


# --- the re-pause proof does not depend on how facts are published ---------------------------------


@pytest.mark.parametrize("facts", ["not-injected", "replaced", "cached"])
def test_a_repause_proves_itself_without_facts(run_distinct_hub_playbook, tmp_path, facts):
    cache = tmp_path / "fact-cache"
    env = {
        "not-injected": {"ANSIBLE_INJECT_FACT_VARS": "False"},
        "replaced": {},
        "cached": {"ANSIBLE_CACHE_PLUGIN": "jsonfile", "ANSIBLE_CACHE_PLUGIN_CONNECTION": str(cache)},
    }[facts]
    variables = _variables(manage=False, resume_on_failure=False)
    if facts == "replaced":
        variables["ansible_facts"] = {}
    run = run_distinct_hub_playbook(
        primary_applications=[_running("primary-owned")],
        secondary_applications=[_running("secondary-owned")],
        checkpoint_record=_checkpoint(migration_backups=_journal(), argocd_repause_required=_marker()),
        variables=variables,
        env_update=env,
    )
    output = _output(run)

    assert "ACM517_" not in output, output
    assert "argocd_repause_required" not in run.checkpoint["operational_data"], output
    assert _names(run.primary_patches) == ["primary-owned"]
    assert _names(run.secondary_patches) == ["secondary-owned"]
    cached = "".join(path.read_text(encoding="utf-8") for path in cache.glob("*")) if cache.exists() else ""
    assert (facts == "cached") is bool(cached)
    for internal in ("argocd_repause_attempt", 'argocd_discovery"', "argocd_run_id_binding"):
        assert internal not in cached


@pytest.fixture
def run_replay(tmp_path):
    """Enter repause_recovery.yml as the phase roles do, against a fake API on each hub."""
    servers = {
        hub: FakeArgoCDHub(cluster_uid=f"LIVE-{hub.upper()}", applications=[_running(f"{hub}-owned")])
        for hub in ("primary", "secondary")
    }
    checkpoint = tmp_path / "checkpoint.json"
    record = _checkpoint(migration_backups=_journal(), argocd_repause_required=_marker())

    def _run(*, phase="activation", include_vars=None, play_facts=None, supplied=None):
        checkpoint.write_text(json.dumps(record, indent=2), encoding="utf-8")
        before = checkpoint.read_bytes()
        entered = {
            "facts": {"argocd_repause_required": phase, "argocd_run_id": record["operational_data"]["argocd_run_id"]}
        }
        include = {
            "ansible.builtin.include_role": {
                "name": "tomazb.acm_switchover.argocd_manage",
                "tasks_from": "repause_recovery",
            },
            "vars": include_vars or {},
        }
        completed = _run_playbook(
            tmp_path,
            _direct_role_playbook(
                tmp_path,
                [{"ansible.builtin.set_fact": {"_checkpoint_enter": entered, **(play_facts or {})}}, include],
            ),
            {
                "acm_switchover_hubs": _write_hub_inputs(tmp_path, servers["primary"], servers["secondary"]),
                "acm_switchover_operation": _RESUME_OPERATION,
                "acm_switchover_execution": {
                    "mode": "execute",
                    "checkpoint": {"enabled": True, "backend": "file", "path": str(checkpoint)},
                },
                **(supplied or {}),
            },
            reserved_as_extra_vars=True,
        )
        patched = {hub: _names(server.patches) for hub, server in servers.items()}
        return completed, patched, checkpoint.read_bytes() == before

    try:
        yield _run
    finally:
        for server in servers.values():
            server.close()


def test_a_replay_that_skips_a_hub_keeps_the_marker(run_replay):
    # Include parameters outrank the recovery file's own hub list; the skipped hub never attests.
    completed, patched, unchanged = run_replay(include_vars={"_argocd_repause_hubs": ["secondary"]})
    output = completed.stdout + completed.stderr
    assert completed.returncode != 0, output
    assert _refusing_task(output, PROOF) == "Clear the Argo CD re-pause marker after the re-pause"
    assert "not every hub proved its re-pause" in output
    assert patched == {"primary": [], "secondary": ["secondary-owned"]}
    assert unchanged
    assert "Unless that failure reports the marker indeterminate" not in output


@pytest.mark.parametrize(
    "run, code, task",
    [
        ({"phase": "finalization"}, PROOF, "Begin the proof of this Argo CD re-pause"),
        (
            {"play_facts": {"acm_switchover_argocd_mock_apps": []}},
            PROOF,
            "Refuse a mock Argo CD Application list in execute mode",
        ),
        (
            {"supplied": {"_argocd_repause_hubs": ["secondary"]}},
            RESERVED,
            "Read checkpoint facts when repause_recovery is entered without _checkpoint_enter",
        ),
    ],
    ids=["another-obligation", "mock-list", "supplied-hubs"],
)
def test_a_refused_replay_pauses_nothing_and_keeps_the_marker(run_replay, run, code, task):
    completed, patched, unchanged = run_replay(**run)
    output = completed.stdout + completed.stderr
    assert completed.returncode != 0, output
    assert _refusing_task(output, code) == task, output
    # A refusal is not a failed re-pause.
    assert "Unless that failure reports the marker indeterminate" not in output
    assert patched == {"primary": [], "secondary": []}
    assert unchanged
