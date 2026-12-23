"""#611: finalization writes only the Restore it read, proven against a stateful hub.

The scenarios are the ones the collection runs through its shipped tasks
(test_finalization_restore_identity_runtime.py); here a real KubeClient sends them, so the
request on the wire and the classification of its reply are both the real ones.
"""

import copy
import json
import logging
import time as real_time
from pathlib import Path
from unittest.mock import patch

import pytest
from kubernetes import config as kubernetes_config

import lib.waiter as waiter_module
import modules.finalization as finalization_module
from ansible_collections.tomazb.acm_switchover.tests.integration import restore_identity_cases as cases
from ansible_collections.tomazb.acm_switchover.tests.integration.argocd_fake_api import write_kubeconfig
from lib.constants import RESTORE_CLEANUP_POLL_INTERVAL, RESTORE_FAST_POLL_INTERVAL
from lib.exceptions import FatalError, SwitchoverError
from lib.kube_client import KubeClient
from lib.utils import StateManager

FIXTURES = Path(__file__).parent / "fixtures"
JOURNAL = next(
    case
    for case in json.loads((FIXTURES / "r4_04_migration_evidence_vectors.json").read_text(encoding="utf-8"))["cases"]
    if case["id"] == "journal-cleanup-completed"
)["input"]["candidate"]


class Clock:
    """Waits advance this clock instead of the test's, so a wait that never ends still times out."""

    def __init__(self):
        self.now = 1000.0
        self.slept = 0.0

    def monotonic(self):
        return self.now

    time = monotonic

    def sleep(self, seconds):
        self.slept += seconds
        self.now += seconds

    def __getattr__(self, name):
        return getattr(real_time, name)


@pytest.fixture
def clock(monkeypatch):
    clock = Clock()
    monkeypatch.setattr(finalization_module, "time", clock)
    monkeypatch.setattr(waiter_module, "time", clock)
    return clock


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
def finalization_for(tmp_path, clock):
    def _finalization(hub, *, dry_run=False, client_dry_run=None):
        kubeconfig = tmp_path / "hub.kubeconfig"
        write_kubeconfig(kubeconfig, context="hub", server=hub.url, token="fixture-token")
        load = kubernetes_config.new_client_from_config

        def from_file(**kwargs):
            return load(config_file=str(kubeconfig), **kwargs)

        with patch("lib.kube_client.config.new_client_from_config", from_file):
            client = KubeClient(context="hub", dry_run=dry_run if client_dry_run is None else client_dry_run)
        # One hub plays both sides: each test runs only one of the two steps.
        return finalization_module.Finalization(
            client,
            StateManager(str(tmp_path / "state.json")),
            "2.14.3",
            primary_client=client,
            old_hub_action="secondary",
            dry_run=dry_run,
        )

    return _finalization


def _generic(finalization):
    finalization._cleanup_restore_resources(copy.deepcopy(JOURNAL))


def _old_hub(finalization):
    finalization._setup_old_hub_as_secondary()


def _run(step, finalization, caplog):
    """(failed, everything the operator sees)."""
    caplog.clear()
    with caplog.at_level(logging.INFO):
        try:
            step(finalization)
        except (SwitchoverError, FatalError) as exc:
            return True, f"{caplog.text}\n{exc}"
    return False, caplog.text


@pytest.mark.parametrize("case", cases.GENERIC_CASES + cases.INVENTORY_CASES, ids=lambda case: case.id)
def test_generic_cleanup_deletes_only_the_restore_it_judged(case, hub_for, finalization_for, clock, caplog):
    hub = hub_for(case)

    failed, output = _run(_generic, finalization_for(hub), caplog)

    cases.check(case, hub, failed=failed, output=output)
    assert clock.slept <= 2 * RESTORE_CLEANUP_POLL_INTERVAL


@pytest.mark.parametrize("case", cases.OLD_HUB_CASES, ids=lambda case: case.id)
def test_the_old_hub_restore_is_replaced_by_identity_and_proven(case, hub_for, finalization_for, clock, caplog):
    hub = hub_for(case)

    failed, output = _run(_old_hub, finalization_for(hub), caplog)

    cases.check(case, hub, failed=failed, output=output)
    assert clock.slept <= 2 * RESTORE_FAST_POLL_INTERVAL
    if not case.fails:
        spec = {key: value for key, value in hub.acm[cases.PASSIVE]["spec"].items() if key != "hooks"}
        assert spec == {**cases.OLD_HUB_SPEC, "restoreSyncInterval": spec["restoreSyncInterval"]}
        assert spec["restoreSyncInterval"] in ("10m", "10m0s")
        # The request itself keeps the documented spelling.
        assert hub.trace[-2]["body"]["spec"] == cases.OLD_HUB_SPEC


@pytest.mark.parametrize("step", [_generic, _old_hub], ids=["generic", "old-hub"])
@pytest.mark.parametrize("kind", ["applied", "lost"])
def test_a_rerun_completes_after_a_delete_with_an_unknown_outcome(step, kind, hub_for, finalization_for, caplog):
    case = next(case for case in cases.delete_cases(cases.PASSIVE) if case.id == f"delete-unanswered-{kind}")
    hub = hub_for(case)
    failed, output = _run(step, finalization_for(hub), caplog)
    assert failed, output

    hub.unanswered_delete = None
    failed, output = _run(step, finalization_for(hub), caplog)

    assert not failed, output
    if step is _generic:
        assert hub.acm == {}
    else:
        assert hub.acm[cases.PASSIVE]["metadata"]["uid"].startswith(cases.FRESH)


@pytest.mark.parametrize("kind", ["applied", "lost"])
def test_a_create_with_an_unknown_outcome_fails_and_a_rerun_replaces_what_it_left(
    kind, hub_for, finalization_for, caplog
):
    hub = hub_for(cases.Case("create-unanswered", 0, ()))
    hub.unanswered_create = kind

    failed, output = _run(_old_hub, finalization_for(hub), caplog)

    assert failed
    assert "was not confirmed" in output and "starts from a fresh read" in output
    assert [entry[0] for entry in hub.restore_writes()] == ["POST"]

    hub.unanswered_create = None
    failed, output = _run(_old_hub, finalization_for(hub), caplog)
    assert not failed, output
    expected = ["DELETE", "POST"] if kind == "applied" else ["POST"]
    assert [entry[0] for entry in hub.restore_writes()][1:] == expected


@pytest.mark.parametrize("step", [_generic, _old_hub], ids=["generic", "old-hub"])
def test_a_failed_read_deletes_nothing(step, hub_for, finalization_for, caplog):
    hub = hub_for(cases.Case("read-fails", 0, (cases.restore(cases.PASSIVE),)))
    hub.failures[("GET", cases._RESTORES_PATH)] = 403

    failed, output = _run(step, finalization_for(hub), caplog)

    assert failed, output
    assert hub.restore_writes() == []


@pytest.mark.parametrize("step", [_generic, _old_hub], ids=["generic", "old-hub"])
def test_a_failed_read_after_a_conflict_is_never_taken_for_absence(step, hub_for, finalization_for, caplog):
    def fail_reads(hub):
        hub.touch_status(cases.PASSIVE)
        hub.failures[("GET", cases._RESTORES_PATH)] = 403

    case = cases.Case("unreadable", 0, (cases.restore(cases.PASSIVE),), cases.on("DELETE", cases.PASSIVE, fail_reads))
    hub = hub_for(case)

    failed, output = _run(step, finalization_for(hub), caplog)

    assert failed
    assert "could not be read" in output
    assert hub.restore_writes() == [("DELETE", cases.PASSIVE, 409)]


@pytest.mark.parametrize("client_dry_run", [True, False], ids=["client-dry-run", "client-live"])
@pytest.mark.parametrize("step", [_generic, _old_hub], ids=["generic", "old-hub"])
def test_a_dry_run_sends_no_write_and_keeps_its_output(step, client_dry_run, hub_for, finalization_for, clock, caplog):
    """Finalization's own dry-run flag is enough: it does not lean on the client's."""
    hub = hub_for(cases.Case("preview", 12, (cases.restore(cases.PASSIVE), cases.restore(cases.CUSTOM))))
    before = copy.deepcopy(hub.acm)

    failed, output = _run(step, finalization_for(hub, dry_run=True, client_dry_run=client_dry_run), caplog)

    assert not failed, output
    assert hub.restore_writes() == []
    assert hub.acm == before
    assert clock.slept == 0
    if step is _generic:
        for name in (cases.PASSIVE, cases.CUSTOM):
            assert f"[DRY-RUN] Would delete restores/{name}" in output
            assert f"Deleted restore resource: {name}" in output
        assert [entry["name"] for entry in hub.trace] == [None]
    else:
        assert "Would set up old primary as secondary with passive sync" in output
        assert hub.trace == []


def test_a_failed_cleanup_keeps_the_archived_details(hub_for, finalization_for, caplog):
    """The audit archive is written whatever the DELETEs did, as before."""
    case = next(case for case in cases.GENERIC_CASES if case.id == "a-failed-delete-does-not-hide-the-others")
    finalization = finalization_for(hub_for(case))

    failed, _output = _run(_generic, finalization, caplog)

    assert failed
    archived = finalization.state._get_config("archived_restores")
    assert [entry["name"] for entry in archived] == [cases.PASSIVE, cases.CUSTOM]


@pytest.mark.parametrize(("step", "limit"), [(_generic, 300), (_old_hub, 1800)], ids=["generic", "old-hub"])
def test_a_deleted_restore_that_never_disappears_times_out_at_the_existing_limit(
    step, limit, hub_for, finalization_for, clock, caplog
):
    hub = hub_for(cases.Case("stuck", 0, (cases.restore(cases.PASSIVE),), cases._linger(cases.PASSIVE, reads=10_000)))

    failed, output = _run(step, finalization_for(hub), caplog)

    assert failed
    assert "Timeout waiting for restore" in output and f"after {limit}s" in output
    assert clock.slept == pytest.approx(limit, abs=1)
    assert [entry[0] for entry in hub.restore_writes()] == ["DELETE"]
