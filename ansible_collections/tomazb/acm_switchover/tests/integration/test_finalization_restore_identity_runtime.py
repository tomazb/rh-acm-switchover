"""#611: the shipped finalization tasks write only the Restore they read.

The scenarios and the fake hub are shared with the Python CLI
(tests/test_finalization_restore_identity.py). The tasks run from a direct entry with the facts
finalization main.yml publishes and a completed migration journal, so each run starts at the
step under test.
"""

from __future__ import annotations

import copy
import json
import subprocess
from pathlib import Path

import pytest
import yaml

from ansible_collections.tomazb.acm_switchover.tests.conftest import _ansible_env
from ansible_collections.tomazb.acm_switchover.tests.integration import restore_identity_cases as cases
from ansible_collections.tomazb.acm_switchover.tests.integration.argocd_fake_api import write_kubeconfig
from ansible_collections.tomazb.acm_switchover.tests.settings_payloads import with_complete_settings

REPO = Path(__file__).resolve().parents[5]
JOURNAL = next(
    case
    for case in json.loads(
        (REPO / "tests" / "fixtures" / "r4_04_migration_evidence_vectors.json").read_text(encoding="utf-8")
    )["cases"]
    if case["id"] == "journal-cleanup-completed"
)["input"]["candidate"]
GENERIC, OLD_HUB = "cleanup_restores", "handle_old_hub"


class Run:
    def __init__(self, completed):
        self.failed = completed.returncode != 0
        # A wrapped operator message is one message.
        self.output = completed.stdout + completed.stderr
        marker = next((line for line in self.output.splitlines() if "RESTORE_RESULTS=" in line), None)
        self.results = (
            json.loads(json.loads('"' + marker.split("RESTORE_RESULTS=", 1)[1].rstrip().rstrip('"') + '"'))
            if marker
            else None
        )


@pytest.fixture
def hub_for():
    hubs = []

    def _hub(case):
        hub = cases.RestoreIdentityHub(list(case.restores))
        hubs.append(hub)
        case.arrange(hub)
        return hub

    yield _hub
    for hub in hubs:
        hub.close()


@pytest.fixture
def run_step(tmp_path):
    """Run one finalization step; the hub under test is the one that step writes to."""
    idle = cases.RestoreIdentityHub([])

    def _run(step, hub, *, mode="execute", check=False, published=None, extra=None):
        hubs = {"secondary": hub, "primary": idle} if step == GENERIC else {"secondary": idle, "primary": hub}
        variables = {
            "acm_switchover_hubs": {},
            "acm_switchover_execution": {"mode": mode, "report_dir": str(tmp_path / "artifacts")},
            "acm_switchover_operation": {
                "method": "passive",
                "activation_method": "patch",
                "restore_only": False,
                "old_hub_action": "secondary",
            },
            **(extra or {}),
        }
        for side, served in hubs.items():
            kubeconfig = tmp_path / f"{side}.kubeconfig"
            write_kubeconfig(kubeconfig, context=f"{side}-hub", server=served.url, token="fixture-token")
            variables["acm_switchover_hubs"][side] = {"context": f"{side}-hub", "kubeconfig": str(kubeconfig)}
        tasks = [
            {
                "name": "Publish what finalization main.yml publishes",
                "ansible.builtin.set_fact": {
                    "_acm_preview": "{{ acm_switchover_execution.mode != 'execute' or ansible_check_mode }}",
                    "_acm_journal": JOURNAL,
                    "_acm_has_journal": True,
                    "acm_switchover_journaled_restore_cleanup_result": {"changed": False},
                    **(published or {}),
                },
            },
            {
                "name": f"Run {step}",
                "ansible.builtin.include_role": {"name": "tomazb.acm_switchover.finalization", "tasks_from": step},
            },
            {
                "name": "Report the published results",
                "ansible.builtin.debug": {
                    "msg": "RESTORE_RESULTS={{ {'cleanup': acm_switchover_cleanup_restores_result | default(none),"
                    " 'old_hub': acm_switchover_old_hub_disposition | default(none)} | to_json }}"
                },
            },
        ]
        playbook = tmp_path / "step.yml"
        playbook.write_text(
            yaml.safe_dump(
                [{"hosts": "localhost", "connection": "local", "gather_facts": False, "tasks": tasks}],
                sort_keys=False,
            ),
            encoding="utf-8",
        )
        vars_file = tmp_path / "vars.yml"
        vars_file.write_text(yaml.safe_dump(with_complete_settings(variables), sort_keys=False), encoding="utf-8")
        completed = subprocess.run(
            ["ansible-playbook", str(playbook), "-i", "localhost,", "-e", f"@{vars_file}"]
            + (["--check"] if check else []),
            cwd=REPO,
            capture_output=True,
            text=True,
            check=False,
            env=_ansible_env(REPO, tmp_path),
            timeout=240,
        )
        return Run(completed)

    yield _run
    idle.close()


def _cleanup_result(run):
    # ansible-core before 2.19 templates the count to a string.
    return {**run.results["cleanup"], "restore_count": int(run.results["cleanup"]["restore_count"])}


def _judge(case, hub, run):
    cases.check(case, hub, failed=run.failed, output=run.output)
    # The no_log tasks never censor the reason, and it never carries a credential or its path.
    assert "fixture-token" not in run.output
    assert ".kubeconfig" not in run.output


@pytest.mark.parametrize("case", cases.GENERIC_CASES + cases.IDENTITY_CASES, ids=lambda case: case.id)
def test_generic_cleanup_deletes_only_the_restore_it_judged(case, hub_for, run_step):
    hub = hub_for(case)

    run = run_step(GENERIC, hub)

    _judge(case, hub, run)
    if not case.fails:
        names = [item["metadata"]["name"] for item in case.restores]
        assert _cleanup_result(run) == {"changed": True, "restore_count": len(names), "restore_names": names}


@pytest.mark.parametrize("case", cases.OLD_HUB_CASES, ids=lambda case: case.id)
def test_the_old_hub_restore_is_replaced_by_identity_and_proven(case, hub_for, run_step):
    hub = hub_for(case)

    run = run_step(OLD_HUB, hub)

    _judge(case, hub, run)
    if not case.fails:
        assert run.results["old_hub"] == {
            "action": "secondary",
            "changed": True,
            "message": "Old hub configured as secondary ACM hub with passive sync restore",
        }
        spec = {key: value for key, value in hub.acm[cases.PASSIVE]["spec"].items() if key != "hooks"}
        assert spec == {**cases.OLD_HUB_SPEC, "restoreSyncInterval": spec["restoreSyncInterval"]}
        assert spec["restoreSyncInterval"] in ("10m", "10m0s")
        # The request itself keeps the documented spelling.
        assert hub.trace[-2]["body"]["spec"] == cases.OLD_HUB_SPEC


@pytest.mark.parametrize("supplied", [[], [{"metadata": {"name": cases.PASSIVE}}]], ids=["absent", "present"])
def test_the_old_hub_decision_ignores_an_earlier_or_supplied_read(supplied, hub_for, run_step):
    """#608: only the read immediately before the decision decides whether a Restore is replaced."""
    restores = () if supplied else (cases.restore(cases.PASSIVE),)
    hub = hub_for(cases.Case("supplied", 8, restores))

    run = run_step(OLD_HUB, hub, published={"_old_hub_existing_restore_info": {"resources": supplied}})

    assert not run.failed, run.output
    expected = [("POST", cases.PASSIVE, 201)] if supplied else [("DELETE", cases.PASSIVE, 200), cases._CREATED]
    assert hub.restore_writes() == expected, hub.explain()
    assert hub.acm[cases.PASSIVE]["metadata"]["uid"].startswith(cases.FRESH)


@pytest.mark.parametrize("step", [GENERIC, OLD_HUB])
@pytest.mark.parametrize("kind", ["applied", "lost"])
def test_a_rerun_completes_after_a_delete_with_an_unknown_outcome(step, kind, hub_for, run_step):
    case = next(case for case in cases.delete_cases(cases.PASSIVE) if case.id == f"delete-unanswered-{kind}")
    hub = hub_for(case)
    assert run_step(step, hub).failed

    hub.unanswered_delete = None
    run = run_step(step, hub)

    assert not run.failed, run.output
    if step == GENERIC:
        assert hub.acm == {}
    else:
        assert hub.acm[cases.PASSIVE]["metadata"]["uid"].startswith(cases.FRESH)


@pytest.mark.parametrize("kind", ["applied", "lost"])
def test_a_create_with_an_unknown_outcome_fails_and_a_rerun_replaces_what_it_left(kind, hub_for, run_step):
    hub = hub_for(cases.Case("create-unanswered", 0, ()))
    hub.unanswered_create = kind

    run = run_step(OLD_HUB, hub)

    assert run.failed
    collapsed = " ".join(run.output.split())
    assert "was not confirmed" in collapsed and "starts from a fresh read" in collapsed
    assert [entry[0] for entry in hub.restore_writes()] == ["POST"], hub.explain()

    hub.unanswered_create = None
    run = run_step(OLD_HUB, hub)
    assert not run.failed, run.output
    expected = ["DELETE", "POST"] if kind == "applied" else ["POST"]
    assert [entry[0] for entry in hub.restore_writes()][1:] == expected


@pytest.mark.parametrize("step", [GENERIC, OLD_HUB])
def test_a_failed_read_deletes_nothing(step, hub_for, run_step):
    hub = hub_for(cases.Case("read-fails", 0, (cases.restore(cases.PASSIVE),)))
    hub.failures[("GET", cases._RESTORES_PATH)] = 403

    run = run_step(step, hub)

    assert run.failed, run.output
    assert hub.restore_writes() == []


@pytest.mark.parametrize("step", [GENERIC, OLD_HUB])
def test_a_failed_read_after_a_conflict_is_never_taken_for_absence(step, hub_for, run_step):
    def fail_reads(hub):
        hub.touch_status(cases.PASSIVE)
        hub.failures[("GET", cases._RESTORES_PATH)] = 403

    case = cases.Case("unreadable", 0, (cases.restore(cases.PASSIVE),), cases.on("DELETE", cases.PASSIVE, fail_reads))
    hub = hub_for(case)

    run = run_step(step, hub)

    assert run.failed
    assert "could not be read" in " ".join(run.output.split())
    assert hub.restore_writes() == [("DELETE", cases.PASSIVE, 409)]


_PREVIEWS = {"dry_run": ("dry_run", False), "validate": ("validate", False), "check": ("execute", True)}


@pytest.mark.parametrize("present", [True, False], ids=["present", "absent"])
@pytest.mark.parametrize("preview", _PREVIEWS)
@pytest.mark.parametrize("step", [GENERIC, OLD_HUB])
def test_a_preview_sends_no_write_and_keeps_its_results(step, preview, present, hub_for, run_step):
    """The expected results are the ones the tasks published before #611."""
    mode, check = _PREVIEWS[preview]
    restores = (cases.restore(cases.PASSIVE), cases.restore(cases.CUSTOM)) if present else ()
    hub = hub_for(cases.Case("preview", 12, restores))
    before = copy.deepcopy(hub.acm)

    run = run_step(
        step,
        hub,
        mode=mode,
        check=check,
        extra={"acm_finalization_restores_info": {"resources": list(restores)}} if step == GENERIC else None,
    )

    assert hub.restore_writes() == [], hub.explain()
    assert not run.failed, run.output
    assert hub.acm == before
    if step == GENERIC:
        names = [item["metadata"]["name"] for item in restores]
        assert _cleanup_result(run) == {"changed": present, "restore_count": len(names), "restore_names": names}
    else:
        assert run.results["old_hub"] == {
            "action": "secondary",
            "changed": preview == "check",
            "message": "Old hub configured as secondary ACM hub with passive sync restore",
        }
    if not check:
        # dry_run and validate read nothing from the hub in these steps.
        assert hub.requests == []
